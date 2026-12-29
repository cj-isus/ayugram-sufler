__id__ = "sufler"
__name__ = "Суфлёр"
__description__ = "Ответы в вашем стиле, вопросы и разбор переписки."
__author__ = "Суфлёр"
__version__ = "0.9.1"
__icon__ = "exteraPlugins/1"
__app_version__ = ">=12.5.1"
__sdk_version__ = ">=1.4.4.3"
__category__ = ["chats", "integrations"]

import json
import threading

from android.content import Intent
from android.net import Uri
from android_utils import copy_to_clipboard, run_on_ui_thread
from base_plugin import BasePlugin, HookResult, MenuItemData, MenuItemType
from client_utils import get_last_fragment
from org.telegram.messenger import UserConfig
from ui.bulletin import BulletinHelper


_TABS = {"reply": "Ответ", "analysis": "Разбор", "question": "Вопрос"}
_INLINE_LIMIT = 220
_SUBMIT = {"reply": "Предложить ответ", "analysis": "Разобрать переписку", "question": "Спросить"}
_RESUME = {"reply": "Вернуться к ответу", "analysis": "Вернуться к разбору", "question": "Вернуться к ответу на вопрос"}
_HINTS = {
    "reply": "Как ответить? Например, мягко отказать",
    "analysis": "Что важно разобрать?",
    "question": "Задайте вопрос о переписке",
}


def _chat_key(fragment):
    topic = fragment.getTopicId()
    if not topic and getattr(fragment, "isThreadChat", lambda: False)() is True:
        topic = fragment.getThreadId()
    return fragment.getCurrentAccount(), fragment.getDialogId(), topic


class AyuPrompterPlugin(BasePlugin):
    def on_plugin_load(self):
        self.panel = None
        self.loaded = True
        self.pending_feedback = {}
        self.last_hint = None
        self.hint_chats = set()
        try:
            saved = json.loads(str(self.get_setting("hint_chats", "[]")))
            if isinstance(saved, list):
                self.hint_chats = {key for key in saved if isinstance(key, str)}
        except ValueError:
            pass
        plan_start()
        self.add_menu_item(MenuItemData(
            menu_type=MenuItemType.CHAT_ACTION_MENU, text="Суфлёр",
            icon="msg_edit", on_click=lambda ctx: self.open_panel(ctx),
        ))
        self.add_menu_item(MenuItemData(
            menu_type=MenuItemType.MESSAGE_CONTEXT_MENU, text="Суфлёр",
            icon="msg_edit", on_click=lambda ctx: self.open_panel(ctx, selected=True),
        ))
        for name in ("TL_updateNewMessage", "TL_updateNewChannelMessage",
                     "TL_updateShortMessage", "TL_updateShortChatMessage"):
            self.add_hook(name)
        _bind_composer(self)

    def on_update_hook(self, update_name, account, update):
        if self.loaded and self.hint_chats and not self.panel:
            try:
                target = _hint_target(update_name, update)
                if target:
                    run_on_ui_thread(lambda: self.offer_hint(account, *target), 600)
            except Exception:
                # Unsupported update types must never interrupt Telegram processing.
                pass
        return HookResult()

    def on_updates_hook(self, container_name, account, updates):
        if container_name in ("TL_updateShortMessage", "TL_updateShortChatMessage"):
            return self.on_update_hook(container_name, account, updates)
        return HookResult()

    def offer_hint(self, account, dialog_id, message_id):
        if not self.loaded or self.panel or not self.hint_chats:
            return
        slot = getattr(self, "composer_slot", None)
        if getattr(slot, "quick", None) or getattr(slot, "notice", None):
            return
        try:
            if _setting_enabled(self, "pause"):
                return
            fragment = get_last_fragment()
            if (fragment is None or fragment.getCurrentAccount() != account or
                    fragment.getDialogId() != dialog_id or _hint_key(fragment) not in self.hint_chats or
                    fragment.getCurrentEncryptedChat() is not None or fragment.isPeerNoForwards()):
                return
            activity = fragment.getParentActivity()
            if activity is None or not activity.hasWindowFocus():
                return
            composer = fragment.getChatActivityEnterView()
            if (composer is None or composer.isEditingMessage() or composer.isRecordingAudioVideo()
                    or composer.getEditField().getText().length() > 0):
                return
            now = time.monotonic()
            key = _hint_key(fragment)
            if self.last_hint and self.last_hint[0] == key and now - self.last_hint[1] < 35:
                return
            def find_message():
                return next((m for m in _visible_cells(fragment)
                             if m.messageOwner.id == message_id and not m.isOutOwner()), None)
            if find_message() is None:
                return
            def suggest():
                if (self.loaded and not self.panel and get_last_fragment() == fragment
                        and key in self.hint_chats and _hint_key(fragment) == key and not _setting_enabled(self, "pause")):
                    message = find_message()
                    if message is not None:
                        self.open_panel({"fragment": fragment, "message": message}, selected=True)
            icon = activity.getResources().getIdentifier("info", "raw", activity.getPackageName())
            if icon:
                BulletinHelper.show_with_button("Суфлёр", icon, "Подсказать", suggest, fragment)
                self.last_hint = (key, now)
        except Exception:
            # A closing chat or a client without a visible message list needs no hint.
            return

    def on_plugin_unload(self):
        self.loaded = False
        self.pending_feedback = {}
        _unbind_composer(self)
        old_panel, self.panel = self.panel, None
        if old_panel:
            run_on_ui_thread(old_panel.close)
        plan_stop()
        _drop_channel()

    def create_settings(self):
        return _settings_page(self)

    def open_panel(self, context, selected=False, account_only=False, style_only=False, presets_only=False,
                   shortcut=None, clear_only=False, suggestion=None, draft_result=None):
        def open_here():
            if not self.loaded:
                return
            fragment = context.get("fragment") or get_last_fragment()
            if fragment is None or fragment != get_last_fragment():
                return
            slot = getattr(self, "composer_slot", None)
            _dismiss_notice(slot)
            _cancel_quick(slot)
            if self.panel:
                self.panel.close()
            try:
                panel = _PrompterPanel(self, fragment, settings=account_only or style_only or presets_only or clear_only)
                self.panel = panel
                if account_only:
                    panel.account(panel.close)
                elif style_only:
                    panel.styles(panel.close)
                elif presets_only:
                    panel.presets.choose(panel.close)
                elif clear_only:
                    _forget_dialog(panel, None, panel.close)
                elif draft_result:
                    _show_private_result(panel, *draft_result)
                elif suggestion:
                    panel.reply(suggestion)
                elif shortcut:
                    panel.from_composer(shortcut)
                else:
                    if selected:
                        message = context.get("message")
                        text = _ordinary_text(fragment, message, panel.prefs.voice)
                        if text:
                            panel.source = _message_labels([(message, text)])
                        elif (_chat_allowed(fragment) and
                              _message_part(message, fragment.getDialogId(), True)[1] in ("voice", "missing")):
                            panel.feedback = ("Сначала расшифруйте голосовое в AyuGram, затем откройте его снова."
                                              if panel.prefs.voice else "Расшифровки выключены в настройках Суфлёра.")
                        else:
                            panel.feedback = "Эту реплику нельзя добавить. Опишите ситуацию своими словами."
                    panel.compose()
                panel.sheet.present()
            except Exception:
                if self.panel:
                    self.panel.close()
                BulletinHelper.show_error("Не удалось открыть Суфлёр. Попробуйте снова в открытом чате.")
        run_on_ui_thread(open_here)


