"""Synthetic, fully local tests for the shipped Android history and voice readers."""
import json
import sys
import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from test_plugin_ui import load_plugin, make_message


def voice(mid, text, final=True):
    message = make_message(mid, "")
    owner = message.messageOwner
    owner.media = NS(getClass=lambda: NS(getSimpleName=lambda: "TL_messageMediaDocument"), ttl_seconds=0)
    owner.voiceTranscriptionFinal = final
    owner.voiceTranscription = text
    message.isVoice = lambda: True
    message.isVoiceOnce = lambda: False
    return message


class HistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ui = load_plugin()

    def setUp(self):
        self.cancel = threading.Event()
        self.target = self.ui._HistoryTarget(1, 52, 0, "dialog")
        self.progress = Mock()
        self.raw = {}
        self.requests = []
        self.cached = {}
        self.storage = NS(
            getMessageWithCustomParamsOnlyInternal=Mock(side_effect=lambda mid, dialog: self.cached.get(mid)),
            getStorageQueue=lambda: NS(postRunnable=lambda runnable: runnable.run()))
        msg = Mock(side_effect=lambda account, owner, *args: self.raw[owner.id])
        msg.getDialogId.side_effect = lambda owner: self.raw[owner.id].getDialogId()
        msg.getTopicId.side_effect = lambda account, owner: getattr(owner, "topic", 0)
        msg.getSavedDialogId.side_effect = lambda user, owner: getattr(owner, "saved", 0)
        self.api = NS(send_request=self.send, get_messages_storage=lambda account: self.storage,
                      get_connections_manager=Mock(),
                      get_messages_controller=lambda account: NS(getInputPeer=lambda peer: peer))
        tl = NS(TL_messages_getHistory=lambda: NS(scope="dialog"),
                TL_messages_getReplies=lambda: NS(scope="replies"),
                TL_messages_getSavedHistory=lambda: NS(scope="saved"))
        self.enterContext(patch.dict(sys.modules, {
            "org.telegram.messenger": NS(MessageObject=msg), "org.telegram.tgnet": NS(TLRPC=tl),
            "client_utils": self.api,
        }))

    def send(self, req, callback, *, account):
        self.requests.append((account, req))
        eligible = sorted((mid for mid in self.raw if not req.offset_id or mid < req.offset_id), reverse=True)
        entries = [self.raw[mid].messageOwner for mid in eligible[:req.limit]]
        callback(NS(messages=NS(size=lambda: len(entries), get=entries.__getitem__)), None)
        return 80

    def load(self, count, enabled=True):
        return self.ui._load_history(self.target, count, enabled, self.cancel, self.progress)

    def test_refill_after_26_usable_in_the_newest_hundred(self):
        self.raw = {i: make_message(i, f"text-{i}") for i in range(1, 251)}
        for mid in range(151, 225):
            self.raw[mid].messageOwner.noforwards = True
        batch = self.load(100)
        self.assertEqual(len(batch.entries), 100)
        self.assertEqual(batch.scanned, 174)
        self.assertEqual(batch.requested, 100)
        self.assertEqual(min(batch.entries), 77)
        self.assertIn("Выбрано 100 из 100", batch.summary())
        self.assertNotIn("text-151", batch.text)
        self.assertEqual([r.offset_id for _, r in self.requests], [0, 151])
        self.raw[251] = make_message(251, "new")
        batch.verify(self.cancel, self.progress)

    def test_refill_clips_to_target_and_counts_only_missing_voices_within_range(self):
        self.raw = {i: make_message(i, str(i)) for i in range(1, 81)}
        self.raw[80] = voice(80, "", False)
        self.raw[11] = voice(11, "", False)
        batch = self.load(50)
        self.assertEqual(len(batch.entries), 50)
        self.assertEqual(min(batch.entries), 30)
        self.assertEqual(batch.missing, 1)
        self.assertEqual(batch.scanned, 51)

    def test_end_of_history_and_scan_cap_are_distinct(self):
        self.raw = {i: make_message(i, f"line-{i}") for i in range(1, 61)}
        for i in range(35, 61):
            self.raw[i].messageOwner.ttl_period = 1
        batch = self.load(100)
        self.assertEqual(len(batch.entries), 34)
        self.assertIn("История закончилась", batch.summary())
        with patch.object(self.ui, "_HISTORY_SCAN_MAX", 40):
            batch = self.load(100)
        self.assertEqual(len(batch.entries), 14)
        self.assertIn("предел поиска", batch.summary())

    def test_caption_without_media_or_spoiler(self):
        self.raw = {i: make_message(i, f"photo-{i}") for i in range(1, 5)}
        for mid, row in self.raw.items():
            row.messageOwner.media = NS(getClass=lambda: NS(getSimpleName=lambda: "TL_messageMediaPhoto"),
                                        ttl_seconds=1 if mid == 2 else 0, spoiler=mid == 3)
        self.assertEqual(set(self.load(4).entries), {1, 4})

    def test_exact_thousand_with_100_transcripts_and_recheck_after_new_messages(self):
        for i in range(1, 1081):
            self.raw[i] = voice(i, f"audio-{i}") if i % 10 == 0 else make_message(i, f"entry-{i}")
        batch = self.load(1000)
        self.assertEqual(len(batch.entries), 1000)
        self.assertEqual(batch.voices, 100)
        self.assertEqual(len(self.requests), 10)
        self.assertTrue(all(account == 1 and req.peer == 52 and req.limit == 100
                            for account, req in self.requests))
        self.assertTrue(batch.text.startswith("Собеседник: entry-81\n"))
        self.assertTrue(batch.text.endswith("[Голосовое] audio-1080"))
        self.assertEqual(batch.text.count("[Голосовое]"), 100)
        self.raw[1082] = make_message(1082, "New")
        batch.verify(self.cancel, self.progress)
        self.assertEqual(self.requests[10][1].offset_id, 1081)
        self.assertNotIn("New", batch.text)
        self.progress.assert_called_with(1000, 1000)

    def test_edited_or_deleted_selection_blocks_inference(self):
        self.raw = {1: make_message(1, "one"), 2: make_message(2, "two"), 3: voice(3, "three")}
        batch = self.load(3)
        selection = batch.select({1, 3})
        self.assertNotIn("two", selection.text)
        self.raw[2].messageOwner.message = "edited elsewhere"
        selection.verify(self.cancel, self.progress)
        self.raw[3].messageOwner.voiceTranscription = "changed"
        with self.assertRaisesRegex(self.ui.PlanError, "изменился"):
            selection.verify(self.cancel, self.progress)
        del self.raw[3]
        with self.assertRaises(self.ui.PlanError):
            selection.verify(self.cancel, self.progress)

    def test_media_partial_transcript_and_protected_content_never_become_text(self):
        self.raw = {i: voice(i, "forbidden") for i in range(1, 10)}
        self.raw[1].messageOwner.media.ttl_seconds = 1
        self.raw[2].isVoiceOnce = lambda: True
        self.raw[3].messageOwner.ayuDeleted = True
        self.raw[4].messageOwner.noforwards = True
        self.raw[5].messageOwner.fwd_from = object()
        self.raw[6].messageOwner.voiceTranscriptionFinal = False
        self.raw[7].getDialogId = lambda: 666
        self.raw[8].messageOwner.voiceTranscription = ""
        self.raw[9].messageOwner.voiceTranscription = "ready"
        self.cached[8] = NS(voiceTranscriptionFinal=True, voiceTranscription="stored")
        batch = self.load(9)
        self.assertEqual(batch.voices, 2)
        self.assertEqual(batch.missing, 1)
        self.assertIn("[Голосовое] ready", batch.text)
        self.assertIn("[Голосовое] stored", batch.text)
        self.assertNotIn("forbidden", batch.text)
        self.assertEqual({c.args for c in self.storage.getMessageWithCustomParamsOnlyInternal.call_args_list},
                         {(8, 52), (6, 52)})
        self.storage.getMessageWithCustomParamsOnlyInternal.reset_mock()
        self.assertFalse(self.load(9, False).entries)
        self.storage.getMessageWithCustomParamsOnlyInternal.assert_not_called()

    def test_chat_mode_and_topic_scope_are_checked(self):
        fragment = NS(getCurrentEncryptedChat=lambda: None, isPeerNoForwards=lambda: False,
                      getCurrentChat=lambda: NS(noforwards=False, ayuNoforwards=False, migrated_to=None),
                      getCurrentAccount=lambda: 1, getDialogId=lambda: 52, getTopicId=lambda: 7,
                      getThreadId=lambda: 7, getChatMode=lambda: 0, isThreadChat=lambda: True)
        self.target = self.ui._history_target(fragment)
        self.raw = {11: make_message(11, "other topic"), 12: make_message(12, "right topic")}
        for mid, topic in ((11, 8), (12, 7)):
            self.raw[mid].messageOwner.reply_to = NS(reply_to_top_id=topic, reply_to_msg_id=topic)
        batch = self.load(2)
        self.assertEqual(self.requests[0][1].scope, "replies")
        self.assertEqual(self.requests[0][1].msg_id, 7)
        self.assertEqual(batch.chosen, {12})
        fragment.getChatMode = lambda: 1
        with self.assertRaises(ValueError):
            self.ui._history_target(fragment)
        fragment.getChatMode = lambda: 0
        fragment.getCurrentEncryptedChat = lambda: object()
        with self.assertRaises(ValueError):
            self.ui._history_target(fragment)

    def test_history_boundaries_cancel_and_flood_wait(self):
        for count in (0, -1, 1001, 2.5, True):
            with self.assertRaises(self.ui.PlanError):
                self.load(count)
        self.assertFalse(self.requests)
        self.cancel.set()
        with self.assertRaises(self.ui.PlanError):
            self.load(5)
        self.assertFalse(self.requests)
        self.cancel.clear()
        self.api.send_request = lambda req, cb, account: cb(None, NS(text="FLOOD_WAIT_2"))
        with self.assertRaisesRegex(self.ui.PlanError, "паузу"):
            self.load(5)

    def test_large_request_preserves_order_private_context_and_quoted_material(self):
        entries = {i: self.ui._HistoryEntry(i, 2, False, f"{i} " + "много текста 🙂 " * 55, False)
                   for i in range(1, 1001)}
        batch = self.ui._HistoryBatch(self.target, entries, len(entries), 1000, 0, True)
        self.assertGreater(len(batch.parts), 8)
        self.assertTrue(all(len(p.encode("utf-8")) <= self.ui._DIRECT_BYTES for p in batch.parts))
        self.assertEqual("".join(batch.parts), batch.text)
        rules, data = self.ui._android_request("analysis", "", batch.text, "private", {
            "entries": [{"kind": "example", "preferred": "example"}]}, False, history=True)
        requests = []
        def fake(wire, instructions, cancelled):
            requests.append(json.loads(wire))
            return f"summary {len(requests)}"
        with patch.object(self.ui, "plan_generate", fake):
            self.ui._history_generate(batch, json.dumps(data), rules, self.cancel, self.progress)
        self.assertEqual(len(requests), batch.calls)
        self.assertEqual([p["discussion_material"] for p in requests[:len(batch.parts)]], batch.parts)
        for request in requests[:-1]:
            self.assertNotIn("style_examples", request)
            self.assertNotIn("personal_context", request)
        self.assertEqual(requests[-1]["personal_context"], "private")
        self.assertEqual(requests[-1]["style_examples"], ["example"])
        self.progress.assert_called_with(batch.calls, batch.calls)

    def test_cancel_stops_after_first_chunk_without_a_final_request(self):
        batch = NS(text="abc", parts=["a", "b", "c"], calls=4, chosen={1})
        def first(*args):
            self.cancel.set()
            return "summary"
        with patch.object(self.ui, "plan_generate", side_effect=first) as generate:
            with self.assertRaises(self.ui.PlanError):
                self.ui._history_generate(batch, '{"discussion_material":"abc","question":"q"}', "",
                                          self.cancel, self.progress)
            generate.assert_called_once()

    def test_one_chunk_has_no_extra_generation(self):
        self.raw = {51: make_message(51, "привет")}
        batch = self.load(1)
        self.assertEqual(batch.calls, 1)
        wire = json.dumps({"discussion_material": batch.text})
        with patch.object(self.ui, "plan_generate", return_value="reply") as generate:
            self.assertEqual(self.ui._history_generate(batch, wire, "rules", self.cancel, self.progress), "reply")
            generate.assert_called_once_with(wire, "rules", self.cancel)
