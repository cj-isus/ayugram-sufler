"""Regression checks for the same single-file module loaded by AyuGram."""
import json
from types import SimpleNamespace
import sys
import time
import unittest
from unittest.mock import MagicMock, Mock, patch

import build_plugin


def load_plugin():
    modules = {name: MagicMock() for name in (
        "android", "android.animation", "android.app", "android.os", "android.content", "android.content.res",
        "android.net", "android.graphics", "android.graphics.drawable", "android.text",
        "android.view", "android.view.inputmethod", "android.widget", "java", "java.lang",
        "android_utils", "base_plugin", "client_utils", "org", "org.telegram",
        "org.telegram.messenger", "org.telegram.ui", "org.telegram.ui.ActionBar",
        "ui", "ui.bulletin", "ui.settings",
    )}
    modules["base_plugin"].BasePlugin = object
    modules["java"].dynamic_proxy = lambda interface: object
    for kind in ("Text", "Header", "Selector", "Divider", "Switch"):
        setattr(modules["ui.settings"], kind, SimpleNamespace)
    source = "\n\n\n".join(path.read_text(encoding="utf-8").strip() for path in build_plugin.SOURCES)
    plugin = SimpleNamespace()
    with patch.dict(sys.modules, modules):
        exec(compile(source, "sufler.plugin", "exec"), vars(plugin))
    return plugin


def make_message(message_id, text, author=12):
    owner = SimpleNamespace(
        id=message_id, message=text, ayuDeleted=False, noforwards=False, ayuNoforwards=False,
        ttl=0, ttl_period=0, destroyTime=0, destroyTimeMillis=0, action=None, fwd_from=None,
        restriction_reason=SimpleNamespace(isEmpty=lambda: True), media=None,
        getClass=lambda: SimpleNamespace(getSimpleName=lambda: "TL_message"),
    )
    return SimpleNamespace(
        messageOwner=owner, deleted=False, getDialogId=lambda: 52, isEphemeral=lambda: False,
        isSecretMedia=lambda: False, canForwardMessage=lambda: True, isOutOwner=lambda: author == 7,
        getSenderId=lambda: author,
    )


class PluginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ui = load_plugin()

    def setUp(self):
        self.fragment = Mock()
        self.fragment.getCurrentAccount.return_value = 1
        self.fragment.getDialogId.return_value = 52
        self.fragment.getTopicId.return_value = 0
        self.fragment.getCurrentEncryptedChat.return_value = None
        self.fragment.getReplyMessage.return_value = None
        self.fragment.isPeerNoForwards.return_value = False
        self.fragment.getCurrentChat.return_value = SimpleNamespace(
            noforwards=False, ayuNoforwards=False, migrated_to=None)
        activity = self.fragment.getParentActivity.return_value
        activity.isDestroyed.return_value = activity.isFinishing.return_value = False
        activity.hasWindowFocus.return_value = True
        activity.getResources.return_value.getIdentifier.return_value = 117
        self.config = self.ui.UserConfig.getInstance.return_value
        self.config.getClientUserId.return_value = 7
        self.enterContext(patch.object(self.ui, "get_last_fragment", return_value=self.fragment))
        self.enterContext(patch.object(self.ui, "run_on_ui_thread", side_effect=lambda fn, *args: fn()))
        self.plugin = self.ui.AyuPrompterPlugin()
        self.plugin.panel = None
        self.plugin.loaded = True
        self.plugin.hint_chats = set()
        self.plugin.last_hint = None
        self.plugin.get_setting = lambda key, default: default
        self.plugin.set_setting = Mock()
        self.sheet = Mock()
        self.sheet.fields = {"material": Mock(), "question": Mock()}
        self.sheet.read.side_effect = lambda name, default="": default
        self.enterContext(patch.object(self.ui, "_Sheet", return_value=self.sheet))
        self.panel = self.ui._PrompterPanel(self.plugin, self.fragment)
        self.plugin.panel = self.panel
        self.composer = self.fragment.getChatActivityEnterView.return_value
        self.composer.isEditingMessage.return_value = self.composer.isRecordingAudioVideo.return_value = False
        self.field = self.composer.getEditField.return_value
        self.field.isShown.return_value = self.field.isEnabled.return_value = True
        self.field.getText.return_value = MagicMock()
        self.field.getText.return_value.__str__.return_value = ""
        self.field.getText.return_value.length.return_value = 0
        self.field.getSelectionEnd.return_value = 0

    def cells(self, *messages):
        view = self.fragment.getChatListView.return_value
        view.getChildCount.return_value = len(messages)
        view.getHeight.return_value = 150
        cells = [SimpleNamespace(isShown=lambda: True, getTop=lambda: 0, getBottom=lambda: 40,
                                 getMessageObject=lambda obj=m: obj) for m in messages]
        view.getChildAt.side_effect = cells.__getitem__
        return cells

    def test_account_settings_do_not_touch_chat_history(self):
        fragment = self.fragment
        self.plugin.panel = None
        fragment.getDialogId.reset_mock()
        with patch.object(self.ui._PrompterPanel, "account") as account:
            self.plugin.create_settings()[0].on_click(None)
            account.assert_called_once()
            self.assertTrue(self.plugin.panel.current())
            fragment.getChatListView.assert_not_called()
            fragment.getDialogId.assert_not_called()

    def test_native_pages_expose_all_controls_once_and_open_without_chat(self):
        controls = {}
        def visit(rows):
            for item in rows:
                if hasattr(item, "key"):
                    self.assertNotIn(item.key, controls)
                    controls[item.key] = item
                if hasattr(item, "create_sub_fragment"):
                    visit(item.create_sub_fragment())
        self.fragment.getChatListView.reset_mock()
        visit(self.plugin.create_settings())
        keys = set(self.ui._PICKERS) | set(self.ui._FLAGS)
        self.assertEqual(set(controls), {self.ui._pref_key(key) for key in keys})
        for key, (_, default, labels) in self.ui._PICKERS.items():
            item = controls[self.ui._pref_key(key)]
            self.assertEqual((item.default, item.items), (default, list(labels)))
        self.fragment.getChatListView.assert_not_called()
        self.plugin.set_setting.assert_not_called()

    def with_preferences(self, **items):
        saved = {self.ui._pref_key(name): v for name, v in items.items()}
        self.plugin.get_setting = lambda key, default: saved.get(key, default)
        self.panel = self.ui._PrompterPanel(self.plugin, self.fragment)
        self.plugin.panel = self.panel
        return self.panel

    def test_defaults_are_safe_when_host_returns_invalid_or_string_settings(self):
        panel = self.with_preferences(start=-1, recent="100", style="false", review="1", tool_short=0,
                                      tool_formal="true", language=None, tone={}, length=4)
        self.assertEqual(panel.mode, "reply")
        self.assertEqual(panel.prefs.limit, 5)
        self.assertFalse(panel.use_style)
        self.assertTrue(panel.prefs.review)
        self.assertEqual(panel.prefs.writing, [])
        self.assertEqual(panel.prefs.tools, ("Мягче", "Прямее", "Деловее"))

    def test_user_choices_control_mode_visible_message_count_and_tools(self):
        self.cells(*(make_message(i, str(i)) for i in range(1, 13)))
        for index, count in enumerate([1, 3, 5, 10, 12]):
            panel = self.with_preferences(start=1, recent=index, tool_short=False, tool_proof=True)
            self.assertEqual(panel.mode, "analysis")
            panel.pick_messages(recent=True)
            self.assertEqual(len(panel.source), count)
            self.assertEqual(panel.source[-1][2], "12")
        panel.reply("Привет")
        self.assertEqual([title for title, _ in self.sheet.actions.call_args.args[0]],
                         ["Мягче", "Прямее", "Исправить ошибки"])

    def test_preferred_tone_language_and_length_are_trusted_defaults_only_for_replies(self):
        panel = self.with_preferences(tone=1, language=1, length=2, analysis=1, start=1)
        panel.material = "Успеем завтра?"
        panel.submit = Mock()
        panel.review()
        self.sheet.action.call_args.args[1]()
        wire, rules, _ = panel.submit.call_args.args
        self.assertIn("дружелюбный", rules)
        self.assertIn("русский", rules)
        self.assertIn("пара предложений", rules)
        self.assertNotIn("80–120", rules)
        self.assertNotIn("дружелюбный", wire)
        self.assertIn("80–120", self.ui._Preferences(SimpleNamespace(get_setting=lambda k,d: d))
                      .instructions("analysis", "rules"))
        panel.mode = "question"
        panel.profile = Mock(side_effect=AssertionError("Personal style is irrelevant to a private question"))
        panel.review(inline=True)
        _, rules, _ = panel.submit.call_args.args
        self.assertNotIn("дружелюбный", rules)
        panel.profile.assert_not_called()

    def test_forced_preview_applies_to_single_message_and_rewrites(self):
        panel = self.with_preferences(review=True)
        panel.source = [(make_message(1, "Как дела?"), "Собеседник", "Как дела?")]
        panel.submit = Mock()
        self.assertFalse(panel.can_submit_inline())
        panel.review(inline=True)
        panel.submit.assert_not_called()
        self.sheet.read.side_effect = lambda name, *args: "Только текущая правка"
        panel.reply("Начальный текст")
        dict(self.sheet.actions.call_args.args[0])["Короче"]()
        panel.submit.assert_not_called()
        self.assertEqual(self.sheet.action.call_args.args[0], "Переписать")
        self.sheet.action.call_args.args[1]()
        payload = json.loads(panel.submit.call_args.args[0])
        self.assertFalse(payload["discussion_material"])
        self.assertEqual(payload["previous_reply"], "Только текущая правка")

    def test_hiding_all_tools_still_allows_edit_and_insert(self):
        panel = self.with_preferences(**{"tool_" + k: False for k, _, _ in self.ui._TOOLS})
        panel.reply("Ответ")
        self.sheet.actions.assert_not_called()
        self.assertEqual(self.sheet.input.call_args.args[0], "answer")
        self.assertEqual(self.sheet.action.call_args.args[0], "В черновик")

    def test_style_rules_round_trip_without_overwriting_examples(self):
        samples = [{"id": 7, "kind": "example", "preferred": "давай в 8", "draft": None}]
        saved = {self.panel.profile_key: json.dumps({"entries": samples})}
        self.plugin.get_setting = saved.get
        self.plugin.set_setting = saved.__setitem__
        note = "пишу с маленькой буквы, без точки"
        for value in (note, ""):
            self.panel.style_note(self.panel.profile().get("note", ""), Mock())
            changed = self.sheet.watch.call_args.args[1]
            changed("x" * 401)
            self.sheet.action.return_value.setEnabled.assert_called_with(False)
            changed(value)
            self.sheet.action.return_value.setEnabled.assert_called_with(True)
            self.sheet.read.side_effect = lambda name, *args: value
            self.sheet.action.call_args.args[1]()
            result = self.panel.profile()
            self.assertEqual(result["entries"], samples)
            self.assertEqual(result.get("note", ""), value)
        self.assertNotIn("note", self.panel.profile())

    def test_style_note_requires_review_and_is_not_trusted_or_sent_on_private_questions(self):
        note = "На ты. Не добавляй эмодзи."
        self.plugin.get_setting = lambda *a: json.dumps({"entries": [], "note": note})
        self.panel.material = "В субботу?"
        self.panel.submit = Mock()
        self.assertFalse(self.panel.can_submit_inline())
        self.panel.review(inline=True)
        self.panel.submit.assert_not_called()
        self.sheet.action.call_args.args[1]()
        wire, rules, _ = self.panel.submit.call_args.args
        self.assertEqual(json.loads(wire)["style_note"], note)
        self.assertNotIn(note, rules)
        self.assertIn(("Мои правила", note), list(self.ui._request_sections(json.loads(wire))))
        self.panel.mode = "question"
        self.panel.review(inline=True)
        self.assertNotIn("style_note", json.loads(self.panel.submit.call_args.args[0]))
        self.panel.mode = "reply"
        self.panel.use_style = False
        self.panel.review(inline=True)
        self.assertNotIn("style_note", json.loads(self.panel.submit.call_args.args[0]))

    def test_pause_mutes_hints_without_losing_enabled_chats(self):
        self.plugin.panel = None
        self.plugin.hint_chats.add(self.ui._hint_key(self.fragment))
        self.plugin.get_setting = lambda key, default: True if key == "ui_v1_pause" else default
        with patch.object(self.ui.BulletinHelper, "show_with_button") as bulletin:
            self.plugin.offer_hint(1, 52, 4)
            bulletin.assert_not_called()
        self.fragment.getChatListView.assert_not_called()
        self.assertEqual(len(self.plugin.hint_chats), 1)

    def test_composer_shortcut_uses_current_reply_and_draft_without_a_request(self):
        self.fragment.getReplyMessage.return_value = make_message(24, "Завтра?")
        field_text = self.field.getText.return_value
        field_text.length.return_value = 10
        field_text.__str__.return_value = "Скорее нет"
        self.panel.submit = Mock()
        self.panel.from_composer("smart")
        self.assertEqual(self.panel.draft, "Скорее нет")
        self.assertEqual(self.ui._quote_text(self.panel.source), "Собеседник: Завтра?")
        self.assertEqual(self.sheet.action.call_args.args[0], "Проверить запрос")
        self.panel.submit.assert_not_called()
        self.fragment.getChatListView.assert_not_called()
        field_text.insert.assert_not_called()

    def test_short_explicit_draft_can_be_improved_from_the_same_page(self):
        self.panel.draft = "договорились!"
        self.panel.submit = Mock()
        self.panel.compose()
        self.assertEqual(self.sheet.action.call_args.args[0], "Улучшить черновик")
        self.sheet.quote.assert_called_once_with("Ваш черновик", "договорились!", full=True)
        self.panel.submit.assert_not_called()
        self.sheet.action.call_args.args[1]()
        payload = json.loads(self.panel.submit.call_args.args[0])
        self.assertEqual(payload["previous_reply"], "договорились!")
        self.panel.draft = "X" * 250
        self.assertFalse(self.panel.can_submit_inline())
        self.panel.draft = "привет"
        self.panel.personal = "не упоминать"
        self.assertFalse(self.panel.can_submit_inline())

    def test_history_selection_keeps_question_input_for_every_mode(self):
        target = self.ui._HistoryTarget(1, 52, 0, "dialog")
        rows = {8: self.ui._HistoryEntry(8, 2, False, "Завтра?", False)}
        self.panel.batch = self.ui._HistoryBatch(target, rows, 1, 8, 0, True)
        for mode in self.ui._TABS:
            self.panel.mode = mode
            self.panel.compose()
            self.assertEqual(self.sheet.input.call_args.args[0], "question")
            self.assertEqual(self.sheet.action.call_args.args[0], "Проверить запрос")

    def test_long_press_starts_with_default_volume_and_does_not_read_until_an_action(self):
        self.fragment.getReplyMessage.return_value = None
        self.fragment.getChatMode.return_value = 0
        self.fragment.getThreadId.return_value = 0
        self.fragment.isThreadChat.return_value = False
        self.panel.submit = Mock()
        with patch.object(self.ui, "_load_history") as load:
            self.panel.from_composer("detail")
            self.assertTrue(self.panel.default_history)
            self.assertEqual(self.sheet.quote.call_args.args[0], "История чата")
            self.assertIn("100 сообщений", self.sheet.quote.call_args.args[1])
            self.assertEqual(self.sheet.input.call_args.args[0], "question")
            self.sheet.tabs.call_args.args[2]("analysis")
            self.assertEqual(self.sheet.input.call_args.args[2], "Что важно разобрать?")
            load.assert_not_called()
            self.panel.run = Mock()
            self.sheet.action.call_args.args[1]()
            self.panel.run.assert_called_once()
            entries = {23: self.ui._HistoryEntry(23, 9, False, "Завтра?", False)}
            target = self.ui._history_target(self.fragment)
            batch = self.ui._HistoryBatch(target, entries, 1, 23, 0, True)
            self.panel.run.call_args.args[2](batch)
            self.assertEqual(self.panel.mode, "analysis")
            self.assertEqual(self.sheet.action.call_args.args[0], "Разобрать переписку")
            self.assertIs(self.panel.batch, batch)
            self.panel.submit.assert_not_called()

    def test_loading_a_range_selects_everything_without_a_picker(self):
        self.fragment.getChatMode.return_value = 0
        self.fragment.getThreadId.return_value = 0
        self.fragment.isThreadChat.return_value = False
        target = self.ui._history_target(self.fragment)
        entries = {i: self.ui._HistoryEntry(i, 2, False, str(i), False) for i in range(1, 101)}
        batch = self.ui._HistoryBatch(target, entries, 157, 145, 0, True)
        self.panel.run = Mock()
        browser = self.ui._HistoryBrowser(self.panel)
        browser.browse = Mock()
        browser.load()
        self.panel.run.call_args.args[2](batch)
        browser.browse.assert_not_called()
        self.assertEqual(len(self.panel.batch.chosen), 100)
        self.assertEqual(self.sheet.action.call_args.args[0], "Проверить запрос")

    def quick_slot(self, initial=""):
        self.plugin.panel = None
        self.fragment.getChatMode.return_value = 0
        self.fragment.getThreadId.return_value = 0
        self.fragment.isThreadChat.return_value = False
        editable = self.field.getText.return_value
        editable.__str__.return_value = initial
        editable.length.return_value = len(initial.encode("utf-16-le")) // 2
        def replace(start, end, text):
            self.assertEqual((start, end), (0, editable.length()))
            editable.__str__.return_value = str(text)
            editable.length.return_value = len(str(text).encode("utf-16-le")) // 2
        editable.replace.side_effect = replace
        slot = self.ui._ComposerSlot.__new__(self.ui._ComposerSlot)
        slot.field, slot.plugin, slot.composer = self.field, self.plugin, self.composer
        slot.fragment, slot.removed, slot.quick = self.fragment, False, None
        slot.last_inserted = None
        self.plugin.composer_slot = slot
        self.plugin.open_panel = Mock()
        self.enterContext(patch.object(self.ui, "_set_thinking"))
        self.enterContext(patch.object(self.ui, "_quick_bulletin"))
        return slot

    def test_short_tap_is_one_step_long_press_is_control_panel(self):
        slot = self.quick_slot()
        with patch.object(self.ui, "_start_quick") as start:
            slot.open(False)
            start.assert_called_once_with(slot)
            self.plugin.open_panel.assert_not_called()
            slot.open(True)
            self.plugin.open_panel.assert_called_once_with({"fragment": self.fragment}, shortcut="detail")
            self.plugin.get_setting = lambda key, default: True if key == "ui_v1_review" else default
            slot.open(False)
            self.assertEqual(self.plugin.open_panel.call_args.kwargs["shortcut"], "review")
            start.assert_called_once()

    def test_quick_inserts_into_empty_editor_or_replaces_only_prior_suggestion(self):
        slot = self.quick_slot()
        field = self.field.getText.return_value
        field.length.return_value = 0
        slot.quick = self.ui._QuickJob(slot, self.ui._history_target(self.fragment))
        slot.quick.finish(("ответ", 100, "connected"))
        field.replace.assert_called_once_with(0, 0, "ответ")
        self.assertEqual(slot.last_inserted, self.ui._digest("ответ"))
        field.__str__.return_value = "ответ"
        field.length.return_value = 5
        slot.quick = self.ui._QuickJob(slot, self.ui._history_target(self.fragment))
        slot.quick.finish(("ещё", 1, "continued"))
        field.replace.assert_called_with(0, 5, "ещё")
        self.plugin.open_panel.assert_not_called()
        self.composer.sendMessage.assert_not_called()

    def test_pending_signal_is_created_only_on_insertion_and_cleared_on_undo_or_expiry(self):
        slot = self.quick_slot()
        target = self.ui._history_target(self.fragment)
        field = self.field.getText.return_value
        slot.quick = job = self.ui._QuickJob(slot, target)
        offer = job.selection.offered = self.ui._OfferedDraft(job.key, "once", 3, "мой ответ", ["запасной"], "low")
        with patch.object(self.ui, "run_on_ui_thread", side_effect=ValueError("timer unavailable")):
            job.finish(("мой ответ", 0, "connected"))
        self.assertFalse(offer.others)
        self.plugin.open_panel.assert_not_called()
        pending = self.ui._pending_feedback(self.plugin)
        self.assertFalse(hasattr(pending[job.key], "others"))
        slot.clear_offer()
        self.assertEqual(self.ui._QuickJob(slot, target).selection.previous.words, offer.words)
        pending[job.key].created -= 950
        self.assertIsNone(self.ui._QuickJob(slot, target).selection.previous)
        self.plugin.pending_feedback[job.key] = self.ui._SentSignal(offer)
        field.__str__.return_value = "мой ответ"
        self.ui._quick_bulletin.call_args.args[-1]()
        self.assertEqual(self.plugin.pending_feedback, {})
        self.assertIsNone(slot.last_inserted)
        self.composer.sendMessage.assert_not_called()

    def test_quick_preserves_a_manual_draft_and_typing_while_busy(self):
        slot = self.quick_slot("мой текст")
        field = self.field.getText.return_value
        for start in ("мой текст", ""):
            self.plugin.open_panel.reset_mock()
            field.__str__.return_value = start
            slot.quick = self.ui._QuickJob(slot, self.ui._history_target(self.fragment))
            field.__str__.return_value = "мой текст"
            slot.quick.finish(("ответ", 1, "local"))
            self.plugin.open_panel.assert_not_called()
            self.assertEqual(self.ui._quick_bulletin.call_args.args[1:3], ("Ответ готов", "Показать"))
            self.ui._quick_bulletin.call_args.args[-1]()
            self.plugin.open_panel.assert_called_with({"fragment": self.fragment}, suggestion="ответ")
        field.replace.assert_not_called()

    def test_user_text_opens_actions_before_history_or_model_and_long_press_stays_detailed(self):
        slot = self.quick_slot("подготовь ответ")
        with patch.object(self.ui, "_start_quick") as start, patch.object(self.ui, "_load_history") as load:
            slot.open(False)
            self.plugin.open_panel.assert_called_once_with({"fragment": self.fragment}, shortcut="draft")
            start.assert_not_called()
            load.assert_not_called()
            slot.open(True)
            self.assertEqual(self.plugin.open_panel.call_args.kwargs["shortcut"], "detail")
            slot.last_inserted = self.ui._digest("подготовь ответ")
            slot.open(False)
            start.assert_called_once_with(slot)

    def test_default_draft_action_is_configurable_and_review_never_bypassed(self):
        for index, mode in enumerate(("rewrite", "extend", "ask"), 1):
            slot = self.quick_slot("что написать")
            self.plugin.get_setting = lambda key, default: index if key == "ui_v1_draft_action" else default
            with patch.object(self.ui, "_start_quick") as start:
                slot.open(False)
                self.assertEqual(start.call_args.args[1].mode, mode)
                self.assertTrue(start.call_args.args[1].context)
                self.plugin.get_setting = lambda key, default: {"ui_v1_draft_action": index,
                                                                "ui_v1_review": True}.get(key, default)
                slot.open(False)
                self.assertEqual(start.call_count, 1)
                self.assertEqual(self.plugin.open_panel.call_args.kwargs["shortcut"], "draft")

    def test_empty_shortcut_is_independent_of_actions_on_manual_text(self):
        for index, mode in enumerate(self.ui._COMPOSER_MODES[1:], 1):
            slot = self.quick_slot("подготовь пример")
            self.plugin.get_setting = lambda key, default: index if key == "ui_v1_button_action" else default
            with patch.object(self.ui, "_start_quick") as start:
                slot.open(False)
                self.assertEqual(self.plugin.open_panel.call_args.kwargs["shortcut"], "draft")
                slot.open(True)
                self.assertEqual(self.plugin.open_panel.call_args.kwargs["shortcut"], "detail")
                self.field.getText.return_value.__str__.return_value = ""
                slot.open(False)
                self.assertEqual(self.plugin.open_panel.call_args.kwargs["shortcut"], mode)
                start.assert_not_called()

    def test_inline_undo_and_redo_preserve_text_and_require_same_editor(self):
        for mode in ("rewrite", "quick"):
            initial = "согласуем позже" if mode == "rewrite" else ""
            slot = self.quick_slot(initial)
            job = (self.ui._DraftJob(slot, mode, False) if initial
                   else self.ui._QuickJob(slot, self.ui._history_target(self.fragment)))
            slot.quick = job
            field = self.field.getText.return_value
            with patch.object(self.ui, "_show_notice", return_value=True) as notice, \
                    patch.object(self.ui, "_start_quick") as start, patch.object(self.ui, "plan_generate") as ask:
                job.finish(("давай обсудим вечером", 0, "local"))
                self.assertEqual(notice.call_args.args[2], "Вернуть" if initial else "Убрать")
                self.assertEqual(str(field), "давай обсудим вечером")
                notice.call_args.args[3]()
                self.assertEqual(str(field), initial)
                self.assertEqual(notice.call_args.args[2], "Повторить")
                notice.call_args.args[3]()
                self.assertEqual(str(field), "давай обсудим вечером")
                notice.call_args.args[3]()
                self.assertEqual(str(field), initial)
                redo = notice.call_args.args[3]
                field.__str__.return_value = "теперь пишу сам"
                redo()
                self.assertEqual(str(field), "теперь пишу сам")
                field.__str__.return_value = initial
                slot.removed = True
                redo()
                self.assertEqual(str(field), initial)
                start.assert_not_called()
                ask.assert_not_called()
                self.composer.sendMessage.assert_not_called()

    def test_cached_notice_requires_an_actual_unmodified_live_offer(self):
        slot = self.quick_slot()
        slot.quick = job = self.ui._QuickJob(slot, self.ui._history_target(self.fragment))
        job.selection.offered = self.ui._OfferedDraft(job.key, "x", 5, "добрый день", ["привет"], "low")
        with patch.object(self.ui, "run_on_ui_thread"), patch.object(self.ui, "_show_notice", return_value=True) as notice:
            job.finish(("добрый день", 100, "connected"))
            another = notice.call_args.kwargs["more"]
            with patch.object(self.ui, "_start_quick") as start:
                another()
                follow_up = start.call_args.args[1]
                self.assertTrue(follow_up.selection.cached_only)
                self.assertTrue(follow_up.own_draft)
                start.reset_mock()
                self.field.getText.return_value.__str__.return_value = "привет всем"
                another()
                start.assert_not_called()

    def test_undo_then_redo_restores_the_original_choices_without_extending_expiry(self):
        slot = self.quick_slot()
        slot.quick = job = self.ui._QuickJob(slot, self.ui._history_target(self.fragment))
        offer = job.selection.offered = self.ui._OfferedDraft(job.key, "x", 5, "добрый день", ["привет"], "low")
        expiry = offer.expires
        with patch.object(self.ui, "run_on_ui_thread") as timer, \
                patch.object(self.ui, "_show_notice", return_value=True) as notice:
            job.finish(("добрый день", 100, "connected"))
            notice.call_args.args[3]()
            self.assertIsNone(slot.offered)
            self.assertNotIn(job.key, self.ui._pending_feedback(self.plugin))
            self.assertIsNone(self.ui._QuickJob(slot, job.target).selection.previous)
            notice.call_args.args[3]()
            self.assertIs(slot.offered, offer)
            self.assertEqual(offer.others, ("привет",))
            self.assertTrue(notice.call_args.kwargs["more"])
            self.assertEqual(offer.expires, expiry)
            timer.assert_called_once()
            notice.call_args.args[3]()
            timer.call_args.args[0]()
            notice.call_args.args[3]()
            self.assertFalse(offer.others)
            self.assertIsNone(notice.call_args.kwargs["more"])
            timer.assert_called_once()

    def test_action_strip_preserves_last_question_and_has_bounded_lift(self):
        above = self.ui._above_last_row
        dp = lambda n: n
        self.assertEqual(above(500, 48, None, dp), 500)
        self.assertEqual(above(500, 48, (200, 320), dp), 500)
        self.assertEqual(above(500, 48, (452, 501), dp), 446)
        self.assertEqual(above(500, 48, (60, 500), dp), 404)
        self.assertEqual(above(500, 48, (511, 565), dp), 500)
        self.assertEqual(above(151, 68, (105, 150), dp), 151)
        self.assertGreaterEqual(above(200, 68, (108, 206), dp) - 68, 84)
        self.assertEqual(above(1000, 96, (904, 1002), lambda n: 2 * n), 892)

    def test_strip_cleanup_drops_the_timer_and_listener_even_if_editor_detached(self):
        slot = self.quick_slot()
        notice = self.ui._ComposerNotice.__new__(self.ui._ComposerNotice)
        slot.notice, notice.slot = notice, slot
        notice.watcher = watcher = self.ui._FirstEdit(notice)
        notice.expiry = expiry = Mock()
        notice.root, notice.bar, notice.layout, notice.buttons = Mock(), Mock(), Mock(), [Mock()]
        notice.bar.getParent.return_value = notice.root
        self.field.removeTextChangedListener.side_effect = ValueError("detached")
        notice.close()
        notice.close()
        self.assertIsNone(watcher.notice)
        self.assertIsNone(slot.notice)
        self.assertIsNone(notice.expiry)
        notice.root.removeOnLayoutChangeListener.assert_called_once_with(notice.layout)
        notice.root.removeView.assert_called_once_with(notice.bar)
        notice.bar.removeCallbacks.assert_called_once_with(expiry)
        notice.buttons[0].setOnClickListener.assert_called_once_with(None)
        self.field.removeTextChangedListener.assert_called_once_with(watcher)

    def test_pending_answer_does_not_open_a_window_or_follow_the_user_into_another_chat(self):
        slot = self.quick_slot("моя просьба")
        slot.quick = job = self.ui._DraftJob(slot, "ask", True)
        job.batch = Mock()
        self.field.getText.return_value.__str__.return_value = "теперь пишу сам"
        with patch.object(self.ui, "_show_notice", return_value=True) as notice:
            job.finish(("личный ответ", 0, "separate"))
            self.assertIsNone(job.batch)
            self.plugin.open_panel.assert_not_called()
            self.assertEqual(notice.call_args.args[1:3], ("Ответ готов", "Показать"))
            self.assertTrue(notice.call_args.kwargs["pending"])
            self.fragment.getDialogId.return_value = 900
            notice.call_args.args[3]()
            self.plugin.open_panel.assert_not_called()
            self.field.getText.return_value.replace.assert_not_called()

    def test_notice_lifetime_and_fallback_respect_user_settings(self):
        slot = self.quick_slot()
        with patch.object(self.ui, "_ComposerNotice") as notice:
            for index, lifetime in enumerate((8, 15, 30, 0)):
                self.plugin.get_setting = lambda key, default: index if key == "ui_v1_notice" else default
                notice.reset_mock()
                self.ui._show_notice(slot, "Готово", "Вернуть", lambda: None)
                if lifetime:
                    notice.return_value.show.assert_called_once_with(lifetime)
                else:
                    notice.assert_not_called()
            self.ui._show_notice(slot, "Готово", "Показать", lambda: None, pending=True)
            notice.return_value.show.assert_called_once_with(25)

    def test_first_edit_hides_undo_without_reading_new_text_or_owning_the_editor(self):
        slot = self.quick_slot()
        slot.last_inserted = "previous"
        showing = SimpleNamespace(slot=slot, closing=False, close=Mock())
        old = self.ui._FirstEdit(showing)
        draft = MagicMock()
        old.beforeTextChanged(draft, 0, 0, 1)
        old.onTextChanged(draft, 0, 0, 1)
        old.afterTextChanged(draft)
        old.afterTextChanged(draft)
        self.assertIsNone(slot.last_inserted)
        draft.__str__.assert_not_called()
        self.field.post.assert_called_once()
        self.field.post.call_args.args[0].run()
        showing.close.assert_called_once()
        self.field.getText.return_value.replace.assert_not_called()

    def test_notice_timing_respects_accessibility_and_never_reduces_the_user_setting(self):
        activity = Mock()
        timeout = activity.getSystemService.return_value.getRecommendedTimeoutMillis
        timeout.return_value = 20000
        self.assertEqual(self.ui._action_timeout(activity, 8), 20000)
        timeout.assert_called_once_with(8000, 6)
        self.assertEqual(self.ui._action_timeout(activity, 30), 30000)
        timeout.side_effect = AttributeError("older Android")
        self.assertEqual(self.ui._action_timeout(activity, 15), 15000)

    def test_undo_restores_exact_unicode_text_and_selection_for_both_composer_routes(self):
        initial = "🪄  давай в понедельник\nя к этому времени  "
        for mode, start, end in (("quick", 4, 9), ("rewrite", 9, 4), ("rewrite", 7, 7)):
            slot = self.quick_slot(initial)
            self.field.getSelectionStart.return_value = start
            self.field.getSelectionEnd.return_value = end
            slot.last_inserted = self.ui._digest(initial)
            slot.quick = job = (self.ui._QuickJob(slot, self.ui._history_target(slot.fragment))
                                if mode == "quick" else self.ui._DraftJob(slot, mode, False))
            with patch.object(self.ui, "_show_notice", return_value=True) as notice:
                job.finish(("давай в понедельник", 0, "local"))
                notice.call_args.args[3]()
                self.assertEqual(str(self.field.getText()), initial)
                self.field.setSelection.assert_called_with(*((start, end) if start != end else (end,)))
                self.composer.sendMessage.assert_not_called()

    def test_quick_rejects_truncated_insertion_without_offering_it_for_learning(self):
        slot = self.quick_slot()
        slot.quick = job = self.ui._QuickJob(slot, self.ui._history_target(self.fragment))
        field = self.field.getText.return_value
        field.replace.side_effect = lambda start, end, text: setattr(field.__str__, "return_value", text[:3])
        job.finish(("длинный ответ", 0, "local"))
        self.assertEqual(str(field), "")
        self.assertIsNone(slot.last_inserted)
        self.assertFalse(self.ui._pending_feedback(self.plugin))
        self.plugin.open_panel.assert_called_once_with({"fragment": self.fragment}, suggestion="длинный ответ")

    def test_draft_menu_stale_input_and_saved_messages(self):
        slot = self.quick_slot("оставь как есть")
        self.fragment.getDialogId.return_value = self.config.getClientUserId.return_value
        self.assertFalse(self.ui._use_draft_context(slot))
        p = self.ui._PrompterPanel(self.plugin, self.fragment)
        self.plugin.panel = p
        menu = self.ui._DraftMenu(p)
        with patch.object(self.ui, "_start_quick") as start, patch.object(self.ui, "_load_history") as load:
            menu.show()
            self.assertEqual([x.args[0] for x in self.sheet.row_action.call_args_list],
                             ["Переписать", "Дополнить", "Попросить Суфлёра"])
            self.assertFalse(self.sheet.switch.call_args.args[1])
            self.field.getText.return_value.__str__.return_value = "другой текст"
            menu.choose("extend")
            load.assert_not_called()
            start.assert_not_called()

    def test_draft_only_sends_no_history_and_question_is_explicit(self):
        for mode, name in (("rewrite", "previous_reply"), ("extend", "previous_reply"), ("ask", "question")):
            slot = self.quick_slot("составь короткий ответ")
            job = self.ui._DraftJob(slot, mode, False)
            slot.quick = job
            with patch.object(self.ui, "plan_generate", return_value="готово") as generate, \
                    patch.object(self.ui, "_load_history") as history, patch.object(self.ui, "_memory_read") as memory:
                job.generate(Mock(), Mock())
                wire, instructions, _ = generate.call_args.args
                data = json.loads(wire)
                self.assertEqual(data[name], job.initial)
                self.assertNotIn("previous_reply" if name == "question" else "question", data)
                self.assertNotIn("discussion_material", data)
                self.assertNotIn(job.initial, instructions)
                history.assert_not_called()
                memory.assert_not_called()

    def test_draft_extend_keeps_exact_prefix_joins_punctuation_and_can_undo(self):
        initial = "👌  давай"
        slot = self.quick_slot(initial)
        job = self.ui._DraftJob(slot, "extend", False)
        slot.quick = job
        field = self.field.getText.return_value
        field.length.return_value = len(initial) + 1
        self.assertEqual(job.compose_result(initial + " завтра"), initial + " завтра")
        self.assertEqual(job.compose_result(", как тебе удобнее"), initial + ", как тебе удобнее")
        with self.assertRaises(self.ui.PlanError):
            job.compose_result(initial)
        field.insert.side_effect = lambda pos, t: setattr(field.__str__, "return_value", initial + t)
        job.finish((job.compose_result("завтра"), 0, "separate"))
        field.insert.assert_called_once_with(len(initial) + 1, " завтра")
        field.replace.assert_not_called()
        self.assertEqual(self.ui._quick_bulletin.call_args.args[2], "Вернуть")
        self.ui._quick_bulletin.call_args.args[3]()
        field.replace.assert_called_once_with(0, len(initial) + 1, initial)
        self.composer.sendMessage.assert_not_called()

    def test_draft_ask_is_private_and_typing_never_overwritten(self):
        for mode in ("rewrite", "extend", "ask"):
            slot = self.quick_slot("скажи короче")
            slot.quick = job = self.ui._DraftJob(slot, mode, False)
            if mode != "ask":
                self.field.getText.return_value.__str__.return_value = "пишу другое"
            job.finish(("результат", 0, "separate"))
            if mode != "ask":
                self.plugin.open_panel.assert_not_called()
                self.assertEqual(self.ui._quick_bulletin.call_args.args[2], "Показать")
                self.ui._quick_bulletin.call_args.args[-1]()
            self.plugin.open_panel.assert_called_once_with({"fragment": self.fragment},
                                                          draft_result=(job, "результат"))
            self.field.getText.return_value.replace.assert_not_called()
            self.field.getText.return_value.insert.assert_not_called()
            self.composer.sendMessage.assert_not_called()

    def test_clipped_draft_restores_original_and_presents_result_for_copying(self):
        slot = self.quick_slot("нужен весь текст")
        slot.quick = job = self.ui._DraftJob(slot, "extend", False)
        field = self.field.getText.return_value
        field.length.return_value = len(job.initial)
        field.insert.side_effect = lambda pos, t: setattr(field.__str__, "return_value", job.initial + t[:2])
        response = job.initial + " без обрезки"
        job.finish((response, 0, "separate"))
        field.replace.assert_called_once_with(0, len(job.initial), job.initial)
        self.plugin.open_panel.assert_called_once_with({"fragment": self.fragment}, suggestion=response)
        self.assertIsNone(slot.last_inserted)

    def test_limits_and_extension_never_remove_a_word_prefix(self):
        slot = self.quick_slot("я")
        job = self.ui._DraftJob(slot, "extend", False)
        self.assertEqual(job.compose_result("явно опоздаю"), "я явно опоздаю")
        self.assertEqual(job.compose_result("Я явно опоздаю"), "я явно опоздаю")
        with self.assertRaises(self.ui.PlanError):
            job.compose_result("а" * self.ui.QUESTION_LIMIT)
        with self.assertRaises(ValueError):
            self.ui._DraftJob(self.quick_slot("т" * (self.ui.QUESTION_LIMIT + 1)), "rewrite", False)

    def test_private_question_can_be_closed_without_mutating_the_composer(self):
        slot = self.quick_slot("посчитай сумму")
        job = self.ui._DraftJob(slot, "ask", False)
        panel = self.ui._PrompterPanel(self.plugin, self.fragment)
        self.plugin.panel = panel
        self.ui._show_private_result(panel, job, "результат")
        self.assertEqual(self.sheet.action.call_args.args[0], "Вставить вместо просьбы")
        with patch.object(job, "apply") as apply:
            self.field.getText.return_value.__str__.return_value = "теперь другое"
            self.sheet.action.call_args.args[1]()
            apply.assert_not_called()
        panel.close()
        self.field.getText.return_value.replace.assert_not_called()
        self.composer.sendMessage.assert_not_called()

    def test_draft_job_cancel_and_change_before_request(self):
        slot = self.quick_slot("один текст")
        slot.quick = job = self.ui._DraftJob(slot, "rewrite", False)
        self.field.getText.return_value.__str__.return_value = "новый текст"
        with patch.object(self.ui, "plan_generate") as generate:
            with self.assertRaises(self.ui.PlanError):
                job.generate(Mock(), Mock())
            generate.assert_not_called()
        slot.open(False)
        job.finish(("результат", 0, "separate"))
        self.field.getText.return_value.replace.assert_not_called()

    def test_quick_cancel_and_account_change_discard_late_results(self):
        slot = self.quick_slot()
        field = self.field.getText.return_value
        slot.quick = job = self.ui._QuickJob(slot, self.ui._history_target(self.fragment))
        slot.open(False)
        self.assertTrue(job.cancelled.is_set())
        job.finish(("опоздавший", 1, "local"))
        slot.quick = job = self.ui._QuickJob(slot, self.ui._history_target(self.fragment))
        self.config.getClientUserId.return_value = 123
        job.finish(("для другого аккаунта", 1, "local"))
        field.replace.assert_not_called()
        self.plugin.open_panel.assert_not_called()

    def test_reply_target_changed_during_generation_cannot_receive_wrong_draft(self):
        slot = self.quick_slot()
        self.fragment.getReplyMessage.return_value = make_message(24, "первая тема")
        slot.quick = job = self.ui._QuickJob(slot, self.ui._history_target(self.fragment))
        self.assertEqual(job.selection.reply_mid, 24)
        self.assertTrue(job.current())
        self.fragment.getReplyMessage.return_value = make_message(25, "другая тема")
        self.assertFalse(job.current())
        job.finish(("не для этой темы", 1, "local"))
        self.field.getText.return_value.replace.assert_not_called()
        self.plugin.open_panel.assert_not_called()

    def test_incoming_during_generation_offers_refresh_but_keeps_explicit_reply(self):
        slot = self.quick_slot()
        target = self.ui._history_target(self.fragment)
        before, after = make_message(43, "предыдущая тема"), make_message(44, "новое сообщение")
        with patch.object(self.ui, "_visible_cells", side_effect=[[before], [before, after], [before]]):
            slot.quick = self.ui._QuickJob(slot, target)
            slot.quick.finish(("предыдущий ответ", 10, "connected"))
            self.field.getText.return_value.replace.assert_not_called()
            self.assertEqual(self.ui._quick_bulletin.call_args.args[2], "Обновить")
            self.fragment.getReplyMessage.return_value = before
            slot.quick = self.ui._QuickJob(slot, target)
            slot.quick.finish(("по первой теме", 10, "connected"))
            self.field.getText.return_value.replace.assert_called_once()
            self.assertEqual(self.field.getText.return_value.replace.call_args.args[2], "по первой теме")

    def test_progress_and_effort_only_count_actual_items(self):
        self.assertEqual(self.panel.prefs.effort, "low")
        self.plugin.get_setting = lambda key, default: 3 if key == "ui_v1_effort" else default
        self.assertEqual(self.ui._Preferences(self.plugin).effort, "xhigh")
        with patch.object(self.ui.time, "monotonic", return_value=100) as now:
            marker = self.ui._RunSignal("low", "Вход")
            marker.stage("История · 26 из 100", 35, 26, 100)
            self.assertEqual(marker.snapshot[2:], (26, 100))
            self.assertIn("Лёгкая", marker.details())
            now.return_value = 103.5
            marker.stage("Подключаюсь к GPT", 24)
            self.assertEqual(marker.snapshot[2:], (0, 0))
            self.assertEqual(marker.elapsed(), 3)
            self.assertFalse(marker.expired())
            now.return_value = 128
            self.assertTrue(marker.expired())

    def test_stalled_quick_connection_stops_without_inserting_a_late_answer(self):
        slot = self.quick_slot()
        slot.quick = job = self.ui._QuickJob(slot, self.ui._history_target(self.fragment))
        progress = job.progress = Mock()
        job.cancelled.stage("Подключаюсь к GPT", -1)
        job.tick()
        self.assertIsNone(slot.quick)
        self.assertTrue(job.cancelled.is_set())
        progress.close.assert_called_once()
        job.finish(("опоздавший", 1, "local"))
        self.field.getText.return_value.replace.assert_not_called()

    def test_panel_watchdog_detaches_a_stuck_worker_and_ignores_its_return(self):
        ticks = []
        worker = []
        success = Mock()
        self.enterContext(patch.object(self.ui, "_progress_tick", side_effect=ticks.append))
        self.enterContext(patch.object(self.ui.threading, "Thread", side_effect=lambda **kw:
                           SimpleNamespace(start=lambda: worker.append(kw["target"]))))
        self.panel.run("Тест", lambda _: "late", success, Mock())
        marker = self.panel.busy
        marker.stage("Подключаюсь к GPT", -1)
        ticks.pop()()
        self.assertIsNone(self.panel.busy)
        self.assertTrue(marker.is_set())
        self.assertEqual(self.sheet.begin.call_args.args[0], "Не удалось продолжить")
        worker[0]()
        success.assert_not_called()

    def test_composer_button_reserves_its_own_space_only_and_releases_it(self):
        slot = self.ui._ComposerSlot.__new__(self.ui._ComposerSlot)
        slot.plugin = self.plugin
        slot.parent = Mock()
        slot.parent.getWidth.return_value = 360
        slot.parent.getPaddingLeft.return_value = slot.parent.getPaddingRight.return_value = 0
        slot.field, slot.composer, slot.icon, slot.listener = self.field, self.composer, Mock(), Mock()
        slot.field.getParent.return_value = slot.icon.getParent.return_value = slot.parent
        slot.field.getVisibility.return_value = self.ui.View.VISIBLE
        lp = SimpleNamespace(leftMargin=50, rightMargin=94)
        ip = SimpleNamespace(rightMargin=0)
        slot.field.getLayoutParams.return_value = lp
        slot.icon.getLayoutParams.return_value = ip
        slot.density, slot.size, slot.base, slot.reserved, slot.removed = 1, 48, 94, None, False
        slot.attachment, slot.settle = None, Mock()
        slot.watched = (slot.field, slot.parent, slot.composer)
        slot.sync()
        self.assertEqual((lp.rightMargin, ip.rightMargin), (145, 94))
        slot.sync()
        self.assertEqual(lp.rightMargin, 145)
        lp.rightMargin = 48
        slot.sync()
        self.assertEqual((lp.rightMargin, ip.rightMargin), (99, 48))
        slot.composer.isRecordingAudioVideo.return_value = True
        slot.sync()
        self.assertEqual(lp.rightMargin, 48)
        slot.composer.isRecordingAudioVideo.return_value = False
        slot.sync()
        self.assertEqual(lp.rightMargin, 99)
        slot.remove()
        slot.remove()
        slot.parent.removeView.assert_called_once_with(slot.icon)
        self.assertEqual(lp.rightMargin, 48)

    def test_presets_are_account_scoped_and_transient_changes_are_never_saved(self):
        saved = {}
        self.plugin.get_setting = saved.get
        self.plugin.set_setting = saved.__setitem__
        book = self.panel.presets
        self.assertEqual(book.default, "base")
        book.save(book.items, "work")
        fresh = self.ui._ReplyStyles(self.panel)
        self.assertEqual(fresh.active["name"], "Работа")
        fresh.active["tone"] = 7
        fresh.active["name"] = "Разовый"
        self.assertEqual(self.ui._ReplyStyles(self.panel).active["tone"], 3)
        self.panel.user_id = 91
        self.assertEqual(self.ui._ReplyStyles(self.panel).default, "base")
        with self.assertRaises(ValueError):
            book.save(book.items, "friends")

    def test_one_off_style_restores_edited_answer_and_previews_just_the_target(self):
        self.panel.submit = Mock()
        self.panel.material = "Переписка не должна уйти в правку"
        self.panel.personal = "Частное пояснение"
        self.sheet.read.side_effect = lambda name, *args: "Текст после правки"
        self.panel.reply("Текст до правки")
        restyle = next(c.args[2] for c in self.sheet.button.call_args_list if c.args[1] == "Сменить стиль")
        restyle()
        work = next(c.args[1] for c in self.sheet.row_action.call_args_list if c.args[0] == "Работа")
        work()
        self.panel.submit.assert_not_called()
        self.assertEqual(self.sheet.action.call_args.args[0], "Переписать")
        self.sheet.action.call_args.args[1]()
        wire, rules, restore, receive = self.panel.submit.call_args.args
        self.assertIn("деловой", rules)
        self.assertIn("на вы", rules)
        self.assertEqual(json.loads(wire)["previous_reply"], "Текст после правки")
        self.assertNotIn("Переписка не должна", wire)
        self.assertNotIn("Частное", wire)
        restore()
        self.assertEqual(self.sheet.input.call_args.args[1], "Текст после правки")
        self.plugin.set_setting.assert_not_called()

    def test_style_prompt_goes_in_preview_and_payload_only(self):
        self.panel.presets.active = dict(self.panel.presets.items["friends"], note="без восклицаний")
        self.panel.material = "Успеем завтра?"
        self.panel.submit = Mock()
        self.panel.review(inline=True)
        self.panel.submit.assert_not_called()
        self.sheet.action.call_args.args[1]()
        wire, rules, _ = self.panel.submit.call_args.args
        self.assertNotIn("без восклицаний", rules)
        self.assertIn("на ты", rules)
        self.assertEqual(json.loads(wire)["preset_note"], "без восклицаний")
        self.assertIn(("Пожелания к реплике", "без восклицаний"), list(self.ui._request_sections(json.loads(wire))))

    def test_link_to_settings_stays_in_client_and_requires_confirmation_for_work_in_progress(self):
        panel = self.panel
        panel.material = "Набранный текст"
        panel.open_settings()
        self.assertEqual(self.sheet.action.call_args.args[0], "Открыть настройки")
        panel.activity.startActivity.assert_not_called()
        panel.back()
        self.assertEqual(panel.material, "Набранный текст")
        panel.open_settings()
        self.sheet.action.call_args.args[1]()
        self.ui.Intent.return_value.setPackage.assert_called_with(panel.activity.getPackageName())
        panel.activity.startActivity.assert_called_once()
        self.assertTrue(panel.closed)

    def test_account_never_claims_live_access_before_explicit_success(self):
        self.panel.personal = "Частное пояснение"
        self.panel.material = "Фрагмент чата"
        self.panel.draft = "Черновик"
        self.panel.profile = Mock(side_effect=AssertionError("Profile must not be sent"))
        def synchronous(message, work, show, back):
            show(work(None))
        self.panel.run = synchronous
        with patch.object(self.ui, "plan_status", return_value="connected"), \
                patch.object(self.ui, "plan_generate", return_value=("Test model", "43")) as generate, \
                patch.object(self.ui.secrets, "randbelow", side_effect=[10, 13]):
            self.panel.account(Mock())
            generate.assert_not_called()
            self.assertEqual(self.sheet.begin.call_args.args[0], "Вход сохранён")
            check = next(c.args[1] for c in self.sheet.row_action.call_args_list if c.args[0] == "Проверить ответ GPT")
            check()
            generate.assert_called_once()
            self.assertEqual(json.loads(generate.call_args.args[0]), {"question": "Сколько будет 20 + 23?"})
            self.assertTrue(generate.call_args.kwargs["include_model"])
            self.assertEqual(self.sheet.begin.call_args.args[0], "ChatGPT отвечает")
            self.assertIn("Test model", [c.args[1] for c in self.sheet.label.call_args_list])
            self.fragment.getChatListView.assert_not_called()
            self.panel.profile.assert_not_called()

    def test_unexpected_probe_output_is_shown_honestly(self):
        self.panel.run = lambda message, work, show, back: show(("Model", "Wrong answer"))
        self.panel.probe("Сколько будет 8 + 5?", 13, Mock())
        self.assertEqual(self.sheet.begin.call_args.args[0], "Ответ получен")
        words = [c.args[1] for c in self.sheet.label.call_args_list]
        self.assertIn("Wrong answer", words)
        self.assertIn("Ожидалось число 13. Проверьте ответ модели.", words)

    def test_rejected_grant_offers_reauthorization_without_replaying_request(self):
        class Immediate:
            def __init__(self, target, **kwargs):
                self.start = target
        self.enterContext(patch.object(self.ui.threading, "Thread", Immediate))
        self.panel.connect = Mock()
        job = Mock(side_effect=self.ui.PlanLoginRequired("expired"))
        success, back = Mock(), Mock()
        self.panel.run("Тест", job, success, back)
        self.panel.connect.assert_called_once_with("reauthorize", back, back)
        self.panel.connect.call_args.args[1]()
        back.assert_called_once()
        job.assert_called_once()
        success.assert_not_called()
        self.assertIsNone(self.panel.busy)

    def test_single_message_opens_compose_and_requires_a_tap_before_generation(self):
        self.plugin.panel = None
        self.plugin.open_panel({"message": make_message(9, "Текст")}, selected=True)
        panel = self.plugin.panel
        self.assertEqual(self.ui._quote_text(panel.source), "Собеседник: Текст")
        self.fragment.getChatListView.assert_not_called()
        self.assertEqual(self.sheet.action.call_args.args[0], "Предложить ответ")
        panel.submit = Mock()
        self.sheet.action.call_args.args[1]()
        wire = json.loads(panel.submit.call_args.args[0])
        self.assertEqual(wire["discussion_material"], "Собеседник: Текст")
        self.assertEqual(wire["style_examples"], [])

    def test_switching_modes_preserves_independent_questions_and_shared_material(self):
        self.panel.compose()
        self.sheet.read.side_effect = lambda name, default="": {"material": "Контекст", "question": "Коротко"}[name]
        self.sheet.tabs.call_args.args[2]("analysis")
        self.assertEqual(self.panel.mode, "analysis")
        self.assertEqual(self.panel.questions["reply"], "Коротко")
        self.assertEqual(self.panel.questions["analysis"], "")
        self.assertEqual(self.panel.material, "Контекст")

    def test_empty_form_enables_action_only_for_a_nonblank_value(self):
        self.panel.compose()
        button = self.sheet.action.return_value
        changed = self.sheet.watch.call_args.args[1]
        button.setEnabled.assert_called_with(False)
        changed("  ")
        button.setEnabled.assert_called_with(False)
        changed("Обсуждаем дату")
        button.setEnabled.assert_called_with(True)

    def test_visible_messages_only_deduplicated_in_order_with_anonymous_authors(self):
        first = make_message(1, "Привет")
        second = make_message(2, "Да", 7)
        third = make_message(3, "Ок", 92)
        hidden = make_message(4, "Не на экране")
        cells = self.cells(third, first, second, first, hidden)
        cells[-1].getTop = lambda: 160
        rows = self.ui._message_labels(self.ui._visible_messages(self.fragment))
        self.assertEqual(self.ui._quote_text(rows), "Собеседник 1: Привет\nЯ: Да\nСобеседник 2: Ок")

    def test_quick_selection_reads_only_on_tap_and_never_submits(self):
        messages = [make_message(i, str(i)) for i in range(1, 10)]
        messages[-1].messageOwner.noforwards = True
        self.cells(*reversed(messages))
        self.panel.submit = Mock()
        self.panel.compose()
        self.fragment.getChatListView.assert_not_called()
        quick = next(c.args[1] for c in self.sheet.row_action.call_args_list if c.args[0] == "Последние 5 сообщений")
        quick()
        self.assertEqual([text for _, _, text in self.panel.source], ["4", "5", "6", "7", "8"])
        self.assertEqual(self.sheet.action.call_args.args[0], "Проверить запрос")
        self.sheet.action.call_args.args[1]()
        self.panel.submit.assert_not_called()

    def test_quick_selection_preserves_a_typed_summary_and_keeps_complete_messages(self):
        self.cells(make_message(1, "а" * 3950), make_message(2, "б" * 4000), make_message(3, "в" * 200))
        self.panel.material = "Уже введённый пересказ"
        self.panel.pick_messages(recent=True)
        self.assertEqual(self.panel.material, "Уже введённый пересказ")
        self.assertEqual(self.panel.source, [])
        self.sheet.action.return_value.setText.assert_called_with("Заменить фрагмент · 3")
        self.panel.back()
        self.panel.material = ""
        self.panel.pick_messages(recent=True)
        self.assertEqual([len(text) for _, _, text in self.panel.source], [4000, 200])

    def test_protected_messages_and_unknown_flags_are_excluded(self):
        for name, value in (("ayuDeleted", True), ("noforwards", True), ("ayuNoforwards", True),
                            ("ttl", 5), ("ttl_period", 30), ("destroyTimeMillis", 1),
                            ("fwd_from", object()), ("action", object()), ("media", object())):
            with self.subTest(field=name):
                message = make_message(1, "Закрыто")
                setattr(message.messageOwner, name, value)
                self.assertEqual(self.ui._ordinary_text(self.fragment, message), "")
        message = make_message(1, "Закрыто")
        del message.messageOwner.ttl
        self.assertEqual(self.ui._ordinary_text(self.fragment, message), "")
        self.fragment.getCurrentEncryptedChat.return_value = object()
        self.assertEqual(self.ui._ordinary_text(self.fragment, make_message(1, "Секрет")), "")

    def test_recheck_selected_message_before_sending(self):
        message = make_message(2, "До правки")
        self.panel.source = [(message, "Я", "До правки")]
        self.panel.personal = "Только для меня"
        self.panel.run = Mock()
        self.panel.review()
        self.panel.run.assert_not_called()
        confirm = self.sheet.action.call_args.args[1]
        message.messageOwner.message = "После правки"
        confirm()
        self.panel.run.assert_not_called()
        self.assertEqual(self.panel.source, [])

    def test_context_and_style_require_review_and_do_not_leak_into_reply_instructions(self):
        self.panel.personal = "Врач в пятницу"
        self.panel.material = "Когда встретимся?"
        self.assertFalse(self.panel.can_submit_inline())
        self.panel.submit = Mock()
        self.panel.review()
        self.panel.submit.assert_not_called()
        self.sheet.action.call_args.args[1]()
        wire, rules, _ = self.panel.submit.call_args.args
        payload = json.loads(wire)
        self.assertEqual(payload["personal_context"], "Врач в пятницу")
        self.assertFalse(payload["allow_context_in_reply"])
        self.assertNotIn("Врач", rules)
        self.assertIn(("Личный контекст", "Врач в пятницу"), list(self.ui._request_sections(payload)))

    def test_style_profile_retained_and_bad_profile_can_be_bypassed(self):
        data = {"entries": [{"id": 2, "kind": "example", "preferred": "да", "draft": None}]}
        self.ui._new_style_entry(data, "ну давай", "Согласен")
        self.plugin.get_setting = lambda *_: json.dumps(data)
        self.assertFalse(self.panel.can_submit_inline())
        self.assertEqual(self.panel.profile(), data)
        self.assertEqual(data["entries"][-1]["id"], 3)
        self.plugin.get_setting = lambda *_: '{"entries":[{}]}'
        with self.assertRaises(ValueError):
            self.panel.profile()
        self.panel.use_style = False
        self.assertTrue(self.panel.can_submit_inline())

    def test_no_insertion_into_another_topic_or_account(self):
        self.fragment.getTopicId.return_value = 91
        self.panel.insert("Ответ", Mock())
        self.field.getText.return_value.insert.assert_not_called()
        self.assertIsNone(self.plugin.panel)

    def test_panel_rejects_changed_reply_target(self):
        self.fragment.getReplyMessage.return_value = make_message(24, "другая ветка")
        self.panel.insert("по старой теме", Mock())
        self.field.getText.return_value.insert.assert_not_called()

    def test_panel_cleared_draft_invalidates_old_confirmation(self):
        editable = self.field.getText.return_value
        editable.__str__.return_value = "начну сам"
        self.panel.insert("подсказка", Mock())
        editable.__str__.return_value = ""
        self.sheet.action.call_args.args[1]()
        editable.insert.assert_not_called()

    def test_panel_clipped_replace_restores_draft_and_selection(self):
        self.quick_slot("🙂 план")
        self.plugin.panel = self.panel
        self.panel.draft = "🙂 план"
        self.field.getSelectionStart.return_value = 2
        self.field.getSelectionEnd.return_value = 7
        editable = self.field.getText.return_value
        replace = editable.replace.side_effect
        editable.replace.side_effect = lambda a, b, text: replace(a, b, text[:7])
        self.panel.insert("длинная формулировка", Mock())
        next(c.args[2] for c in self.sheet.button.call_args_list
             if c.args[1] == "Заменить исходный текст")()
        self.assertEqual(str(editable), "🙂 план")
        self.field.setSelection.assert_called_with(2, 7)
        self.assertEqual(self.sheet.action.call_args.args[0], "Скопировать")

    def test_panel_clipped_insert_restores_both_sides_of_cursor(self):
        self.quick_slot("🙂 план")
        self.plugin.panel = self.panel
        self.field.getSelectionEnd.return_value = 2
        editable = self.field.getText.return_value
        def clip(pos, text):
            editable.__str__.return_value = "🙂" + text[:1] + " план"
            editable.length.return_value = 8
        editable.insert.side_effect = clip
        self.panel.insert(" новый", Mock())
        self.sheet.action.call_args.args[1]()
        self.assertEqual(str(editable), "🙂 план")
        self.assertEqual(self.sheet.action.call_args.args[0], "Скопировать")

    def test_panel_append_after_emoji_uses_utf16_units(self):
        editable = self.field.getText.return_value
        editable.__str__.return_value = "🙂 план"
        self.field.getSelectionEnd.return_value = 2
        def append(pos, text):
            editable.__str__.return_value = "🙂" + text + " план"
        editable.insert.side_effect = append
        self.panel.insert(" новый", Mock())
        self.sheet.action.call_args.args[1]()
        editable.insert.assert_called_once_with(2, " новый")
        editable.replace.assert_not_called()
        self.assertEqual(str(editable), "🙂 новый план")
        self.assertTrue(self.panel.closed)

    def test_contextual_redo_after_new_message_requires_review(self):
        slot = self.quick_slot("я уточню")
        with patch.object(self.ui, "_visible_head", return_value=42) as head, \
                patch.object(self.ui, "_show_notice", return_value=True) as notice:
            slot.quick = self.ui._DraftJob(slot, "rewrite", True)
            slot.quick.finish(("Уточню расписание", 2, "local"))
            notice.call_args.args[3]()
            head.return_value = 43
            notice.call_args.args[3]()
            self.assertEqual(str(self.field.getText.return_value), "я уточню")
            self.assertIn("draft_result", self.plugin.open_panel.call_args.kwargs)

    def test_model_errors_keep_draft_and_release_busy_state(self):
        slot = self.quick_slot("проверю")
        with patch.object(self.ui, "plan_status", return_value="connected"):
            for error in (self.ui.PlanError("сбой модели"), ValueError("внутренние данные")):
                slot.quick = job = self.ui._DraftJob(slot, "rewrite", False)
                with patch.object(job, "generate", side_effect=error):
                    job.run()
                self.assertIsNone(slot.quick)
                self.assertEqual(str(self.field.getText.return_value), "проверю")
                self.assertNotIn("внутренние данные", self.ui._quick_bulletin.call_args.args[1])
                self.field.getText.return_value.replace.assert_not_called()
                self.composer.sendMessage.assert_not_called()

    def test_existing_draft_requires_confirmation_and_rechecks_after_changes(self):
        editable = self.field.getText.return_value
        editable.__str__.return_value = "Начало"
        self.field.getSelectionEnd.return_value = 6
        self.panel.insert(" Ответ", Mock())
        editable.insert.assert_not_called()
        editable.__str__.return_value = "Другой"
        self.sheet.action.call_args.args[1]()
        editable.insert.assert_not_called()
        def append(pos, text):
            editable.__str__.return_value = str(editable) + text
        editable.insert.side_effect = append
        self.sheet.action.call_args.args[1]()
        editable.insert.assert_called_once_with(6, " Ответ")
        self.assertEqual(str(editable), "Другой Ответ")
        self.assertTrue(self.panel.closed)

    def test_preserve_original_on_unstructured_analysis_and_extract_separate_choices(self):
        split = self.ui._analysis_parts
        self.assertEqual(split("Суть\nИтог\nРеплика 1: да\nРеплика 2: позже"), ("Суть\nИтог", ["да", "позже"]))
        mixed = "Суть\nРеплика 1: текст\nДополнительное замечание"
        self.assertEqual(split(mixed), (mixed, []))

    def test_tone_uses_only_the_edited_reply_and_allows_undo(self):
        self.panel.personal = "Скрытое пояснение"
        self.panel.material = "Фрагмент из чата"
        self.panel.submit = Mock()
        self.sheet.read.side_effect = lambda name, *args: "Моя версия"
        self.panel.reply("Исходный ответ")
        tones = dict(self.sheet.actions.call_args.args[0])
        tones["Короче"]()
        wire, _, _, receive = self.panel.submit.call_args.args
        data = json.loads(wire)
        self.assertEqual(data["previous_reply"], "Моя версия")
        self.assertEqual(data["revision"], "Короче")
        self.assertFalse(data["discussion_material"])
        self.assertFalse(data.get("personal_context"))
        receive("Короче")
        undo = next(call.args[2] for call in self.sheet.button.call_args_list
                    if call.args[1] == "Вернуть предыдущий вариант")
        undo()
        self.assertEqual(self.sheet.input.call_args.args[1], "Моя версия")

    def test_return_to_edited_reply_without_another_request(self):
        self.panel.submit = Mock()
        self.panel.reply("Ответ", history=(("Первый", "Первый"),))
        self.sheet.read.side_effect = lambda name, default="": "Мой текст " if name == "answer" else default
        self.panel.back()
        resume = next(c.args[2] for c in self.sheet.button.call_args_list if c.args[1] == "Вернуться к ответу")
        resume()
        self.assertEqual(self.sheet.input.call_args.args[1], "Мой текст ")
        self.assertIn("Вернуть предыдущий вариант", [c.args[1] for c in self.sheet.button.call_args_list])
        self.panel.submit.assert_not_called()
        self.panel.close()
        self.assertFalse(self.panel.results)

    def test_comparing_analysis_replies_keeps_both_edits_and_isolates_the_question(self):
        self.panel.mode = "analysis"
        self.panel.result("Суть\nИтог\nРеплика 1: Уточню\nРеплика 2: Согласен")
        def choices():
            return {c.args[0]: c.args[1] for c in self.sheet.row_action.call_args_list[-2:]}
        for original, edited in (("Уточню", "Сейчас узнаю"), ("Согласен", "Ок")):
            choices()[original]()
            self.sheet.read.side_effect = lambda name, default="": edited if name == "answer" else default
            self.panel.back()
        self.assertEqual(list(choices()), ["Сейчас узнаю", "Ок"])
        self.panel.back()
        self.sheet.tabs.call_args.args[2]("question")
        self.panel.result("Ответ на вопрос")
        self.panel.back()
        self.sheet.tabs.call_args.args[2]("analysis")
        resume = next(c.args[2] for c in self.sheet.button.call_args_list if c.args[1] == "Вернуться к разбору")
        resume()
        choices()["Сейчас узнаю"]()
        self.assertEqual(self.sheet.input.call_args.args[1], "Сейчас узнаю")
        self.assertEqual(self.panel.results["question"]["text"], "Ответ на вопрос")
        self.plugin.set_setting.assert_not_called()

    def test_only_unchanged_imported_draft_can_be_replaced(self):
        self.quick_slot("Было")
        self.plugin.panel = self.panel
        editable = self.field.getText.return_value
        editable.__str__.return_value = "Было"
        editable.length.return_value = 4
        self.panel.draft = "Было"
        self.panel.insert("Стало", Mock())
        replace = next(call.args[2] for call in self.sheet.button.call_args_list
                       if call.args[1] == "Заменить исходный текст")
        editable.replace.assert_not_called()
        replace()
        editable.replace.assert_called_once_with(0, 4, "Стало")
        self.assertEqual(str(editable), "Стало")
        self.assertTrue(self.panel.closed)
        editable.insert.assert_not_called()

    def test_delayed_result_is_ignored_when_cancelled_or_chat_changes(self):
        pending = []
        self.enterContext(patch.object(self.ui, "run_on_ui_thread", side_effect=pending.append))
        class Immediate:
            def __init__(self, target, **kwargs):
                self.start = target
        self.enterContext(patch.object(self.ui.threading, "Thread", Immediate))
        success, back = Mock(), Mock()
        self.panel.run("Тест", lambda _: "Ответ", success, back)
        self.panel.run("Дубль", lambda _: "Дубль", success, back)
        self.assertEqual(len(pending), 1)
        self.panel.back()
        pending.pop()()
        back.assert_called_once()
        success.assert_not_called()
        self.panel.run("Тест", lambda _: "Ответ", success, back)
        self.config.getClientUserId.return_value = 900
        pending.pop()()
        success.assert_not_called()
        self.assertTrue(self.panel.closed)

    def test_hint_is_opt_in_scoped_throttled_and_never_generates_by_itself(self):
        self.plugin.panel = None
        notice = self.enterContext(patch.object(self.ui.BulletinHelper, "show_with_button"))
        self.plugin.open_panel = Mock()
        msg = make_message(19, "Текст")
        self.cells(msg)
        update = SimpleNamespace(id=19, user_id=52, date=int(time.time()), out=False, ttl_period=0, fwd_from=None)
        self.plugin.on_updates_hook("TL_updateShortMessage", 1, update)
        notice.assert_not_called()
        self.plugin.hint_chats.add(self.ui._hint_key(self.fragment))
        self.plugin.on_updates_hook("TL_updateShortMessage", 2, update)
        notice.assert_not_called()
        self.plugin.on_updates_hook("TL_updateShortMessage", 1, update)
        self.plugin.on_updates_hook("TL_updateShortMessage", 1, update)
        notice.assert_called_once()
        self.plugin.open_panel.assert_not_called()
        notice.call_args.args[3]()
        self.plugin.open_panel.assert_called_once_with({"fragment": self.fragment, "message": msg}, selected=True)

    def test_disabled_or_expired_hint_does_not_read_text_or_change_the_update(self):
        self.plugin.panel = None
        self.plugin.hint_chats.add(self.ui._hint_key(self.fragment))
        update = SimpleNamespace(id=4, user_id=52, date=int(time.time()) - 90, out=False,
                                 ttl_period=0, fwd_from=None)
        with patch.object(self.plugin, "offer_hint") as offer:
            self.plugin.on_updates_hook("TL_updateShortMessage", 1, update)
            offer.assert_not_called()
            update.date = int(time.time())
            update.out = True
            self.plugin.on_updates_hook("TL_updateShortMessage", 1, update)
            offer.assert_not_called()