class _PrompterPanel:
    def __init__(self, plugin, fragment, settings=False):
        self.plugin = plugin
        self.fragment = fragment
        self.key = None if settings else _chat_key(fragment)
        self.reply_mid = -1
        if not settings:
            try:
                self.reply_mid = _quick_target_id(fragment, self.key[1])
            except Exception:
                # The panel can still offer copying when the reply target is unreadable.
                pass
        self.activity = fragment.getParentActivity()
        if self.activity is None:
            raise ValueError("Окно закрыто.")
        self.account_id = fragment.getCurrentAccount()
        self.user_id = int(UserConfig.getInstance(self.account_id).getClientUserId())
        if not self.user_id:
            raise ValueError("Аккаунт закрыт.")
        self.profile_key = "style_v1_" + str(self.user_id)
        self.prefs = _Preferences(plugin)
        self.presets = _ReplyStyles(self)
        self.mode = self.prefs.start
        self.questions = {mode: "" for mode in _TABS}
        self.results = {}
        self.source = []
        self.batch = None
        self.default_history = False
        self.material = ""
        self.draft = ""
        self.personal = ""
        self.allow_personal = False
        self.use_style = self.prefs.style
        self.feedback = ""
        self.busy = None
        self.closed = False
        self.back = self.close
        self.sheet = _Sheet(self.activity, self.close, lambda: self.back())

    def current(self):
        try:
            return (not self.closed and self.plugin.loaded and self.plugin.panel is self and
                    self.fragment == get_last_fragment() and not self.activity.isFinishing() and
                    not self.activity.isDestroyed() and self.fragment.getCurrentAccount() == self.account_id and
                    int(UserConfig.getInstance(self.account_id).getClientUserId()) == self.user_id and
                    (self.key is None or _chat_key(self.fragment) == self.key))
        except Exception:
            return False

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.busy is not None:
            self.busy.set()
            self.busy = None
        if self.plugin.panel is self:
            self.plugin.panel = None
        self.source.clear()
        self.batch = None
        self.questions.clear()
        self.results.clear()
        self.material = self.personal = self.draft = ""
        self.back = self.close
        self.sheet.dismiss()

    def page(self, title, back=None, settings=None, copy=None):
        self.back = back or self.close
        self.sheet.begin(title, back=back, settings=settings, copy=copy)
        return self.sheet

    def error(self, message):
        ui = self.sheet
        if hasattr(self, "warning") and self.warning.getParent() == ui.body:
            self.warning.setText(str(message))
        else:
            self.warning = ui.label(ui.body, message, size=14, color=ui.danger, top=8)
            self.warning.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE)
        ui.scroll.post(_Runnable(lambda: ui.scroll.fullScroll(View.FOCUS_DOWN)))

    def profile(self):
        return _read_style(self.plugin.get_setting(self.profile_key, '{"entries":[]}'))

    def save_profile(self, data):
        self.plugin.set_setting(self.profile_key, json.dumps(data, ensure_ascii=False))

    def capture(self):
        self.questions[self.mode] = self.sheet.read("question", self.questions[self.mode])
        self.material = self.sheet.read("material", self.material)

    def has_draft(self):
        try:
            field = self.composer()
            return field is not None and field.getText().length() > 0
        except Exception:
            return False

    def from_composer(self, action):
        if action == "draft":
            _DraftMenu(self).show()
            return
        if action == "review":
            self.mode = "reply"
            _HistoryBrowser(self).load(review=True)
            return
        if action == "history":
            _HistoryBrowser(self).start()
            return
        if action == "recent":
            self.pick_messages(recent=True)
            return
        if action == "question":
            self.mode = "question"
        elif action in ("smart", "detail"):
            try:
                replied = self.fragment.getReplyMessage()
                if replied is not None:
                    text = _ordinary_text(self.fragment, replied, self.prefs.voice)
                    if text:
                        self.source = _message_labels([(replied, text)])
                if self.has_draft():
                    draft = str(self.composer().getText())
                    if draft.strip() and len(draft) <= QUESTION_LIMIT:
                        self.mode = "reply"
                        self.draft = draft
            except Exception:
                self.feedback = "Выберите сообщения для ответа."
            if action == "detail" and not self.source:
                self.default_history = _chat_allowed(self.fragment)
        self.compose()

    def import_draft(self):
        if not self.current():
            self.close()
            return
        try:
            field = self.composer()
            text = str(field.getText()) if field is not None else ""
        except Exception:
            text = ""
        if not text.strip():
            self.error("Черновик уже пуст.")
            return
        if len(text) > QUESTION_LIMIT:
            self.error("Черновик слишком длинный. Вставьте нужную часть вручную.")
            return
        self.draft = text
        self.compose()

    def using_examples(self):
        return self.use_style and self.mode != "question"

    def can_submit_inline(self):
        if (self.prefs.review or self.batch or self.personal
                or (self.mode != "question" and self.presets.active.get("note"))):
            return False
        if self.mode == "reply" and self.draft and (
                self.source or self.material or len(self.draft) > _INLINE_LIMIT or self.draft.count("\n") > 4):
            return False
        if len(self.material) > _INLINE_LIMIT or len(self.source) > 1:
            return False
        if self.source and len(self.source[0][2]) > _INLINE_LIMIT:
            return False
        try:
            if not self.using_examples():
                return True
            profile = self.profile()
            return not profile["entries"] and not profile.get("note")
        except ValueError:
            return False

    def compose(self):
        def navigate(next_page):
            self.capture()
            next_page()

        def switch(mode):
            if self.mode != mode:
                self.capture()
                self.mode = mode
                self.compose()

        ui = self.page("Суфлёр", settings=lambda: navigate(self.chat_options))
        ui.tabs(_TABS, self.mode, switch)

        has_fragment = bool(self.source or self.material or self.batch)
        editing_draft = self.mode == "reply" and bool(self.draft)
        automatic = self.default_history and not has_fragment and not editing_draft
        inline = not automatic and self.can_submit_inline()
        def pick():
            if self.batch:
                _HistoryBrowser(self).browse(self.batch, self.compose)
            else:
                self.pick_messages()
        def history():
            _HistoryBrowser(self).start()
        def set_style(item):
            self.presets.active = item
            self.compose()
        if automatic:
            # A long press shows the actual preset immediately. No history is read
            # while the user is still choosing the task, style or custom context.
            def detach_history():
                self.default_history = False
                self.compose()
            details = f"{self.prefs.history_limit} сообщений"
            if self.prefs.voice:
                details += " · С расшифровками"
            quote = ui.quote("История чата", details, full=True)
            ui.icon(quote, "close", "Убрать историю из запроса", lambda: navigate(detach_history))
            ui.bind(quote, lambda: navigate(history), ui.tint)
        elif has_fragment:
            count = len(self.source)
            title = "Фрагмент чата"
            text = self.material
            if self.batch:
                title = "История · " + str(len(self.batch.chosen))
                if self.batch.voices:
                    title += f" · Голосовых {self.batch.voices}"
                text = _quote_text(self.batch.selected[-2:])
                if len(text) > 230:
                    text = "…" + text[-230:]
            elif count == 1:
                _, title, text = self.source[0]
            elif count:
                title, text = f"Из чата · {count}", _quote_text(self.source)
            quote = ui.quote(title, text, full=inline)
            if self.source or self.batch:
                def detach():
                    self.source = []
                    self.batch = None
                    self.default_history = False
                    self.compose()
                ui.icon(quote, "close", "Убрать цитату", lambda: navigate(detach))
            else:
                ui.icon(quote, "edit", "Изменить фрагмент", lambda: navigate(self.edit_material), accent=True)
            ui.bind(quote, lambda: navigate(pick if self.batch else self.edit_material), ui.tint)
        elif self.mode != "question" and not editing_draft:
            ui.row_action(self.prefs.recent_title, lambda: navigate(lambda: self.pick_messages(recent=True)),
                          "С экрана чата" if self.prefs.limit else "", icon="recent", filled=True)
            ui.row_action("Выбрать вручную", lambda: navigate(self.pick_messages), icon="select")
            ui.row_action("История чата", lambda: navigate(history), "От 1 до 1000 сообщений", icon="discussion")
            if self.mode == "reply" and self.has_draft():
                ui.row_action("Улучшить черновик", lambda: navigate(self.import_draft), icon="edit")
            ui.input("material", "", "Или опишите ситуацию", top=8)

        if editing_draft:
            def remove_draft():
                self.draft = ""
                self.compose()
            draft_row = ui.quote("Ваш черновик", self.draft, full=inline)
            ui.icon(draft_row, "close", "Убрать черновик из запроса", lambda: navigate(remove_draft))

        if self.mode == "question":
            ui.input("question", self.questions[self.mode],
                     "Что здесь происходит?" if has_fragment or automatic else _HINTS[self.mode], top=14)
        elif self.questions[self.mode] or has_fragment or editing_draft or automatic:
            hint = "Что изменить? Например, смягчить тон" if editing_draft else _HINTS[self.mode]
            ui.input("question", self.questions[self.mode], hint, minimum=1, top=12)

        tools = []
        if automatic:
            tools.append(("Вручную", lambda: navigate(pick)))
        elif has_fragment or self.mode == "question" or editing_draft:
            label = "Изменить выбор" if self.batch else "Выбрать ещё" if self.source else "Из чата"
            tools.append((label, lambda: navigate(pick)))
        tools.append(("Контекст ✓" if self.personal else "Контекст", lambda: navigate(self.context)))
        if self.mode != "question":
            name = self.presets.active["name"]
            if len(name) > 15:
                name = name[:14] + "…"
            tools.append(("Стиль · " + name, lambda: navigate(lambda: self.presets.choose(self.compose, set_style))))
        if self.mode == "question" and not automatic and not has_fragment:
            tools.append(("Вставить текст", lambda: navigate(self.edit_material)))
        elif has_fragment and self.mode == "reply" and not self.draft and self.has_draft():
            tools.append(("Черновик", lambda: navigate(self.import_draft)))
        ui.actions(tools, subtle=True)
        if self.mode in self.results:
            def resume():
                state = self.results[self.mode]
                if self.mode == "reply":
                    self.reply(**state)
                else:
                    self.result(**state)
            ui.button(ui.body, _RESUME[self.mode], lambda: navigate(resume), subtle=True, top=2)
        if self.feedback:
            ui.label(ui.body, self.feedback, size=14, color=ui.muted, top=6)
            self.feedback = ""
        if inline:
            note = ui.label(ui.footer, "Текст получит OpenAI", size=13, color=ui.muted)
            note.setGravity(Gravity.CENTER)
            ui.pad(note, 0, 0, 0, 8)
        action = "Улучшить черновик" if editing_draft else _SUBMIT[self.mode]
        title = action if inline else "Проверить запрос"
        def proceed():
            self.capture()
            if automatic:
                _HistoryBrowser(self).load(review=True)
                return
            self.review(inline=inline and max(len(self.questions[self.mode]), len(self.material)) <= _INLINE_LIMIT)
        send = ui.action(title, proceed)
        requires_text = not has_fragment and not editing_draft and not automatic
        if requires_text or inline:
            name = "question" if self.mode == "question" else "material"
            if not requires_text:
                name = "question"
            def validate(value):
                has_text = bool(value.strip()) or not requires_text
                send.setEnabled(has_text)
                ui.footer.setVisibility(View.VISIBLE if has_text else View.GONE)
                if inline:
                    long_input = len(value) > _INLINE_LIMIT
                    send.setText("Проверить запрос" if long_input else title)
                    note.setVisibility(View.GONE if long_input else View.VISIBLE)
            ui.watch(ui.fields[name], validate)
            validate(ui.read(name))

    def edit_material(self):
        ui = self.page("Фрагмент чата", self.compose)
        old = self.material or _quote_text(self.source)
        ui.input("edit_material", old, "Текст переписки или ваш пересказ", minimum=4, maximum=12)
        def save(value):
            if len(value) > QUESTION_LIMIT:
                self.error(f"Оставьте до {QUESTION_LIMIT} символов.")
                return
            if value != old:
                self.source = []
                self.material = value
            self.compose()
        if old:
            ui.button(ui.body, "Убрать фрагмент", lambda: save(""), color=ui.danger, subtle=True, top=4)
        ui.action("Готово", lambda: save(ui.read("edit_material").strip()))

    def pick_messages(self, recent=False):
        if not self.current():
            self.close()
            return
        visible = _visible_messages(self.fragment, self.prefs.voice)
        limit = self.prefs.limit
        if recent and visible and not self.material:
            window = visible[-limit:] if limit else visible
            while window:
                latest = _message_labels(window)
                if len(_quote_text(latest)) <= QUESTION_LIMIT:
                    self.source = latest
                    self.batch = None
                    self.compose()
                    return
                window = window[1:]
        rows = _message_labels(visible)
        ui = self.page("Из чата", self.compose)
        ui.row_action("История чата", lambda: _HistoryBrowser(self).start(),
                      "До 1000 сообщений", icon="discussion")
        if not rows:
            ui.label(ui.body, "На экране нет доступного текста. Можно загрузить более ранние сообщения "
                     "или добавить свой пересказ.",
                     color=ui.muted, top=12)
            ui.action("Добавить текст", self.edit_material)
            return
        chosen = {int(m.messageOwner.id) for m, _, _ in self.source}
        available = {int(m.messageOwner.id) for m, _, _ in rows}
        chosen.intersection_update(available)
        if recent:
            # A typed summary survives until the user explicitly confirms replacement.
            chosen = {int(m.messageOwner.id) for m, _, _ in (rows[-limit:] if limit else rows)}
        ui.label(ui.body, "Отметьте нужные сообщения с экрана чата.", size=14, color=ui.muted, top=6)
        paints = []
        def all_or_none():
            if chosen == available:
                chosen.clear()
            else:
                chosen.update(available)
            for paint in paints:
                paint()
            update()
        if len(rows) > 1:
            select = ui.button(ui.body, "Выбрать все", all_or_none, subtle=True)
        def commit():
            if not chosen:
                self.error("Выберите хотя бы одну реплику.")
                return
            selected = [row for row in rows if int(row[0].messageOwner.id) in chosen]
            if len(_quote_text(selected)) > QUESTION_LIMIT:
                self.error("Слишком длинный фрагмент. Снимите часть отметок.")
                return
            self.source = selected
            self.batch = None
            self.material = ""
            self.compose()
        done = ui.action("Готово", commit)
        def update():
            action = "Заменить фрагмент" if self.material else "Добавить"
            done.setText(f"{action} · {len(chosen)}")
            done.setEnabled(bool(chosen))
            done.setAlpha(1.0 if chosen else .5)
            if len(rows) > 1:
                select.setText("Снять выбор" if chosen == available else "Выбрать все")
        for message, author, text in rows:
            row = ui.row(ui.body, top=8)
            ui.pad(row, 12, 12, 12, 12)
            block = ui.add(row, ui.column(), width=0, weight=1)
            ui.label(block, author, color=ui.link, size=13, bold=True)
            ui.label(block, text, size=15, top=4)
            paints.append(ui.selection(row, int(message.messageOwner.id), chosen, update))
        update()

    def context(self):
        ui = self.page("Личный контекст", self.compose)
        ui.input("personal", self.personal, "Что ещё важно знать? Например, до пятницы я в отъезде.",
                 minimum=3, maximum=9)
        allow = self.allow_personal
        ui.label(ui.body, "Уйдёт в OpenAI с этим запросом. По умолчанию Суфлёр не упоминает эти детали в реплике.",
                 size=14, color=ui.muted, top=10)
        def toggle(enabled):
            nonlocal allow
            allow = enabled
        ui.switch("Можно упомянуть в ответе", allow, toggle)
        def save():
            value = ui.read("personal").strip()
            if len(value) > MAX_CONTEXT:
                self.error(f"Оставьте до {MAX_CONTEXT} символов.")
                return
            self.personal = value
            self.allow_personal = bool(value and allow)
            self.compose()
        ui.action("Готово", save)

    def source_valid(self):
        if not self.current():
            self.close()
            return False
        if self.batch:
            try:
                if _history_target(self.fragment) == self.batch.target:
                    return True
            except ValueError:
                pass
            self.batch = None
            self.feedback = "История этого чата больше недоступна."
            self.compose()
            return False
        if any(_ordinary_text(self.fragment, m, self.prefs.voice) != text for m, _, text in self.source):
            self.source = []
            self.feedback = "Сообщение изменилось или стало недоступно. Выберите фрагмент заново."
            self.compose()
            return False
        return True

    def review(self, revision=None, back=None, inline=False):
        if not self.source_valid():
            return
        back = back or self.compose
        # A standalone, completely visible short draft can be improved directly.
        # Never skip review for a caller-supplied rewrite or unseen attachments.
        inline = (inline and revision is None and self.can_submit_inline()
                  and len(self.questions[self.mode]) <= _INLINE_LIMIT)
        try:
            profile = self.profile() if self.using_examples() else {"entries": []}
            if self.mode == "reply" and self.draft and not revision:
                revision = (self.draft, self.questions["reply"] or "Улучши мой черновик, сохрани смысл и мой тон.")
            material = self.batch.text if self.batch else self.material or _quote_text(self.source)
            instructions, payload = _android_request(self.mode, self.questions[self.mode], material,
                self.personal, profile, self.allow_personal, revision, history=bool(self.batch))
        except ValueError as exc:
            self.error(str(exc))
            return
        writing = _style_descriptions(self.presets.active) if self.mode != "question" else []
        instructions = self.prefs.instructions(self.mode, instructions, writing)
        if self.mode != "question" and self.prefs.adaptive and payload.get("discussion_material"):
            instructions += (" В готовых репликах подстраивайся под язык, длину и манеру сообщений автора Я. "
                             "Реплики собеседника не используй как образцы. Конкретные пожелания к стилю важнее.")
        if self.mode != "question" and self.presets.active.get("note"):
            payload["preset_note"] = self.presets.active["note"]
            instructions += (" В поле preset_note — пожелания к стилю этой реплики. Они важнее общих примеров. "
                             "Не используй это поле для других задач.")
        wire = json.dumps(payload, ensure_ascii=False)
        if inline and not (profile["entries"] or profile.get("note") or payload.get("preset_note")):
            self.submit(wire, instructions, self.compose)
            return
        ui = self.page("Запрос в OpenAI", back)
        if writing:
            ui.label(ui.body, " · ".join(writing), size=14, color=ui.muted, top=8)
        if self.batch:
            def inspect():
                _HistoryBrowser(self).browse(self.batch, lambda: self.review(revision, back), readonly=True)
            ui.row_action("Показать переписку", inspect, self.batch.summary(), filled=True)
            if self.batch.calls > 1:
                ui.label(ui.body, f"Запросов к GPT · {self.batch.calls}. Сначала Суфлёр составит сводки частей, "
                         "затем ответит по ним. Это расходует лимит плана.",
                         size=14, color=ui.link, top=10)
        for title, value in _request_sections(payload):
            if self.batch and title == "Переписка":
                continue
            ui.label(ui.body, title, size=13, color=ui.link, bold=True, top=14)
            ui.label(ui.body, value, size=16, top=4)
        if self.source or payload.get("discussion_material"):
            ui.label(ui.body, "Отправляйте чужие сообщения только с согласия участников.",
                     size=13, color=ui.muted, top=14)
        action = _SUBMIT[self.mode] if not revision else "Переписать"
        if self.batch and self.batch.calls > 1:
            action += f" · {self.batch.calls}"
        ui.action(action, lambda: self.submit(wire, instructions, lambda: self.review(revision, back)))

    def submit(self, wire, instructions, review, on_answer=None):
        if not self.source_valid():
            return
        batch = self.batch if not on_answer else None
        def generate(cancelled):
            status = plan_status()
            if status != "connected":
                return status, None
            if batch:
                batch.verify(cancelled, lambda n, total: self.status(cancelled, f"Проверяю историю · {n} из {total}"))
                _ap_check_cancelled(cancelled)
                self.status(cancelled, "Готовлю ответ…")
                return status, _history_generate(batch, wire, instructions, cancelled,
                    lambda n, total: self.status(cancelled, f"Запрос к GPT · {n} из {total}"))
            return status, plan_generate(wire, instructions, cancelled)
        def receive(outcome):
            status, answer = outcome
            if status == "connected":
                (on_answer or self.result)(answer)
            else:
                self.connect(status, review, review)
        message = {"reply": "Готовлю ответ…", "analysis": "Разбираю аргументы…", "question": "Ищу ответ…"}
        self.run("Переписываю…" if on_answer else message[self.mode], generate, receive, review)

    def result(self, text, variants=None):
        if self.mode == "reply":
            self.reply(text)
            return
        # A panel keeps one result per tab. Nothing is written to chat history or disk.
        if variants is None:
            variants = {}
        self.results[self.mode] = {"text": text, "variants": variants}
        ui = self.page("Разбор" if self.mode == "analysis" else "Ответ на вопрос", self.compose,
                       copy=lambda: self.copy(text))
        body, replies = _analysis_parts(text) if self.mode == "analysis" else (text, [])
        for block in body.split("\n"):
            line = block.strip()
            if not line:
                continue
            heading = line.strip("*#: ") in ("Суть", "Кто в чём прав", "Что уточнить")
            ui.label(ui.body, line.strip("*#: ") if heading else line, size=15 if heading else 16,
                     color=ui.link if heading else ui.ink, bold=heading, top=14 if heading else 6)
        if replies:
            anchor = ui.label(ui.body, "Варианты ответа", size=15, color=ui.link, bold=True, top=18)
        for index, reply in enumerate(replies):
            state = variants.get(index, {"text": reply})
            def open_reply(index=index, state=state):
                def to_analysis(edited):
                    variants[index] = edited
                    self.mode = "analysis"
                    self.result(text, variants)
                self.reply(**state, on_back=to_analysis)
            preview = state["text"].strip() or reply
            ui.row_action(preview, open_reply, "Изменено" if preview != reply else "", filled=True)
        if replies:
            ui.jump_action(anchor, "К ответам · " + str(len(replies)))
        def compose_reply():
            self.mode = "reply"
            self.compose()
        if not replies:
            ui.action("Подготовить реплику", compose_reply)

    def reply(self, text, original=None, on_back=None, history=()):
        original = original or text
        def leave():
            state = {"text": ui.read("answer"), "original": original, "history": history}
            if on_back:
                on_back(state)
            else:
                self.results["reply"] = state
                self.compose()
        ui = self.page("Ответ", leave, copy=lambda: self.copy(value()))
        editor = ui.input("answer", text, "Ваша реплика", minimum=3, maximum=9)
        def value():
            return ui.read("answer").strip()
        def restore():
            self.reply(edited, original, on_back, history)
        def rewrite(tone, preset=None):
            nonlocal edited
            if preset is None:
                edited = value()
            if not edited or len(edited) > QUESTION_LIMIT:
                self.error(f"Введите ответ до {QUESTION_LIMIT} символов.")
                return
            try:
                profile = self.profile() if preset and self.use_style else {"entries": []}
                instructions, payload = _android_request(
                    "reply", "", "", "", profile, False, (edited, tone))
            except ValueError as exc:
                restore()
                self.error(str(exc))
                return
            writing = []
            if preset:
                writing = _style_descriptions(preset)
                instructions = self.prefs.instructions("reply", instructions, writing)
                if preset.get("note"):
                    payload["preset_note"] = preset["note"]
                    instructions += " Учитывай preset_note только для стилистической правки."
            def receive(answer):
                versions = (history + ((edited, original),))[-5:]
                self.reply(answer, on_back=on_back, history=versions)
            wire = json.dumps(payload, ensure_ascii=False)
            if self.prefs.review or preset:
                review = self.page("Запрос в OpenAI", restore)
                review.label(review.body, tone, size=15, color=review.link, bold=True, top=12)
                if writing:
                    review.label(review.body, " · ".join(writing), size=14, color=review.muted, top=8)
                for title, part in _request_sections(payload):
                    if title in ("Задача", "Как изменить"):
                        continue
                    if title != "Текущий ответ":
                        review.label(review.body, title, size=13, color=review.link, top=10)
                    review.label(review.body, part, size=16, top=6)
                review.action("Переписать", lambda: self.submit(wire, instructions, restore, receive))
            else:
                self.submit(wire, instructions, restore, receive)
        def restyle():
            nonlocal edited
            edited = value()
            if not edited or len(edited) > QUESTION_LIMIT:
                self.error(f"Введите ответ до {QUESTION_LIMIT} символов.")
                return
            self.presets.choose(restore, lambda item: rewrite("Сменить стиль ответа", item))
        def learn():
            nonlocal edited
            edited = value()
            try:
                profile = self.profile()
                _new_style_entry(profile, edited, original)
                self.save_profile(profile)
            except ValueError as exc:
                self.error(str(exc))
                return
            self.reply(edited, on_back=on_back, history=history)
            BulletinHelper.show_info("Правка сохранена в «Мой стиль».")
        def insert():
            nonlocal edited
            edited = value()
            if not edited:
                self.error("Введите текст реплики.")
                return
            self.insert(edited, restore)
        edited = text
        if self.prefs.tools:
            ui.actions([(tone, lambda t=tone: rewrite(t)) for tone in self.prefs.tools])
        if self.prefs.restyle:
            ui.button(ui.body, "Сменить стиль", restyle, subtle=True, top=4)
        if history:
            previous, initial = history[-1]
            ui.button(ui.body, "Вернуть предыдущий вариант",
                      lambda: self.reply(previous, initial, on_back, history[:-1]), subtle=True, top=4)
        save = ui.button(ui.body, "Запомнить правку для стиля", learn, subtle=True, top=4)
        def changed(value):
            dirty = value.strip() and value.strip() != original.strip()
            save.setVisibility(View.VISIBLE if dirty else View.GONE)
        ui.watch(editor, changed)
        changed(text)
        ui.action("В черновик", insert)

    def copy(self, text):
        if text:
            copy_to_clipboard(text)
            BulletinHelper.show_info("Текст скопирован.")

    def composer(self):
        composer = self.fragment.getChatActivityEnterView()
        if composer is None or composer.isEditingMessage() or composer.isRecordingAudioVideo():
            return None
        field = composer.getEditField()
        if field is None or not field.isShown() or not field.isEnabled():
            return None
        return field

    def insert(self, text, back, expected=None, replace=False):
        if self.key is None or not self.current():
            self.close()
            return
        try:
            if self.reply_mid < 0 or _quick_target_id(self.fragment, self.key[1]) != self.reply_mid:
                ui = self.page("Сообщение для ответа изменилось", back)
                ui.label(ui.body, text, top=8, size=16)
                ui.action("Скопировать", lambda: self.copy(text))
                return
            field = self.composer()
            if field is None:
                raise ValueError()
            editable = field.getText()
            existing = str(editable)
            position = field.getSelectionEnd()
            if position < 0:
                position = editable.length()
            if (existing or expected is not None) and (existing, position) != expected:
                ui = self.page("Ваш черновик", back)
                ui.label(ui.body, "Новый текст добавится в позицию курсора.", color=ui.muted, size=15, top=8)
                ui.label(ui.body, text, size=16, top=14)
                if self.draft == existing:
                    ui.button(ui.body, "Заменить исходный текст",
                              lambda: self.insert(text, back, (existing, position), replace=True), top=10)
                ui.button(ui.body, "Скопировать", lambda: self.copy(text), subtle=True, top=8)
                ui.action("Добавить в черновик", lambda: self.insert(text, back, (existing, position)))
                return
            # The Android selection and Editable offsets are both in UTF-16 code units.
            original = _EditorState(field, existing)
            if replace and self.draft == existing and existing:
                intended = text
                editable.replace(0, editable.length(), text)
            else:
                raw = existing.encode("utf-16-le")
                offset = 2 * position
                if offset > len(raw):
                    raise ValueError()
                intended = raw[:offset].decode("utf-16-le") + text + raw[offset:].decode("utf-16-le")
                editable.insert(position, text)
            if str(editable) != intended:
                if str(editable) != existing:
                    original.restore(field)
                raise ValueError()
        except Exception:
            ui = self.page("Черновик недоступен", back)
            ui.label(ui.body, text, top=8, size=16)
            ui.action("Скопировать", lambda: self.copy(text))
            return
        self.close()

    def chat_options(self):
        if not self.current():
            self.close()
            return
        ui = self.page("В этом чате", self.compose)
        key = _hint_key(self.fragment)
        ui.row_action("Память чата", lambda: _memory_page(self), "Сводка, стиль и сброс", icon="recent")
        def toggle_hints(enabled):
            if not self.current() or key != _hint_key(self.fragment):
                self.close()
                return
            chats = self.plugin.hint_chats.copy()
            if enabled:
                chats.add(key)
            else:
                chats.discard(key)
            self.plugin.set_setting("hint_chats", json.dumps(sorted(chats)))
            self.plugin.hint_chats = chats
        paused = _setting_enabled(self.plugin, "pause")
        ui.switch("Подсказки в этом чате", key in self.plugin.hint_chats, toggle_hints,
                  "Сейчас на паузе в настройках Суфлёра" if paused else "Кнопка «Подсказать» при новом сообщении")
        if self.mode != "question":
            def toggle_style(enabled):
                self.use_style = enabled
            ui.switch("Применить мой стиль", self.use_style, toggle_style, "До закрытия панели")
        if len(self.source) == 1 and self.source[0][1] == "Я":
            def use_own():
                if self.source_valid():
                    self.style_form(self.chat_options, self.source[0][2])
            ui.row_action("Взять за пример стиля", use_own, icon="edit")
        ui.divider()
        ui.row_action("Настройки Суфлёра", self.open_settings, "ChatGPT, стиль, кнопки и поведение", icon="settings")

    def open_settings(self):
        """Use the host's own settings page. A deep link leaves the current dialog."""
        def launch():
            if not self.current():
                self.close()
                return
            try:
                intent = Intent(Intent.ACTION_VIEW, Uri.parse("https://t.me/exteraSettings?p=sufler"))
                intent.setPackage(self.activity.getPackageName())
                self.activity.startActivity(intent)
            except Exception:
                self.error("Откройте настройки AyuGram → Плагины → Суфлёр.")
                return
            self.close()
        if self.material or self.personal or self.draft or self.source or self.batch or self.results or any(self.questions.values()):
            ui = self.page("Перейти в настройки?", self.chat_options)
            ui.label(ui.body, "Текущий запрос и ответы закроются. Черновик в чате сохранится.", top=10)
            ui.button(ui.body, "Остаться в чате", self.compose, subtle=True, top=8)
            ui.action("Открыть настройки", launch)
        else:
            launch()

    def styles(self, back):
        ui = self.page("Мой стиль", back)
        try:
            profile = self.profile()
            rows = profile["entries"]
        except ValueError as exc:
            self.error(str(exc))
            return
        def reload_styles():
            self.styles(back)
        ui.row_action("Мои правила", lambda: self.style_note(profile.get("note", ""), reload_styles),
                      profile.get("note") or "Например, с маленькой буквы и без точки в конце",
                      icon="edit", filled=True, preview=True)
        ui.row_action("Проверить обучение", lambda: _style_trial(self, reload_styles),
                      "Локальный тест без сохранения", icon="discussion")
        ui.label(ui.body, "Примеры и правки", size=15, color=ui.link, bold=True, top=18)
        detail = ("В запрос войдут до четырёх последних примеров и четырёх правок." if rows else
                  "Добавьте пару своих обычных ответов. Суфлёр учтёт длину фраз, слова и тон.")
        ui.label(ui.body, detail, size=14, color=ui.muted, top=6)
        for entry in reversed(rows):
            title = " ".join(entry["preferred"].split())
            if len(title) > 68:
                title = title[:67] + "…"
            ui.row_action(title, lambda row=entry: self.entry(row, reload_styles),
                          "Правка" if entry["kind"] == "correction" else "Пример")
        ui.action("Добавить пример", lambda: self.style_form(reload_styles))

    def style_note(self, note, back):
        ui = self.page("Мои правила", back)
        edit = ui.input("note", note, "Например, на «ты», коротко и без эмодзи", minimum=3, maximum=8)
        ui.label(ui.body, "Эти пожелания увидит OpenAI при подготовке реплик с вашим стилем. "
                 "Оставьте поле пустым, чтобы убрать их.", size=14, color=ui.muted, top=10)
        counter = ui.label(ui.body, "", size=13, color=ui.muted, top=8)
        counter.setGravity(Gravity.END)
        def save():
            if not self.current():
                self.close()
                return
            try:
                data = self.profile()
                value = ui.read("note").strip()
                if value:
                    data["note"] = checked_text(value, "Мои правила", _NOTE_LIMIT)
                else:
                    data.pop("note", None)
                self.save_profile(data)
                back()
            except ValueError as exc:
                self.error(str(exc))
        button = ui.action("Сохранить", save)
        def changed(value):
            size = len(value.strip())
            valid = size <= _NOTE_LIMIT
            counter.setText(f"{size} / {_NOTE_LIMIT}")
            counter.setTextColor(ui.muted if valid else ui.danger)
            button.setEnabled(valid)
            button.setAlpha(1.0 if valid else .45)
        ui.watch(edit, changed)
        changed(note)

    def entry(self, entry, back):
        ui = self.page("Моя правка" if entry.get("draft") else "Мой пример", back)
        if entry.get("draft"):
            ui.label(ui.body, entry["draft"], color=ui.muted, top=12)
        ui.label(ui.body, entry["preferred"], size=16, top=12)
        def remove():
            try:
                profile = self.profile()
                profile["entries"] = [row for row in profile["entries"] if row != entry]
                self.save_profile(profile)
                back()
            except ValueError as exc:
                self.error(str(exc))
        ui.row_action("Удалить", remove, destructive=True)

    def style_form(self, back, example=""):
        ui = self.page("Мой пример", back)
        ui.input("example", example, "Напишите так, как обычно отвечаете", minimum=4, maximum=10)
        def store():
            try:
                profile = self.profile()
                _new_style_entry(profile, ui.read("example"))
                self.save_profile(profile)
            except ValueError as exc:
                self.error(str(exc))
                return
            back()
        ui.action("Сохранить пример", store)

    def account(self, back):
        def show(status):
            if status != "connected":
                self.connect(status, lambda: self.account(back), back)
                return
            ui = self.page("Вход сохранён", back)
            left, right = 10 + secrets.randbelow(80), 10 + secrets.randbelow(80)
            question = f"Сколько будет {left} + {right}?"
            ui.row_action("Проверить ответ GPT",
                          lambda: self.probe(question, left + right, lambda: self.account(back)),
                          f"В OpenAI уйдёт только вопрос «{question}»", filled=True)
            ui.row_action("Проверить сессию", lambda: _session_probe(self, lambda: self.account(back)),
                          "Два запроса на выдуманном диалоге. Без ваших чатов.")
            ui.row_action("Лимиты ChatGPT", self.usage)
            ui.row_action("Отключить", lambda: self.disconnect(back), destructive=True)
        self.run("Проверяю вход…", lambda _: plan_status(), show, back)

    def probe(self, question, expected, back):
        # A real, opt-in generation independent of the current chat, style and draft.
        def request(cancelled):
            return plan_generate(json.dumps({"question": question}, ensure_ascii=False),
                                 "Ответь на вопрос из поля question только целым числом.",
                                 cancelled, include_model=True)
        def show(result):
            model, answer = result
            correct = answer.strip().rstrip(".") == str(expected)
            ui = self.page("ChatGPT отвечает" if correct else "Ответ получен", back)
            ui.label(ui.body, str(model), color=ui.link, size=15, bold=True, top=10)
            ui.label(ui.body, question, top=12, color=ui.muted)
            ui.label(ui.body, answer, size=20, bold=True, top=6)
            if not correct:
                ui.label(ui.body, f"Ожидалось число {expected}. Проверьте ответ модели.", top=10, color=ui.muted)
            ui.action("Готово", back)
        self.run("Жду ответа GPT…", request, show, back)

    def disconnect(self, back):
        ui = self.page("Отключить ChatGPT?", lambda: self.account(back))
        ui.label(ui.body, "При следующем запросе потребуется снова войти в аккаунт.", top=10)
        def logout(_):
            _drop_channel()
            plan_logout()
        ui.action("Отключить", lambda: self.run("Отключаю…", logout, lambda _: back(), back))

    def connect(self, status, after, back):
        title = "Разрешите доступ к плану" if status == "permission_required" else "Войти с ChatGPT"
        if status == "reauthorize":
            title = "Войдите заново"
        ui = self.page(title, back)
        ui.label(ui.body, "Подтвердите доступ в браузере телефона и вернитесь в AyuGram.",
                 top=12, color=ui.muted)
        def login(cancelled):
            _drop_channel()
            plan_login(lambda url: self.browser(url, cancelled), cancelled)
        ui.action("Открыть вход OpenAI", lambda: self.run("Ожидаю вход в браузере…", login, lambda _: after(), back))

    def launch_browser(self, url):
        intent = Intent(Intent.ACTION_VIEW, Uri.parse(url))
        intent.addCategory(Intent.CATEGORY_BROWSABLE)
        self.activity.startActivity(intent)

    def usage(self):
        try:
            self.launch_browser(_AP_USAGE)
        except Exception:
            self.error("Не удалось открыть браузер.")

    def browser(self, url, cancelled):
        finished = threading.Event()
        succeeded = []
        def open_url():
            try:
                if not cancelled.is_set() and self.current():
                    self.launch_browser(url)
                    succeeded.append(True)
            except Exception:
                pass
            finally:
                finished.set()
        run_on_ui_thread(open_url)
        if not finished.wait(10) or not succeeded:
            raise PlanError("Не удалось открыть браузер.")

    def status(self, marker, message):
        if isinstance(marker, _RunSignal):
            marker.stage(message)
            if message.startswith("Запрос к GPT · "):
                marker.part = message.split(" · ", 1)[1]
            elif message.endswith("продолжение…"):
                marker.part = "2 из 2"
        def update():
            if self.busy is marker and self.current():
                self.progress_label.setText(message)
            else:
                marker.set()
        run_on_ui_thread(update)

    def run(self, message, work, success, back):
        if self.busy is not None or not self.current():
            return
        # An external browser login has its own cancellation and timeout logic.
        marker = _RunSignal(self.prefs.effort, message, 0 if "браузере" in message else 45)
        if message == "Проверяю первую реплику…":
            marker.part = "1 из 2"
        self.busy = marker
        def leave():
            marker.set()
            self.busy = None
            back()
        ui = self.page("Суфлёр")
        self.back = leave
        self.progress_label = ui.progress(message)
        ui.button(ui.body, "Отмена", leave, subtle=True)
        def finish(result, error, reauthorize=False):
            if self.busy is not marker:
                return
            if not self.current():
                self.close()
                return
            self.busy = None
            if reauthorize:
                # Returning from the browser must not replay a failed request automatically.
                self.connect("reauthorize", back, back)
            elif error:
                self.page("Не удалось продолжить", back)
                ui.label(ui.body, error, size=16, top=12)
                ui.action("Вернуться", back)
            else:
                success(result)
        def tick():
            if self.busy is not marker:
                return
            if not self.current():
                self.close()
                return
            if marker.expired():
                marker.set()
                finish(None, marker.alert())
                return
            if marker.snapshot[1]:
                details = marker.details() if marker.part or marker.snapshot[0] in (
                    "Подключаюсь к GPT", "Готовлю ответ", "Получаю ответ", "Открываю сессию"
                ) else f"{marker.elapsed()} с"
                self.progress_label.setText(marker.snapshot[0] + "\n" + details)
            _progress_tick(tick)
        _progress_tick(tick)
        def worker():
            try:
                result = work(marker)
            except PlanLoginRequired:
                run_on_ui_thread(lambda: finish(None, None, reauthorize=True))
            except PlanError as error:
                run_on_ui_thread(lambda msg=str(error): finish(None, msg))
            except Exception:
                run_on_ui_thread(lambda: finish(None, "Проверьте подключение ChatGPT и повторите запрос."))
            else:
                run_on_ui_thread(lambda: finish(result, None))
        threading.Thread(target=worker, name="AyuPrompter", daemon=True).start()
