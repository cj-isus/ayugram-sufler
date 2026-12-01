__id__ = "sufler"
__name__ = "Суфлёр"
__description__ = "Личный собеседник над открытым чатом: разобрать разговор, задать вопрос и подготовить реплику."
__author__ = "Суфлёр"
__version__ = "0.1.0"
__icon__ = "exteraPlugins/1"
__app_version__ = ">=12.5.1"
__sdk_version__ = ">=1.4.4.3"
__category__ = ["chats", "integrations"]

import json
import threading

from android.content import Intent
from android.net import Uri
from android.text import InputType
from android.widget import CheckBox, EditText, LinearLayout, ScrollView, TextView
from android_utils import copy_to_clipboard, run_on_ui_thread
from base_plugin import BasePlugin, MenuItemData, MenuItemType
from client_utils import get_last_fragment
from org.telegram.messenger import AndroidUtilities, UserConfig
from org.telegram.ui.ActionBar import Theme
from ui.alert import AlertDialogBuilder
from ui.bulletin import BulletinHelper


_MODE_TITLES = {
    "reply": "Что ответить",
    "analysis": "Разобрать разговор",
    "question": "Задать свой вопрос",
}


def _chat_key(fragment):
    return (fragment.getCurrentAccount(), fragment.getDialogId(), fragment.getTopicId())


def _ordinary_text(fragment, message):
    """Read content only after every guard. Unknown client fields fail closed."""
    try:
        if fragment.getCurrentEncryptedChat() is not None or fragment.isPeerNoForwards():
            return ""
        chat = fragment.getCurrentChat()
        if chat is not None:
            if chat.noforwards or chat.ayuNoforwards or chat.migrated_to is not None:
                return ""
        else:
            full = fragment.getCurrentUserInfo()
            if full is None or full.noforwards_peer_enabled or full.noforwards_my_enabled:
                return ""
        owner = message.messageOwner
        if (message.getDialogId() != fragment.getDialogId() or message.deleted or
                owner.ayuDeleted or owner.noforwards or owner.ayuNoforwards or
                owner.id <= 0 or owner.ttl or owner.ttl_period or owner.destroyTime or
                owner.destroyTimeMillis or owner.fwd_from is not None or
                owner.action is not None or not owner.restriction_reason.isEmpty() or
                message.isEphemeral() or message.isSecretMedia() or not message.canForwardMessage()):
            return ""
        if str(owner.getClass().getSimpleName()) != "TL_message":
            return ""
        if owner.media is not None and str(owner.media.getClass().getSimpleName()) != "TL_messageMediaEmpty":
            return ""
        return str(owner.message or "").strip()
    except Exception:
        return ""


class AyuPrompterPlugin(BasePlugin):
    def on_plugin_load(self):
        self.panel = None
        self.loaded = True
        plan_start()
        self.add_menu_item(MenuItemData(
            menu_type=MenuItemType.CHAT_ACTION_MENU, text="Суфлёр",
            icon="msg_edit", on_click=lambda ctx: self.open_panel(ctx, False),
        ))
        self.add_menu_item(MenuItemData(
            menu_type=MenuItemType.MESSAGE_CONTEXT_MENU, text="Обсудить с суфлёром",
            icon="msg_edit", on_click=lambda ctx: self.open_panel(ctx, True),
        ))

    def on_plugin_unload(self):
        self.loaded = False
        old_panel, self.panel = self.panel, None
        if old_panel:
            run_on_ui_thread(old_panel.close)
        plan_stop()

    def open_panel(self, context, selected):
        def open_here():
            fragment = context.get("fragment") or get_last_fragment()
            if not self.loaded or fragment is None or fragment != get_last_fragment():
                return
            try:
                panel = _PrompterPanel(self, fragment)
            except Exception:
                BulletinHelper.show_error("Откройте диалог и снова выберите «Суфлёр».")
                return
            if self.panel:
                self.panel.close()
            self.panel = panel
            if selected:
                panel.material = _ordinary_text(fragment, context.get("message"))
                if not panel.material:
                    BulletinHelper.show_info("Текст этой реплики недоступен. Можно задать собственный вопрос.")
            panel.menu()
        run_on_ui_thread(open_here)


