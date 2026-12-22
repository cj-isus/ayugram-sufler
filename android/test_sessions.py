"""No credentials, Android device or external network required."""
import copy
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from test_plugin_ui import load_plugin


class SessionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = load_plugin()

    def setUp(self):
        p = self.p
        p.plan_start()
        self.addCleanup(p.plan_stop)
        self.addCleanup(p._drop_channel)
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(p, "_ap_directory", lambda: self.folder))
        self.cancel = threading.Event()
        self.target = p._HistoryTarget(0, 55, 0, "dialog")
        self.key = p._room_key(122, self.target)
        self.prefs = p._Preferences(NS(get_setting=lambda key, default: default))
        self.profile = {"entries": []}
        self.calls = []
        self.rows = {1: "тестовое-сообщение-один", 2: "принято", 3: "Файл будет завтра?"}
        self.aes = AESGCM(AESGCM.generate_key(256))

        def cipher(key, iv=None):
            nonce = iv or os.urandom(12)
            op = self.aes.encrypt if iv is None else self.aes.decrypt
            return NS(getIV=lambda: nonce, doFinal=lambda value: op(nonce, value, key.encode()))
        self.enterContext(patch.object(p, "_memory_cipher", cipher))

    def answer(self):
        return json.dumps({"reply": "ок, успею", "memory": "обсуждают срок", "style": "неформально"})

    def batch(self, texts=None, **options):
        texts = self.rows if texts is None else texts
        items = {i: self.p._HistoryEntry(i, i % 2, i % 2 == 0, text, False) for i, text in texts.items()}
        return self.p._HistoryBatch(self.target, items, len(items), max(items), 0, True,
                                    requested=options.get("limit", 100))

    def fake_turn(self, key, data, memo, rules, cancelled):
        self.calls.append((key, copy.deepcopy(data), memo, rules))
        return self.answer(), "local"

    def run_quick(self, batch=None, key=None, turn=None, selection=None):
        with patch.object(self.p, "_session_turn", side_effect=turn or self.fake_turn):
            return self.p._quick_result(key or self.key, batch or self.batch(), self.prefs, {},
                                         self.profile, self.cancel, Mock(), selection=selection)

    def offer(self, *choices):
        def result(key, data, memo, rules, cancelled):
            self.fake_turn(key, data, memo, rules, cancelled)
            return json.dumps({"reply": choices[0], "alternatives": choices[1:],
                               "memory": "обсуждают срок", "style": "неформально"}), "connected"
        return result

    def test_local_variant_counter_tracks_this_set_without_restarting_it_on_rotation(self):
        first = self.p._QuickSelection()
        self.run_quick(turn=self.offer("уточни срок", "когда нужен файл?", "файл нужен к утру?"), selection=first)
        previous = first.offered
        self.assertEqual((previous.ordinal, previous.total), (1, 3))
        for index in (2, 3):
            following = self.p._QuickSelection(previous=previous, repeat=True)
            following.cached_only = True
            self.assertEqual(self.run_quick(selection=following)[2], "cached")
            previous = following.offered
            self.assertEqual((previous.ordinal, previous.total), (index, 3))
            self.assertEqual(previous.expires, first.offered.expires)
        self.assertFalse(previous.others)
        self.assertEqual(len(self.calls), 1)
        previous.expire()
        self.assertEqual((previous.ordinal, previous.total), (3, 3))

    def test_one_call_rotates_only_for_untouched_draft_and_no_new_messages(self):
        select = self.p._QuickSelection()
        answer = self.offer("уточни срок", "когда нужен файл?", "файл нужен к утру?")
        result = self.run_quick(turn=answer, selection=select)
        self.assertEqual(result[0], "уточни срок")
        self.assertIn("alternatives", self.calls[0][3])
        self.assertEqual(len(self.calls), 1)
        saved = self.p._memory_read(self.key)
        for secret in ("уточни срок", "когда нужен файл?", "файл нужен к утру?"):
            self.assertNotIn(secret, json.dumps(saved, ensure_ascii=False))
        following = self.p._QuickSelection(previous=select.offered, repeat=True)
        self.assertEqual(self.run_quick(selection=following), ("когда нужен файл?", 0, "cached"))
        self.assertEqual(len(self.calls), 1)
        self.rows[5] = "Есть изменения"
        next_request = self.p._QuickSelection(previous=following.offered, repeat=True)
        self.assertEqual(self.run_quick(selection=next_request)[1], 1)
        self.assertEqual(len(self.calls), 2)
        self.assertIn("Есть изменения", self.calls[-1][1]["discussion_material"])
        self.assertNotIn("Файл будет завтра?", self.calls[-1][1]["discussion_material"])

    def test_empty_composer_after_reopen_prefers_learned_style_over_novelty(self):
        examples = ("Проверю вечером.", "Уже здесь.", "Можно зайти.", "Смотрю файл.")
        self.profile = {"entries": [{"kind": "correction", "draft": text,
                                     "preferred": text.lower().rstrip(".")} for text in examples]}
        candidates = self.offer("Можно обсудить здесь.", "можно обсудить здесь", "можно обсудить это в чате")
        first = self.p._QuickSelection()
        picked = self.run_quick(selection=first, turn=candidates)[0]
        self.assertTrue(first.weights)
        self.assertEqual(picked, "можно обсудить здесь")
        # A fresh compose action, with the same history on disk but no draft on screen.
        reopened = self.p._QuickSelection()
        self.assertEqual(self.run_quick(selection=reopened, turn=candidates)[0], picked)
        self.assertEqual(first.weights, reopened.weights)
        self.assertFalse(reopened.reused)
        self.assertEqual(len(self.calls), 2)
        # An explicit second tap on the untouched suggestion still rotates locally.
        repeat = self.p._QuickSelection(previous=reopened.offered, repeat=True)
        self.assertNotEqual(self.run_quick(selection=repeat, turn=candidates)[0], picked)
        self.assertTrue(repeat.reused)
        self.assertEqual(len(self.calls), 2)

    def test_alternatives_expire_and_do_not_survive_scope_changes(self):
        for mode in ("aged", "timer", "depth", "topic", "reply", "field", "forget", "profile", "edited"):
            with self.subTest(mode=mode):
                self.p._memory_forget()
                self.prefs.effort = "low"
                select = self.p._QuickSelection()
                self.run_quick(selection=select, turn=self.offer("уточни срок", "запасной текст"))
                prev = select.offered
                key, batch = self.key, self.batch()
                if mode == "aged":
                    prev.created -= 100
                elif mode == "timer":
                    prev.expire()
                elif mode == "depth":
                    self.prefs.effort = "high"
                elif mode == "topic":
                    key = self.p._room_key(122, self.target._replace(thread=1))
                elif mode == "forget":
                    self.p._memory_forget(self.key)
                elif mode == "profile":
                    self.profile["note"] = "новый стиль"
                elif mode == "edited":
                    batch = self.batch({**self.rows, 1: "теперь другое"})
                request = self.p._QuickSelection(1 if mode == "reply" else 0, prev, mode != "field")
                self.assertEqual(self.run_quick(key=key, batch=batch, selection=request)[0], "ок, успею")
                self.assertFalse(request.reused)

    def test_explicit_target_is_a_scoped_reference_and_out_of_window_stops_before_request(self):
        select = self.p._QuickSelection(reply_mid=1)
        self.run_quick(selection=select)
        focus = self.calls[0][1]["focus"]
        self.assertEqual(focus, {"id": self.p._message_key(self.key, 1), "selected": True, "author": "Собеседник"})
        with self.assertRaisesRegex(self.p.PlanError, "Выбранной"):
            self.run_quick(selection=self.p._QuickSelection(reply_mid=100))
        self.assertEqual(len(self.calls), 1)

    def test_only_the_last_part_requests_alternatives(self):
        with patch.object(self.p, "_split_history", return_value=["начало", "конец"]):
            self.run_quick()
        self.assertEqual(len(self.calls), 2)
        self.assertNotIn("alternatives", self.calls[0][3])
        self.assertNotIn("focus", self.calls[0][1])
        self.assertIn("alternatives", self.calls[1][3])
        self.assertIn("focus", self.calls[1][1])

    def test_composer_request_is_not_cached_as_a_message_or_replayed_on_next_turn(self):
        private_task = "переформулируй конфиденциальную просьбу"
        task = NS(mode="ask", initial=private_task, task_data=lambda: {"question": private_task},
                  instructions=lambda session: "личный вопрос", compose_result=lambda value: value)
        first = self.p._QuickSelection()
        self.run_quick(selection=first, turn=self.offer("уточни срок", "когда нужен файл?"))
        selected = self.p._QuickSelection(previous=first.offered, repeat=True)
        with patch.object(self.p, "_session_turn", side_effect=self.fake_turn):
            self.p._quick_result(self.key, self.batch(), self.prefs, {}, self.profile, self.cancel, Mock(),
                                 selection=selected, draft=task)
        self.assertFalse(selected.reused)
        self.assertIsNone(selected.offered)
        self.assertEqual(self.calls[-1][1]["discussion_material"], "")
        self.assertEqual(self.calls[-1][1]["question"], private_task)
        self.assertEqual(self.calls[-1][3], "личный вопрос")
        self.assertNotIn(private_task, json.dumps(self.p._memory_read(self.key), ensure_ascii=False))
        self.rows[4] = "новая реплика"
        self.run_quick()
        self.assertNotIn(private_task, json.dumps(self.calls[-1], ensure_ascii=False))
        self.assertEqual(self.calls[-1][1]["discussion_material"].count(" · новое]"), 1)

    def test_inline_next_action_never_regenerates_if_the_cached_choice_is_unavailable(self):
        select = self.p._QuickSelection()
        self.run_quick(turn=self.offer("уточни срок", "когда нужен файл?", "файл нужен к утру?"), selection=select)
        change = self.p._QuickSelection(previous=select.offered, repeat=True)
        change.cached_only = True
        self.assertEqual(self.run_quick(selection=change), ("когда нужен файл?", 0, "cached"))
        self.assertEqual(len(self.calls), 1)
        previous = change.offered
        saved = self.p._memory_read(self.key)
        for state in ("effort", "context", "expiry", "disabled"):
            with self.subTest(state=state):
                next_one = self.p._QuickSelection(previous=previous, repeat=True)
                next_one.cached_only = True
                if state == "context":
                    self.rows[5] = "новые подробности"
                elif state == "expiry":
                    previous.expires -= 180
                elif state == "disabled":
                    self.prefs.rank = False
                old_effort = self.prefs.effort
                if state == "effort":
                    self.prefs.effort = "high"
                try:
                    with self.assertRaisesRegex(self.p.PlanError, "Варианты устарели"):
                        self.run_quick(selection=next_one)
                    self.assertEqual(len(self.calls), 1)
                    self.assertEqual(self.p._memory_read(self.key), saved)
                finally:
                    self.prefs.effort = old_effort
                    self.prefs.rank = True
                    if state == "expiry":
                        previous.expires += 180
                    if state == "context":
                        self.rows.pop(5)

    def test_single_draft_opt_out_and_memory_opt_out(self):
        self.prefs.rank = False
        select = self.p._QuickSelection()
        self.assertEqual(self.run_quick(selection=select, turn=self.offer("первый", "второй"))[0], "первый")
        self.assertNotIn("alternatives", self.calls[-1][3])
        self.assertIsNone(select.offered)
        self.assertFalse(self.p._memory_read(self.key)["selection"])
        self.p._memory_forget()
        self.prefs.rank = True
        self.prefs.memory = False
        self.run_quick(selection=select, turn=self.offer("первый", "второй"))
        self.assertIsNone(select.offered)
        self.assertFalse(self.p._memory_files())

    def test_unusable_suggestions_do_not_advance_the_cursor(self):
        self.run_quick()
        saved = self.p._memory_read(self.key)
        self.rows[4] = "о чём речь?"
        with self.assertRaises(self.p.PlanError):
            self.run_quick(turn=self.offer("в 21:50", "350 рублей", "Я: ответ"))
        self.assertEqual(self.p._memory_read(self.key), saved)
        self.assertEqual(self.run_quick()[1], 1)

    def test_automatic_style_pairs_only_after_a_matching_sent_edit(self):
        for mode in ("unchanged", "unrelated", "new_fact", "incoming", "voice", "disabled",
                     "no_adaptive", "expired", "not_inserted", "ok"):
            with self.subTest(mode=mode):
                self.p._memory_forget()
                self.prefs.adaptive = mode != "no_adaptive"
                self.prefs.learn_edits = mode != "disabled"
                pick = self.p._QuickSelection()
                self.run_quick(selection=pick, turn=self.offer("Давай обсудим детали."))
                sent = {"unchanged": "Давай обсудим детали.", "new_fact": "давай не обсудим детали",
                        "unrelated": "сегодня погода хорошая"}.get(mode, "давай обсудим детали")
                data = self.batch({**self.rows, 4: sent, 5: "про какой файл?"})
                if mode == "incoming":
                    data.entries[4] = data.entries[4]._replace(own=False)
                if mode == "voice":
                    data.entries[4] = data.entries[4]._replace(voice=True)
                if mode == "expired":
                    pick.offered.created -= 920
                prev = pick.offered if mode != "not_inserted" else None
                self.run_quick(data, selection=self.p._QuickSelection(previous=prev))
                stored = self.p._memory_read(self.key)["selection"]
                self.assertEqual(len(stored["edits"]), int(mode == "ok"))
                self.assertNotIn("обсудим", json.dumps(stored, ensure_ascii=False))
                self.assertNotIn("edits", self.calls[-1][1])
                if mode == "ok":
                    self.run_quick()
                    self.assertFalse(self.p._memory_read(self.key)["selection"]["edits"])

    def test_only_a_sent_alternative_creates_a_pair_after_leaving_the_chat(self):
        select = self.p._QuickSelection()
        answer = self.offer("Я посмотрю вечером.", "гляну позже", "как будет время")
        self.run_quick(turn=answer, selection=select)
        switched = self.p._QuickSelection(previous=select.offered, repeat=True)
        reply, _, transport = self.run_quick(selection=switched)
        self.assertEqual(transport, "cached")
        self.assertEqual(switched.offered.expires, select.offered.expires)
        self.assertEqual(self.p._memory_read(self.key)["selection"]["edits"], [])
        signal = self.p._SentSignal(switched.offered)
        self.assertFalse(hasattr(signal, "others"))
        self.assertNotIn(reply, str(vars(signal)))
        self.assertEqual(signal.skipped, select.offered.features)
        self.rows[4] = reply
        self.rows[5] = "ещё один вопрос"
        request = self.p._QuickSelection(previous=signal)
        self.run_quick(selection=request)
        stored = self.p._memory_read(self.key)["selection"]["edits"]
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["source"], "choice")
        self.assertEqual(stored[0]["delta"], self.p._feature_difference(signal.features, signal.skipped))
        self.assertNotIn(reply, json.dumps(stored, ensure_ascii=False))

    def test_learn_four_sent_edits_validate_then_forget_without_sending_style_vectors(self):
        rows = {1: "обсуждаем задачу"}
        previous = None
        for i, draft in enumerate(("Проверю вечером.", "Уже здесь.", "Можно зайти.", "Смотрю файл."), 1):
            selection = self.p._QuickSelection(previous=previous)
            self.run_quick(self.batch(rows), turn=self.offer(draft), selection=selection)
            previous = selection.offered
            state = self.p._memory_read(self.key)["selection"]
            self.assertFalse(state["trained"])
            self.assertEqual(len(state["edits"]), i - 1)
            rows[2 * i] = draft.lower().rstrip(".")
            rows[2 * i + 1] = "новое сообщение"
        request = self.p._QuickSelection(previous=previous)
        self.run_quick(self.batch(rows), turn=self.offer("Можно сюда.", "можно сюда"), selection=request)
        state = self.p._memory_read(self.key)["selection"]
        self.assertTrue(state["trained"])
        self.assertEqual(len(state["edits"]), 4)
        for _, body, _, _ in self.calls:
            for name in ("selection", "edits", "group", "delta", "weights", "ticket", "trained"):
                self.assertNotIn(name, body)
        self.assertNotIn("вечером", json.dumps(state, ensure_ascii=False))
        self.assertEqual([x[1]["discussion_material"].count(" · новое]") for x in self.calls], [1, 2, 2, 2, 2])
        reopened = self.p._QuickSelection()
        self.run_quick(self.batch(rows), selection=reopened)
        self.assertEqual(reopened.weights, request.weights)
        rows[4] = "исправленная реплика"
        self.run_quick(self.batch(rows))
        state = self.p._memory_read(self.key)["selection"]
        self.assertEqual(len(state["edits"]), 3)
        self.assertFalse(state["trained"])
        self.prefs.learn_edits = False
        self.run_quick(self.batch(rows))
        self.assertEqual(self.p._memory_read(self.key)["selection"]["edits"], [])
        self.p._memory_forget(self.key)
        self.assertEqual(self.p._memory_read(self.key), {})

    def test_exact_delta_encrypted_reopen_and_reset(self):
        self.assertEqual(self.prefs.history_limit, 100)
        self.assertEqual(self.run_quick()[1], 3)
        file = self.p._memory_path(self.key)
        blob = file.read_bytes()
        for value in [*self.rows.values(), *json.loads(self.answer()).values()]:
            self.assertNotIn(value.encode(), blob)
        stored = self.p._memory_read(self.key)
        self.assertEqual(stored["memo"], "обсуждают срок")
        self.assertNotIn(self.rows[1], json.dumps(stored, ensure_ascii=False))
        self.assertNotIn("ок, успею", json.dumps(stored, ensure_ascii=False))
        self.rows[4] = "уточню время"
        self.assertEqual(self.run_quick()[1], 1)
        self.assertIn(self.rows[4], self.calls[-1][1]["discussion_material"])
        for i in [1, 2, 3]:
            self.assertNotIn(self.rows[i], self.calls[-1][1]["discussion_material"])
        self.assertEqual(self.calls[-1][2], "обсуждают срок")
        self.assertEqual(self.run_quick()[1], 0)
        self.assertEqual(self.calls[-1][1]["discussion_material"], "")
        self.p._memory_forget(self.key)
        self.assertFalse(file.exists())
        self.assertEqual(self.run_quick()[1], 4)

    def test_moving_window_edits_and_removed_records(self):
        self.run_quick()
        self.assertEqual(self.run_quick(self.batch({2: "принято", 3: "Правка", 4: "Новая"}))[1], 2)
        delta = self.calls[-1][1]
        self.assertIn("правка", delta["discussion_material"])
        self.assertNotIn("removed", delta)
        self.run_quick(self.batch({2: "принято", 4: "Новая"}))
        self.assertEqual(self.calls[-1][1]["removed"], [self.p._message_key(self.key, 3)])
        self.assertNotIn("Правка", self.calls[-1][1]["discussion_material"])

    def test_progress_distinguishes_initial_load_changes_and_empty_repeat(self):
        self.cancel = self.p._RunSignal("low", "История")
        self.cancel.items = len(self.rows)
        self.run_quick()
        self.assertIsNone(self.cancel.changes)
        self.assertIn("3 сообщ.", self.cancel.details())
        self.run_quick()
        self.assertIn("Без изменений", self.cancel.details())
        self.rows[3] = "Уточнение"
        self.run_quick()
        self.assertIn("1 изменение", self.cancel.details())
        del self.rows[2]
        self.rows[5] = "Новое"
        self.run_quick()
        self.assertIn("2 изменения", self.cancel.details())
        self.assertEqual(len(self.calls[-1][1]["removed"]), 1)
        for count, label in [(11, "11 изменений"), (21, "21 изменение"), (114, "114 изменений")]:
            self.cancel.changes = count
            self.assertEqual(self.cancel.change_label(), label)
        self.prefs.memory = False
        self.run_quick()
        self.assertIsNone(self.cancel.changes)

    def test_account_topic_isolation_and_authenticated_storage(self):
        self.run_quick()
        keys = [self.p._room_key(133, self.target),
                self.p._room_key(122, self.target._replace(account=1)),
                self.p._room_key(122, self.target._replace(thread=40, scope="replies")),
                self.p._room_key(122, self.target._replace(dialog=44))]
        self.assertEqual(len(set([self.key, *keys])), 5)
        for key in keys:
            self.assertEqual(self.p._memory_read(key), {})
        other = self.p._memory_path(keys[0])
        other.write_bytes(self.p._memory_path(self.key).read_bytes())
        with self.assertRaises(self.p.PlanError):
            self.p._memory_read(keys[0])
        self.p._memory_forget(keys[0])
        self.assertTrue(self.p._memory_read(self.key))
        self.run_quick(key=keys[1])
        auth = self.folder / "plan.enc"
        auth.write_bytes(b"untouched")
        self.p._memory_forget()
        self.assertFalse(self.p._memory_files())
        self.assertEqual(auth.read_bytes(), b"untouched")

    def test_no_disk_updates_on_cancel_invalid_result_or_opt_out(self):
        def cancel(*args):
            self.cancel.set()
            return self.answer(), "local"
        with self.assertRaises(self.p.PlanError):
            self.run_quick(turn=cancel)
        self.cancel.clear()
        with self.assertRaises(self.p.PlanError):
            self.run_quick(turn=lambda *_: ('{"memory":"secret"}', "local"))
        self.assertFalse(self.p._memory_files())
        self.prefs.memory = False
        self.assertEqual(self.run_quick()[1], 3)
        self.assertIsNone(self.calls[-1][0])
        self.assertEqual(self.run_quick()[1], 3)
        self.assertFalse(self.p._memory_files())

    def test_own_style_is_adaptive_only_and_prefs_can_disable_it(self):
        texts = {1: "Чужая ДЛИННАЯ реплика.", 2: "ок", 4: "ага", 6: "понял"}
        self.run_quick(self.batch(texts))
        stats = self.calls[0][1]["writing"]
        self.assertEqual(stats["примеры"], 3)
        self.assertEqual(stats["начало со строчной, %"], 100)
        self.assertEqual(stats["точка в конце, %"], 0)
        self.prefs.adaptive = False
        self.run_quick(self.batch(texts))
        self.assertNotIn("writing", self.calls[-1][1])
        self.assertNotIn("style", self.calls[-1][1])
        self.assertEqual(self.calls[-1][1]["discussion_material"], "")
        self.assertFalse(self.p._memory_read(self.key)["style"])

    def test_expired_history_is_ignored(self):
        self.run_quick()
        path = self.p._memory_path(self.key)
        os.utime(path, (100, 100))
        self.assertFalse(self.p._memory_read(self.key))
        self.assertFalse(path.exists())

    def test_socket_continuation_does_not_repeat_memo_and_dies_on_unload(self):
        self.enterContext(patch.object(self.p, "_ap_access_token", return_value="temporary"))
        self.enterContext(patch.object(self.p, "_ap_model", return_value={"slug": "mock-model"}))
        frames = []
        def factory(owner, token):
            owner.push("open", None)
            def send(body):
                frames.append(json.loads(body))
                owner.push("data", json.dumps({"type": "response.output_text.delta", "delta": self.answer()}))
                owner.push("data", json.dumps({"type": "response.completed",
                                                "response": {"id": f"result-{len(frames)}"}}))
                return True
            return NS(send=send, cancel=Mock())
        self.enterContext(patch.object(self.p, "_android_socket", factory))
        self.enterContext(patch.object(self.p, "run_on_ui_thread", Mock()))
        def turn(line):
            return self.p._session_turn(self.key, {"discussion_material": line}, "snip", "rules", self.cancel)
        self.assertEqual(turn("first")[1], "connected")
        self.cancel = self.p._RunSignal("xhigh", "Тест")
        self.assertEqual(turn("delta")[1], "continued")
        self.assertEqual(frames[0]["reasoning"], {"effort": "low"})
        self.assertEqual(frames[1]["reasoning"], {"effort": "xhigh"})
        self.assertEqual(self.cancel.snapshot[0], "Получаю ответ")
        self.assertEqual(frames[1]["previous_response_id"], "result-1")
        self.assertFalse(frames[1]["store"])
        self.assertNotIn("stream", frames[1])
        self.assertIn("snip", frames[0]["input"][0]["content"])
        self.assertNotIn("snip", frames[1]["input"][0]["content"])
        self.assertNotIn("first", frames[1]["input"][0]["content"])
        self.assertIn("delta", frames[1]["input"][0]["content"])
        self.p._drop_channel()
        self.assertEqual(turn("after disconnect")[1], "connected")
        self.assertNotIn("previous_response_id", frames[-1])
        self.assertIn("snip", frames[-1]["input"][0]["content"])

    def test_failed_handshake_reuses_lookup_once_and_keeps_delta_and_depth(self):
        marker = self.p._RunSignal("high", "Вход")
        token = self.enterContext(patch.object(self.p, "_ap_access_token", return_value="sample"))
        catalog = self.enterContext(patch.object(self.p, "_ap_model", return_value={"slug": "mock-model"}))
        self.enterContext(patch.object(self.p, "_android_socket", side_effect=OSError()))
        post = self.enterContext(patch.object(self.p, "_ap_request"))
        self.enterContext(patch.object(self.p, "_ap_collect", return_value="answer"))
        result = self.p._session_turn(self.key, {"discussion_material": "new"}, "summary", "rules", marker)
        self.assertEqual(result, ("answer", "local"))
        token.assert_called_once()
        catalog.assert_called_once()
        post.assert_called_once()
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["model"], "mock-model")
        self.assertEqual(body["reasoning"], {"effort": "high"})
        self.assertNotIn("previous_response_id", body)
        self.assertEqual(json.loads(body["input"][0]["content"]),
                         {"discussion_material": "new", "summary": "summary"})
        self.assertFalse(self.p._channels)

    def test_cancelling_during_socket_setup_prevents_http_fallback(self):
        self.enterContext(patch.object(self.p, "_ap_access_token", return_value="sample"))
        self.enterContext(patch.object(self.p, "_ap_model", return_value={"slug": "mock-model"}))
        def stop(*args):
            self.cancel.set()
            raise OSError()
        self.enterContext(patch.object(self.p, "_android_socket", side_effect=stop))
        with patch.object(self.p, "_ap_request") as post, self.assertRaises(self.p.PlanError):
            self.p._session_turn(self.key, {}, "", "rules", self.cancel)
        post.assert_not_called()
        self.assertFalse(self.p._channels)

    def test_no_http_replay_when_connection_drops_during_generation(self):
        self.enterContext(patch.object(self.p, "_ap_access_token", return_value="temporary"))
        self.enterContext(patch.object(self.p, "_ap_model", return_value={"slug": "mock-model"}))
        def factory(owner, token):
            owner.push("open", None)
            def send(body):
                owner.push("end", None)
                return True
            return NS(send=send, cancel=Mock())
        self.enterContext(patch.object(self.p, "_android_socket", factory))
        post = self.enterContext(patch.object(self.p, "_ap_request"))
        with patch.object(self.p, "plan_generate") as retry, self.assertRaises(self.p.PlanError):
            self.p._session_turn(self.key, {}, "", "rules", self.cancel)
        retry.assert_not_called()
        post.assert_not_called()
        self.assertFalse(self.p._channels)


if __name__ == "__main__":
    unittest.main()
