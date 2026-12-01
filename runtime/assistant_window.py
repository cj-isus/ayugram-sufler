"""Local Windows trial window for the personal writing assistant."""

import importlib
import json
import queue
import sqlite3
import threading
import tkinter as tk
import webbrowser
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText

import style_profile as style


from assistant_core import MAX_CONTEXT, build_assistant_request
INPUT_MODES = ("reply", "analysis")
CONNECTION = {
    "connected": "Вход ChatGPT сохранён на этом ПК",
    "login_required": "Требуется вход в ChatGPT",
    "permission_required": "Требуется разрешение на использование плана",
}


def read_text(widget):
    return widget.get("1.0", "end-1c").strip()


def write_text(widget, value):
    widget.delete("1.0", "end")
    widget.insert("1.0", value)


class AssistantWindow:
    def __init__(self, root, client=None, profile_path=None):
        self.root = root
        self.client = client
        self.profile_path = profile_path
        self.events = queue.SimpleQueue()
        self.busy = False
        self.connection = ""
        self.original = ""
        self.last_saved = ""
        self.mode = "reply"
        self.saved_views = {}
        self.entries = {}
        self.buttons = []
        root.title("Суфлёр · Личное окно")
        root.geometry("790x735")
        root.minsize(570, 600)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)
        header = ttk.Frame(root, padding=(16, 12, 16, 6))
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        self.account_text = tk.StringVar(value="Проверяю локальное подключение…")
        ttk.Label(header, textvariable=self.account_text, wraplength=400).grid(row=0, column=0, sticky="w")
        self.login_button = self.button(header, "Войти через ChatGPT", lambda: self.account("login"))
        self.login_button.grid(row=0, column=1, padx=4)
        self.logout_button = self.button(header, "Отключить", lambda: self.account("logout"))
        self.logout_button.grid(row=0, column=2)
        self.usage_button = self.button(header, "Лимиты", lambda: webbrowser.open("https://chatgpt.com/settings/usage"))
        self.usage_button.grid(row=0, column=3, padx=(4, 0))
        tabs = ttk.Notebook(root)
        tabs.grid(row=1, column=0, sticky="nsew", padx=16, pady=7)
        request = ttk.Frame(tabs, padding=12)
        library = ttk.Frame(tabs, padding=12)
        tabs.add(request, text="Мой запрос")
        tabs.add(library, text="Примеры и правки")
        self.build_request(request)
        self.build_library(library)
        self.note = tk.StringVar()
        ttk.Label(root, textvariable=self.note, wraplength=700, padding=(16, 3, 16, 9)).grid(
            row=2, column=0, sticky="ew"
        )
        self.run("Открываю локальный профиль…", self.initial_data, self.initial_loaded)

    def button(self, parent, label, command):
        button = ttk.Button(parent, text=label, command=command)
        self.buttons.append(button)
        return button

    def build_request(self, tab):
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=2)
        tab.rowconfigure(5, weight=2)
        modes = ttk.Frame(tab)
        modes.grid(row=0, column=0, sticky="w", pady=(0, 6))
        self.mode_var = tk.StringVar(value=self.mode)
        for value, label in zip(INPUT_MODES, ("Что ответить", "Разбор переписки")):
            radio = ttk.Radiobutton(modes, text=label, variable=self.mode_var, value=value,
                                    command=self.change_mode)
            radio.pack(side="left", padx=(0, 14))
            self.buttons.append(radio)
        inputs = ttk.Notebook(tab)
        inputs.grid(row=1, column=0, sticky="nsew", pady=(0, 6))
        main = ttk.Frame(inputs, padding=7)
        private = ttk.Frame(inputs, padding=7)
        inputs.add(main, text="Материал и вопрос")
        inputs.add(private, text="Мой контекст")
        main.columnconfigure(0, weight=1)
        main.rowconfigure(1, weight=1)
        ttk.Label(main, text="Свой пересказ, учебный пример или фрагмент, который вы вправе передать ИИ.",
                  wraplength=485).grid(row=0, column=0, sticky="w")
        self.material = ScrolledText(main, height=3, wrap="word", undo=True)
        self.material.grid(row=1, column=0, sticky="nsew", pady=(3, 5))
        ttk.Label(main, text="Ваш вопрос или пожелание к ответу · по желанию").grid(row=2, column=0, sticky="w")
        self.question = ScrolledText(main, height=2, wrap="word", undo=True)
        self.question.grid(row=3, column=0, sticky="ew", pady=(3, 0))
        private.columnconfigure(0, weight=1)
        private.rowconfigure(1, weight=1)
        ttk.Label(private, text="Что вы знаете о ситуации? При разборе эти пояснения получит ChatGPT. "
                  "Для отдельного черновика их можно разрешить ниже.", wraplength=480).grid(row=0, column=0, sticky="w")
        self.context = ScrolledText(private, height=3, wrap="word", undo=True)
        self.context.grid(row=1, column=0, sticky="nsew", pady=4)
        self.allow_context = tk.BooleanVar(value=False)
        permission = ttk.Checkbutton(private, variable=self.allow_context,
                                     text="Разрешаю включать сведения из пояснений в предлагаемые реплики")
        permission.grid(row=2, column=0, sticky="w")
        self.buttons.append(permission)
        self.share_note = tk.StringVar()
        ttk.Label(tab, textvariable=self.share_note, wraplength=510).grid(row=2, column=0, sticky="w")
        self.ask_button = self.button(tab, "Получить ответ", self.generate)
        self.ask_button.grid(row=3, column=0, sticky="w", pady=(6, 12))
        self.output_label = tk.StringVar()
        ttk.Label(tab, textvariable=self.output_label).grid(row=4, column=0, sticky="w")
        self.output = ScrolledText(tab, height=5, wrap="word", undo=True)
        self.output.grid(row=5, column=0, sticky="nsew", pady=(4, 6))
        controls = ttk.Frame(tab)
        controls.grid(row=6, column=0, sticky="ew")
        self.save_button = self.button(controls, "Запомнить мою правку", self.save_correction)
        self.save_button.pack(side="left")
        self.copy_button = self.button(controls, "Скопировать", self.copy)
        self.copy_button.pack(side="left", padx=6)
        self.reply_button = self.button(controls, "Предложить ответ", self.suggest_after_analysis)
        self.update_mode_labels()

    def update_mode_labels(self):
        if self.mode == "analysis":
            self.ask_button.configure(text="Разобрать переписку")
            self.share_note.set("ChatGPT получит материал, вопрос и личный контекст. Для формулировки предложений "
                                "будут приложены до четырёх примеров и четырёх правок из профиля.")
            self.output_label.set("Личный разбор")
            self.copy_button.configure(text="Скопировать разбор")
            self.save_button.pack_forget()
            self.reply_button.pack(side="left")
        else:
            self.ask_button.configure(text="Получить ответ")
            self.share_note.set("ChatGPT получит материал, вопрос, до четырёх примеров и четырёх правок. "
                                "Личные пояснения прикладываются по разрешению на вкладке «Мой контекст».")
            self.output_label.set("Черновик · здесь можно внести свою правку")
            self.copy_button.configure(text="Скопировать черновик")
            self.reply_button.pack_forget()
            self.save_button.pack(side="left", before=self.copy_button)

    def change_mode(self):
        next_mode = self.mode_var.get()
        if next_mode == self.mode:
            return
        self.saved_views[self.mode] = (self.original, read_text(self.output), self.last_saved)
        self.mode = next_mode
        self.original, current, self.last_saved = self.saved_views.get(self.mode, ("", "", ""))
        self.output.configure(state="normal")
        write_text(self.output, current)
        self.output.edit_reset()
        self.update_mode_labels()
        self.refresh_controls()
        self.note.set("")

    def suggest_after_analysis(self):
        self.mode_var.set("reply")
        self.change_mode()
        self.generate()

    def build_library(self, tab):
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=2)
        tab.rowconfigure(3, weight=1)
        ttk.Label(tab, text="Сохранённые примеры и правки").grid(row=0, column=0, sticky="w")
        frame = ttk.Frame(tab)
        frame.grid(row=1, column=0, sticky="nsew", pady=(4, 6))
        self.listing = ttk.Treeview(frame, columns=("kind", "text"), show="headings",
                                    height=4, selectmode="browse")
        self.listing.heading("kind", text="Вид")
        self.listing.heading("text", text="Ваш вариант")
        self.listing.column("kind", width=85, minwidth=70, stretch=False)
        self.listing.column("text", width=250)
        scrollbar = ttk.Scrollbar(frame, command=self.listing.yview)
        self.listing.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.listing.pack(expand=True, fill="both")
        self.listing.bind("<<TreeviewSelect>>", self.selected)
        self.delete_button = self.button(tab, "Удалить выбранное", self.delete_entry)
        self.delete_button.grid(row=2, column=0, sticky="w")
        self.detail = ScrolledText(tab, height=3, wrap="word", state="disabled")
        self.detail.grid(row=3, column=0, sticky="nsew", pady=(5, 10))
        ttk.Label(tab, text=f"Свой пример сообщения · до {style.EXAMPLE_LIMIT} символов").grid(
            row=4, column=0, sticky="w")
        self.example = ScrolledText(tab, height=3, wrap="word", undo=True)
        self.example.grid(row=5, column=0, sticky="ew", pady=4)
        self.button(tab, "Добавить пример", self.save_example).grid(row=6, column=0, sticky="w")

    def get_client(self):
        if self.client is None:
            try:
                self.client = importlib.import_module("plan_client")
            except ImportError as exc:
                raise ValueError("Для подключения нужен Windows и пакеты из runtime/plan-requirements.txt. "
                                 "В папке проекта выполните: python -m pip install -r runtime/plan-requirements.txt") from exc
        return self.client

    def local_status(self):
        return self.get_client().plan_status()

    def initial_data(self):
        profile = style.load_profile(self.profile_path)
        try:
            return profile, self.local_status(), ""
        except Exception as exc:
            return profile, "", self.error_text(exc)

    def initial_loaded(self, data):
        profile, self.connection, message = data
        self.populate(profile)
        self.account_text.set(CONNECTION.get(self.connection, "Подключение недоступно"))
        self.note.set(message)
        self.refresh_controls()

    def error_text(self, exc):
        if isinstance(exc, ValueError) or (self.client and isinstance(exc, self.client.PlanError)):
            return str(exc)
        if isinstance(exc, (sqlite3.Error, OSError)):
            return "Не удалось открыть локальные данные. Проверьте доступ к файлам и повторите."
        return "Не удалось завершить действие. Проверьте подключение и повторите."

    def run(self, label, work, success, after_error=None):
        if self.busy:
            return
        self.busy = True
        self.refresh_controls()
        self.note.set(label)

        def background():
            try:
                self.events.put((True, work()))
            except Exception as exc:
                self.events.put((False, self.error_text(exc)))

        def receive():
            try:
                ok, result = self.events.get_nowait()
            except queue.Empty:
                self.root.after(50, receive)
                return
            self.busy = False
            self.refresh_controls()
            if ok:
                success(result)
            else:
                self.note.set(result)
                if after_error:
                    after_error(result)

        threading.Thread(target=background, daemon=True).start()
        self.root.after(50, receive)

    def refresh_controls(self):
        for button in self.buttons:
            button.state(["disabled" if self.busy else "!disabled"])
        for editor in (self.material, self.question, self.context, self.output, self.example):
            editor.configure(state="disabled" if self.busy else "normal")
        if self.mode == "analysis":
            self.output.configure(state="disabled")
        if self.busy:
            return
        if self.connection == "connected":
            self.login_button.state(["disabled"])
        else:
            self.usage_button.state(["disabled"])
            self.ask_button.state(["disabled"])
            self.reply_button.state(["disabled"])
            if self.connection == "login_required":
                self.logout_button.state(["disabled"])
        if not self.original:
            self.save_button.state(["disabled"])
            self.copy_button.state(["disabled"])
            self.reply_button.state(["disabled"])
        if not self.listing.selection():
            self.delete_button.state(["disabled"])

    def account(self, action):
        def perform():
            client = self.get_client()
            if action == "login":
                client.login()
            else:
                client.logout()
            return self.local_status()

        def show(state, message=""):
            self.connection = state
            self.account_text.set(CONNECTION.get(state, "Подключение недоступно"))
            self.note.set(message)
            self.refresh_controls()

        def failed(message):
            self.run("Проверяю локальное состояние…", self.local_status,
                     lambda state: show(state, message), lambda status_error: show("", message))

        self.run("Ожидаю вход в браузере…" if action == "login" else "Завершаю подключение…",
                 perform, show, failed)

    def generate(self):
        question = read_text(self.question)
        material = read_text(self.material)
        context = read_text(self.context)
        allow_context = self.allow_context.get()
        mode = self.mode
        if not question and not material:
            self.note.set("Введите своё задание или добавьте материал обсуждения.")
            return
        if mode == "analysis" and not material:
            self.note.set("Для разбора нужен фрагмент обсуждения или ваш пересказ.")
            return
        if len(question) > style.QUESTION_LIMIT or len(material) > style.QUESTION_LIMIT or len(context) > MAX_CONTEXT:
            self.note.set(f"Фрагмент и вопрос могут содержать до {style.QUESTION_LIMIT} символов каждый, "
                          f"личное пояснение — до {MAX_CONTEXT}.")
            return
        current = read_text(self.output)
        if self.original and current != self.original and current != self.last_saved:
            if not messagebox.askyesno("Новый ответ", "Новый ответ заменит вашу несохранённую "
                                       "редакцию. Продолжить?", parent=self.root):
                return

        def ask():
            instructions, data = build_assistant_request(
                mode, question, material, context, style.load_profile(self.profile_path), allow_context
            )
            return self.get_client().generate_suggestion(json.dumps(data, ensure_ascii=False), instructions=instructions)

        def show(answer):
            self.original = answer.strip()
            self.last_saved = ""
            self.output.configure(state="normal")
            write_text(self.output, self.original)
            self.output.edit_reset()
            self.note.set("Разбор готов." if mode == "analysis" else
                          "Ответ готов. Измените его и нажмите «Запомнить мою правку», чтобы сохранить пример.")
            self.refresh_controls()

        self.run("Запрашиваю ответ у ChatGPT…", ask, show)

    def copy(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(read_text(self.output))
        self.note.set("Текст скопирован.")

    def populate(self, profile):
        self.entries = {str(entry["id"]): entry for entry in profile["entries"]}
        self.listing.delete(*self.listing.get_children())
        for key, entry in reversed(list(self.entries.items())):
            kind = "Пример" if entry["kind"] == "example" else "Правка"
            self.listing.insert("", "end", iid=key, values=(kind, " ".join(entry["preferred"].split())))
        self.selected()

    def selected(self, event=None):
        selection = self.listing.selection()
        entry = self.entries.get(selection[0]) if selection else None
        value = ""
        if entry:
            value = entry["preferred"]
            if entry["kind"] == "correction":
                value = "Было\n" + entry["draft"] + "\n\nМой вариант\n" + value
        self.detail.configure(state="normal")
        write_text(self.detail, value)
        self.detail.configure(state="disabled")
        self.delete_button.state(["!disabled" if entry and not self.busy else "disabled"])

    def change_profile(self, work, message, after=None):
        def mutate():
            work()
            return style.load_profile(self.profile_path)

        def loaded(profile):
            self.populate(profile)
            if after:
                after()
            self.note.set(message)

        self.run("Сохраняю изменения профиля…", mutate, loaded)

    def save_example(self):
        value = read_text(self.example)
        self.change_profile(lambda: style.add_example(value, self.profile_path), "Пример сохранён.",
                            lambda: write_text(self.example, ""))

    def save_correction(self):
        if self.mode != "reply" or not self.original:
            return
        value = read_text(self.output)
        if value == self.last_saved and self.last_saved:
            self.note.set("Эта правка уже сохранена.")
            return
        original = self.original
        self.change_profile(lambda: style.add_correction(original, value, self.profile_path),
                            "Правка сохранена и будет учтена в следующем запросе.",
                            lambda: setattr(self, "last_saved", value))

    def delete_entry(self):
        selected = self.listing.selection()
        if not selected:
            return
        entry_id = int(selected[0])
        if messagebox.askyesno("Удалить запись", "Удалить выбранную запись из личного профиля?",
                               parent=self.root):
            self.change_profile(lambda: style.forget(entry_id, self.profile_path), "Запись удалена.")


def main():
    root = tk.Tk()
    AssistantWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