class _PrompterPanel:
    def __init__(self, plugin, fragment):
        self.plugin = plugin
        self.fragment = fragment
        self.key = _chat_key(fragment)
        self.activity = fragment.getParentActivity()
        if self.activity is None:
            raise ValueError("Диалог закрыт.")
        user_id = int(UserConfig.getInstance(self.key[0]).getClientUserId())
        if not user_id:
            raise ValueError("Аккаунт закрыт.")
        self.profile_key = "style_v1_" + str(user_id)
        self.dialog = None
        self.mode = "reply"
        self.question = ""
        self.material = ""
        self.personal = ""
        self.allow_personal = False
        self.busy = None

    def current(self):
        try:
            return (self.plugin.loaded and self.plugin.panel is self and
                    self.fragment == get_last_fragment() and _chat_key(self.fragment) == self.key)
        except Exception:
            return False

    def close(self):
        self.busy = None
        if self.plugin.panel is self:
            self.plugin.panel = None
        dialog, self.dialog = self.dialog, None
        if dialog:
            dialog.dismiss()
        self.material = self.question = self.personal = ""

    def dialog_with_title(self, title):
        dialog = AlertDialogBuilder(self.activity)
        dialog.set_title(title)
        return dialog

    def show(self, dialog):
        if self.current():
            if self.dialog and self.dialog is not dialog:
                self.dialog.dismiss()
            self.dialog = dialog
            dialog.set_on_cancel_listener(lambda _: self.close())
            dialog.show()

    def action(self, fn):
        def click(dialog, which):
            dialog.dismiss()
            if self.current():
                fn()
        return click

    def notice(self, title, message, back):
        dialog = self.dialog_with_title(title)
        dialog.set_message(message)
        dialog.set_positive_button("Назад", self.action(back))
        self.show(dialog)

    def choices(self, title, items, back=None):
        dialog = self.dialog_with_title(title)
        def choose(visible, index):
            visible.dismiss()
            if self.current():
                items[index][1]()
        dialog.set_items([name for name, _ in items], choose)
        dialog.set_negative_button("Назад" if back else "Закрыть", self.action(back or self.close))
        self.show(dialog)

    def menu(self):
        modes = [(title, lambda m=mode: self.form(m)) for mode, title in _MODE_TITLES.items()]
        self.choices("Суфлёр", modes + [
            ("Мой стиль", self.styles),
            ("Подписка ChatGPT", self.account),
        ])

    def layout(self):
        body = LinearLayout(self.activity)
        body.setOrientation(1)
        pad = AndroidUtilities.dp(18)
        body.setPadding(pad, 0, pad, pad)
        body.setFocusableInTouchMode(True)
        scroll = ScrollView(self.activity)
        scroll.addView(body)
        return scroll, body

    def field(self, body, label, value, hint):
        title = TextView(self.activity)
        title.setText(label)
        title.setTextColor(Theme.getColor(Theme.key_dialogTextBlack))
        title.setPadding(0, AndroidUtilities.dp(10), 0, 0)
        body.addView(title)
        edit = EditText(self.activity)
        edit.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE |
                          InputType.TYPE_TEXT_FLAG_CAP_SENTENCES)
        edit.setTextColor(Theme.getColor(Theme.key_dialogTextBlack))
        edit.setHintTextColor(Theme.getColor(Theme.key_dialogTextGray3))
        edit.setHint(hint)
        edit.setText(value)
        edit.setMaxLines(5)
        body.addView(edit)
        return edit

    def form(self, mode):
        self.mode = mode
        dialog = self.dialog_with_title(_MODE_TITLES[mode])
        scroll, body = self.layout()
        q = self.field(body, "Ваш вопрос или пожелание", self.question, "Например, какую деталь стоит уточнить?")
        material = self.field(body, "Материал разговора", self.material, "Свой пересказ или разрешённый фрагмент")
        personal = self.field(body, "Лично для суфлёра", self.personal, "Что вы знаете или чего хотите добиться?")
        allow = CheckBox(self.activity)
        allow.setText("Можно упоминать мой личный контекст в готовой реплике")
        allow.setTextColor(Theme.getColor(Theme.key_dialogTextBlack))
        allow.setChecked(self.allow_personal)
        body.addView(allow)
        dialog.set_view(scroll)
        def capture():
            self.question = str(q.getText()).strip()
            self.material = str(material.getText()).strip()
            self.personal = str(personal.getText()).strip()
            self.allow_personal = bool(allow.isChecked())
        def review():
            capture()
            self.review()
        def back():
            capture()
            self.menu()
        dialog.set_positive_button("Предпросмотр", self.action(review))
        dialog.set_negative_button("Назад", self.action(back))
        self.show(dialog)

    def profile(self):
        raw = self.plugin.get_setting(self.profile_key, '{"entries":[]}')
        data = json.loads(str(raw))
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            raise ValueError("Не удалось прочитать профиль стиля.")
        return data

    def save_profile(self, profile):
        self.plugin.set_setting(self.profile_key, json.dumps(profile, ensure_ascii=False))

    def review(self):
        try:
            instructions, payload = build_assistant_request(
                self.mode, self.question, self.material, self.personal, self.profile(), self.allow_personal)
            wire = json.dumps(payload, ensure_ascii=False)
        except ValueError as error:
            self.notice("Проверьте запрос", str(error), lambda: self.form(self.mode))
            return
        dialog = self.dialog_with_title("Что получит OpenAI")
        scroll, body = self.layout()
        for text, size in [
            ("Проверьте весь запрос, включая свои примеры стиля.", 15),
            (_preview_payload(payload), 16),
            ("Отправляя, вы подтверждаете, что можете передать эти данные OpenAI. "
             "Для чужих реплик требуется разрешение на этот фрагмент и согласие участников.", 14),
        ]:
            view = TextView(self.activity)
            view.setText(text)
            view.setTextColor(Theme.getColor(Theme.key_dialogTextBlack))
            view.setTextSize(size)
            view.setPadding(0, AndroidUtilities.dp(8), 0, AndroidUtilities.dp(4))
            body.addView(view)
        dialog.set_view(scroll)
        dialog.set_negative_button("Изменить", self.action(lambda: self.form(self.mode)))
        dialog.set_positive_button("Подтверждаю и отправляю", self.action(lambda: self.submit(wire, instructions)))
        self.show(dialog)

    def submit(self, wire, instructions):
        def generate():
            status = plan_status()
            if status != "connected":
                return status, None
            return status, plan_generate(wire, instructions)
        def receive(outcome):
            status, answer = outcome
            if status == "connected":
                self.result(answer)
            else:
                self.connect(status, self.review, self.review)
        self.run("Готовлю ответ…", generate, receive, lambda: self.form(self.mode))

    def result(self, text):
        dialog = self.dialog_with_title(_MODE_TITLES[self.mode])
        dialog.set_message(text)
        if self.mode == "reply":
            dialog.set_positive_button("В черновик", self.action(lambda: self.insert(text)))
            dialog.set_negative_button("Скопировать", self.action(lambda: copy_to_clipboard(text)))
            dialog.set_neutral_button("Исправить", self.action(lambda: self.style_form(text)))
        else:
            dialog.set_positive_button("Предложить реплику", self.action(lambda: self.form("reply")))
            dialog.set_negative_button("Скопировать для себя", self.action(lambda: copy_to_clipboard(text)))
            dialog.set_neutral_button("Назад", self.action(self.menu))
        self.show(dialog)

    def insert(self, text):
        try:
            composer = self.fragment.getChatActivityEnterView()
            if (composer is None or composer.isEditingMessage() or composer.isRecordingAudioVideo()
                    or composer.getEditField() is None or not composer.getEditField().isShown()
                    or not composer.getEditField().isEnabled()):
                raise ValueError()
            field = composer.getEditField()
            editable = field.getText()
            # Insert at the cursor, preserving all existing text, spans and formatting.
            position = field.getSelectionEnd()
            if position < 0:
                position = editable.length()
            editable.insert(position, text)
        except Exception:
            self.notice("Поле ввода недоступно", "Можно скопировать ответ.", lambda: self.result(text))

    def styles(self):
        rows = self.profile()["entries"]
        items = [("Добавить свой пример", self.style_form)]
        for row in reversed(rows):
            mark = "Правка" if row["kind"] == "correction" else "Пример"
            title = " ".join(row["preferred"].split())
            items.append((mark + " · " + title[:58], lambda entry=row: self.entry(entry)))
        self.choices("Мой стиль", items, self.menu)

    def entry(self, row):
        dialog = self.dialog_with_title("Сохранённая правка" if row["draft"] else "Мой пример")
        content = ("Было\n" + row["draft"] + "\n\nМой вариант\n" if row["draft"] else "") + row["preferred"]
        dialog.set_message(content)
        def remove():
            profile = self.profile()
            profile["entries"] = [entry for entry in profile["entries"] if entry["id"] != row["id"]]
            self.save_profile(profile)
            self.styles()
        dialog.set_positive_button("Удалить", self.action(remove))
        dialog.set_negative_button("Назад", self.action(self.styles))
        self.show(dialog)

    def style_form(self, draft=None, value=None):
        dialog = self.dialog_with_title("Запомнить мою правку" if draft else "Мой пример")
        scroll, body = self.layout()
        if draft:
            original = self.field(body, "Исходная реплика · выберите короткий фрагмент", draft, "")
        preferred = self.field(body, "Мой вариант", value if value is not None else draft or "",
                               "Как вы сами написали бы это?")
        dialog.set_view(scroll)
        def store():
            final = str(preferred.getText()).strip()
            before = str(original.getText()).strip() if draft else None
            if (not final or len(final) > 1200 or
                    (draft and (not before or len(before) > 1200 or before == final))):
                self.notice("Проверьте пример", "До 1200 символов в каждом поле. Для правки нужен изменённый вариант.",
                            lambda: self.style_form(before or draft, final))
                return
            kind = "correction" if draft else "example"
            profile = self.profile()
            rows = profile["entries"]
            if sum(row["kind"] == kind for row in rows) >= 12:
                self.notice("Профиль заполнен", "Удалите один старый пример этого типа.", self.styles)
                return
            new_id = max((row["id"] for row in rows), default=0) + 1
            rows.append({"id": new_id, "kind": kind, "draft": before, "preferred": final})
            self.save_profile(profile)
            if draft:
                self.result(final)
            else:
                self.styles()
        dialog.set_positive_button("Сохранить для стиля", self.action(store))
        dialog.set_negative_button("Назад", self.action(lambda: self.result(draft) if draft else self.styles()))
        self.show(dialog)

    def account(self):
        self.run("Проверяю подключение…", plan_status, self.account_actions, self.menu)

    def account_actions(self, status):
        if status == "connected":
            self.choices("Подписка подключена", [
                ("Лимиты ChatGPT", self.usage),
                ("Отключить от суфлёра", lambda: self.run("Отключаю…", plan_logout,
                 lambda _: self.menu(), self.menu)),
            ], self.menu)
        else:
            self.connect(status, self.account, self.menu)

    def connect(self, status, after, back):
        title = "Разрешите доступ к модели" if status == "permission_required" else "Войти с ChatGPT"
        self.choices(title, [("Открыть вход OpenAI", lambda: self.run("Ожидаю вход в браузере…",
            lambda: plan_login(self.browser), lambda _: after(), back))], back)

    def launch_browser(self, url):
        intent = Intent(Intent.ACTION_VIEW, Uri.parse(url))
        intent.addCategory(Intent.CATEGORY_BROWSABLE)
        self.activity.startActivity(intent)

    def usage(self):
        try:
            self.launch_browser("https://chatgpt.com/codex/settings/usage")
        except Exception:
            self.notice("Лимиты ChatGPT", "Не удалось открыть браузер.", self.account)

    def browser(self, url):
        finished = threading.Event()
        succeeded = []
        def open_url():
            try:
                if self.current():
                    self.launch_browser(url)
                    succeeded.append(True)
            except Exception:
                pass
            finally:
                finished.set()
        run_on_ui_thread(open_url)
        if not finished.wait(10) or not succeeded:
            raise ValueError("Не удалось открыть браузер.")

    def run(self, title, work, success, back):
        marker = object()
        self.busy = marker
        dialog = self.dialog_with_title(title)
        dialog.set_negative_button("Скрыть", self.action(self.close))
        self.show(dialog)
        def finish(result, error):
            if self.busy is not marker or not self.current():
                return
            self.busy = None
            dialog.dismiss()
            if error:
                self.notice("Суфлёр", error, back)
            else:
                success(result)
        def worker():
            try:
                result = work()
            except PlanError as error:
                run_on_ui_thread(lambda msg=str(error): finish(None, msg))
            except Exception:
                run_on_ui_thread(lambda: finish(None, "Не удалось завершить действие. Проверьте подключение ChatGPT."))
            else:
                run_on_ui_thread(lambda: finish(result, None))
        threading.Thread(target=worker, name="AyuPrompter", daemon=True).start()


def _preview_payload(payload):
    captions = {
        "mode": "Задача", "question": "Вопрос", "discussion_material": "Материал",
        "personal_context": "Личный контекст", "style_examples": "Мои примеры",
        "style_corrections": "Мои правки", "draft": "Черновик", "preferred": "Мой вариант",
        "allow_context_in_reply": "Упоминать личный контекст в реплике",
    }
    def describe(value):
        if isinstance(value, dict):
            return "\n\n".join(captions.get(k, k) + "\n" + describe(v) for k, v in value.items())
        if isinstance(value, list):
            return "\n\n".join(describe(v) for v in value) or "—"
        if isinstance(value, bool):
            return "Да" if value else "Нет"
        return str(value) if value else "—"
    return describe(payload)
