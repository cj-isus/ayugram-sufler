"""One deliberate tap starts a suggestion, another cancels it. Never call Telegram send."""


def _set_thinking(slot, enabled):
    if getattr(slot, "spinner", None) is not None:
        slot.parent.removeView(slot.spinner)
        slot.spinner = None
    slot.icon.setImageAlpha(0 if enabled else 255)
    slot.icon.setContentDescription("Отменить подбор ответа" if enabled else "Суфлёр")
    if enabled:
        spinner = ProgressBar(slot.fragment.getParentActivity())
        spinner.setClickable(False)
        spinner.setFocusable(False)
        spinner.setVisibility(slot.icon.getVisibility())
        spinner.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO)
        spinner.setIndeterminateTintList(ColorStateList.valueOf(slot.tint))
        params = FrameLayout.LayoutParams(slot.size, slot.size, Gravity.RIGHT | Gravity.BOTTOM)
        original = slot.icon.getLayoutParams()
        params.bottomMargin, params.rightMargin = original.bottomMargin, original.rightMargin
        padding = round(slot.size * .24)
        spinner.setPadding(padding, padding, padding, padding)
        slot.spinner = spinner
        slot.parent.addView(spinner, params)


def _cancel_quick(slot):
    job = getattr(slot, "quick", None)
    if job is None:
        return False
    job.cancelled.set()
    slot.quick = None
    job.dismiss_progress()
    _set_thinking(slot, False)
    return True


def _quick_bulletin(slot, message, title, action):
    try:
        activity = slot.fragment.getParentActivity()
        icon = activity.getResources().getIdentifier("info", "raw", activity.getPackageName())
        if icon:
            BulletinHelper.show_with_button(message, icon, title, action, slot.fragment)
            return
    except Exception:
        pass
    BulletinHelper.show_info(message)


def _quick_target_id(fragment, dialog):
    getter = getattr(fragment, "getReplyMessage", None)
    if not getter:
        return 0
    message = getter()
    if message is None:
        return 0
    if int(message.getDialogId()) != dialog:
        return -1
    return int(message.messageOwner.id) or -1


def _visible_head(fragment, dialog):
    """Compare only routing IDs on screen, without exporting or inspecting new text."""
    newest = 0
    for message in _visible_cells(fragment):
        try:
            if int(message.getDialogId()) == dialog and not message.deleted:
                newest = max(newest, int(message.messageOwner.id))
        except Exception:
            continue
    return newest


def _pending_feedback(plugin):
    """UI thread only. Keep a small window across chats without keeping reply text."""
    now = time.monotonic()
    pending = getattr(plugin, "pending_feedback", {})
    plugin.pending_feedback = {k: v for k, v in pending.items() if 0 <= now - v.created < _FEEDBACK_SECONDS}
    return plugin.pending_feedback


def _clear_recommendations(plugin, key=None):
    pending = _pending_feedback(plugin)
    if key is None:
        pending.clear()
    else:
        pending.pop(key, None)
    slot = getattr(plugin, "composer_slot", None)
    if slot is not None:
        slot.clear_offer(key)


class _QuickJob:
    def __init__(self, slot, target):
        self.slot = slot
        self.target = target
        self.progress = None
        self.user = int(UserConfig.getInstance(target.account).getClientUserId())
        if not self.user:
            raise ValueError("Аккаунт закрыт.")
        self.key = _room_key(self.user, target)
        self.initial = str(slot.field.getText())
        self.own_draft = bool(self.initial and _digest(self.initial) == slot.last_inserted)
        self.prefs = _Preferences(slot.plugin)
        previous = getattr(slot, "offered", None)
        if previous is None and self.prefs.learn_edits:
            previous = _pending_feedback(slot.plugin).get(self.key)
        self.selection = _QuickSelection(_quick_target_id(slot.fragment, target.dialog), previous, self.own_draft)
        self.newest = _visible_head(slot.fragment, target.dialog)
        self.cancelled = _RunSignal(self.prefs.effort, "Проверяю вход", 25)
        self.user_id = self.user
        self.plugin = slot.plugin
        self.preset = _ReplyStyles(self).active
        self.examples = (_read_style(slot.plugin.get_setting("style_v1_" + str(self.user), '{"entries":[]}'))
                         if self.prefs.style else {"entries": []})
        self.count = 0
        self.scan_capped = False

    def current(self):
        slot = self.slot
        try:
            return (not self.cancelled.is_set() and not slot.removed and slot.plugin.loaded
                    and slot.plugin.composer_slot is slot and not slot.plugin.panel
                    and get_last_fragment() == slot.fragment
                    and slot.fragment.getChatActivityEnterView() == slot.composer
                    and slot.composer.getEditField() == slot.field and slot.field.isShown()
                    and slot.field.isEnabled() and not slot.composer.isRecordingAudioVideo()
                    and not slot.composer.isEditingMessage() and _history_target(slot.fragment) == self.target
                    and int(UserConfig.getInstance(self.target.account).getClientUserId()) == self.user
                    and _quick_target_id(slot.fragment, self.target.dialog) == self.selection.reply_mid)
        except Exception:
            return False

    def before_inference(self):
        # Check the chat and sharing flags on the Android UI thread after loading pages.
        ready = threading.Event()
        def verify():
            if self.slot.quick is not self or not self.ready_to_send():
                self.cancelled.set()
            ready.set()
        run_on_ui_thread(verify)
        if not ready.wait(5):
            self.cancelled.set()
        _ap_check_cancelled(self.cancelled)

    def ready_to_send(self):
        return self.current()

    def cancel(self):
        if self.slot.quick is self:
            _cancel_quick(self.slot)

    def dismiss_progress(self):
        if self.progress:
            try:
                self.progress.close()
            except Exception:
                pass
            self.progress = None

    def show_progress(self):
        try:
            self.progress = _InlineProgress(self.slot, self.cancelled, self.cancel)
            # The icon changes immediately. A quick local switch should not flash a full progress bar.
            if not self.selection.cached_only:
                self.progress.update()
        except Exception:
            self.dismiss_progress()
        self.last_notice = -5
        _progress_tick(self.tick)

    def tick(self):
        if self.slot.quick is not self:
            return
        if not self.current():
            self.cancel()
            return
        if self.cancelled.expired():
            self.cancel()
            _quick_bulletin(self.slot, self.cancelled.alert(), "Панель", lambda: self.slot.open(True))
            return
        if self.progress:
            try:
                self.progress.update()
            except Exception:
                self.dismiss_progress()
        elapsed = self.cancelled.elapsed()
        if not self.progress and elapsed - self.last_notice >= 5:
            self.last_notice = elapsed
            _quick_bulletin(self.slot, f"{self.cancelled.snapshot[0]} · {elapsed} с", "Отмена", self.cancel)
        _progress_tick(self.tick)

    def generate(self, loading, generating):
        loading(0, self.prefs.history_limit)
        batch = _load_history(self.target, self.prefs.history_limit, self.prefs.voice, self.cancelled, loading)
        self.newest = max(self.newest, batch.newest)
        self.count = len(batch.entries)
        self.scan_capped = batch.capped
        self.cancelled.items = self.count
        self.before_inference()
        return _quick_result(self.key, batch, self.prefs, self.preset, self.examples,
                             self.cancelled, generating, selection=self.selection)

    def run(self):
        def loading(count, total):
            self.cancelled.stage(f"История · {count} из {total}", 35, count, total)
        def generating(index, total):
            if total > 1:
                self.cancelled.part = f"Часть {index} из {total}"
            self.cancelled.stage("Готовлю ответ", _ap_reply_timeout(self.cancelled))
        try:
            if plan_status() != "connected":
                raise PlanLoginRequired(_AP_SIGNIN)
            result = self.generate(loading, generating)
        except PlanLoginRequired:
            run_on_ui_thread(lambda: self.finish(login=True))
        except PlanError as exc:
            run_on_ui_thread(lambda err=str(exc): self.finish(error=err))
        except Exception:
            run_on_ui_thread(lambda: self.finish(error="Не удалось подобрать ответ. Удерживайте ✦ для настройки."))
        else:
            run_on_ui_thread(lambda: self.finish(result=result))
        finally:
            # The Undo callback only needs reply_mid and the previous editor state.
            self.selection.release_history()

    def finish(self, result=None, error=None, login=False):
        slot = self.slot
        if slot.quick is not self:
            return
        slot.quick = None
        self.dismiss_progress()
        _set_thinking(slot, False)
        if not self.current():
            return
        if login:
            slot.plugin.open_panel({"fragment": slot.fragment}, account_only=True)
            return
        if error:
            _quick_bulletin(slot, error, "Панель", lambda: slot.open(True))
            return
        self.deliver(*result)

    def deliver(self, reply, added, transport):
        slot = self.slot
        if str(slot.field.getText()) != self.initial or self.initial and not self.own_draft:
            _result_waiting(self, lambda: slot.plugin.open_panel({"fragment": slot.fragment}, suggestion=reply))
            return
        if not self.selection.reply_mid and _visible_head(slot.fragment, self.target.dialog) > self.newest:
            def refresh():
                if self.current() and not slot.quick and str(slot.field.getText()) == self.initial:
                    slot.open(False)
            _quick_bulletin(slot, "Появилось новое сообщение", "Обновить", refresh)
            return
        try:
            editable = slot.field.getText()
            original = _EditorState(slot.field, self.initial)
            editable.replace(0, editable.length(), reply)
            if str(editable) != reply:
                original.restore(slot.field)
                slot.plugin.open_panel({"fragment": slot.fragment}, suggestion=reply)
                return
            slot.field.setSelection(editable.length())
            slot.last_inserted = _digest(reply)
        except Exception:
            slot.plugin.open_panel({"fragment": slot.fragment}, suggestion=reply)
            return
        self.register_offer()
        def undo():
            if self.current() and not slot.quick and str(slot.field.getText()) == reply:
                original.restore(slot.field)
                slot.last_inserted = _digest(self.initial) if self.own_draft else None
                # Undo removes the feedback signal. Keep unused alternatives available
                # only to an immediate Redo, with their original absolute expiry.
                if getattr(slot, "offered", None) is self.selection.offered:
                    slot.offered = None
                _clear_recommendations(slot.plugin, self.key)
        label = f"{self.count} сообщ."
        if transport == "cached":
            offer = self.selection.offered
            label = f"Вариант {offer.ordinal} из {offer.total}" if offer else "Без запроса GPT"
        elif self.count < self.prefs.history_limit:
            reason = "Предел поиска" if self.scan_capped else "Конец истории"
            label = f"{self.count} из {self.prefs.history_limit}\n{reason}"
        elif self.cancelled.changes is not None:
            label += " · " + self.cancelled.change_label().lower()
        _after_insert(self, reply, label, undo, lambda: self.deliver(reply, added, transport), quick=True)

    def register_offer(self):
        slot = self.slot
        _clear_recommendations(slot.plugin, self.key)
        slot.offered = self.selection.offered
        if slot.offered and self.prefs.learn_edits:
            pending = _pending_feedback(slot.plugin)
            if len(pending) >= 12:
                pending.pop(next(iter(pending)))
            pending[self.key] = _SentSignal(slot.offered)
        if slot.offered and slot.offered.others and not getattr(slot.offered, "expiry_scheduled", False):
            try:
                delay = max(0, round((slot.offered.expires - time.monotonic()) * 1000))
                run_on_ui_thread(slot.offered.expire, delay)
                slot.offered.expiry_scheduled = True
            except Exception:
                slot.offered.expire()


def _start_quick(slot, job=None):
    try:
        job = job or _QuickJob(slot, _history_target(slot.fragment))
        if slot.quick or not job.current():
            return
        _dismiss_notice(slot)
        slot.quick = job
        _set_thinking(slot, True)
        job.show_progress()
        threading.Thread(target=job.run, name="SuflerReply", daemon=True).start()
    except Exception:
        _cancel_quick(slot)
        slot.plugin.open_panel({"fragment": slot.fragment}, shortcut="detail")


def _forget_dialog(panel, key, back):
    title = "Забыть этот чат?" if key else "Очистить память чатов?"
    ui = panel.page(title, back)
    ui.label(ui.body, "Суфлёр забудет сводку, стиль и учтённые правки в этом чате." if key else
             "Суфлёр забудет сводки, стиль и учтённые правки во всех чатах на этом устройстве.",
             size=16, top=12)
    ui.label(ui.body, "Переписка, вход в ChatGPT и ваши сохранённые стили останутся.", color=ui.muted, top=10)
    def confirm():
        def done(_):
            _clear_recommendations(panel.plugin, key)
            back()
            BulletinHelper.show_info("Память очищена")
        panel.run("Очищаю память…", lambda _: _memory_forget(key), done, back)
    ui.button(ui.body, "Отмена", back, subtle=True, top=8)
    ui.action("Забыть чат" if key else "Очистить память", confirm)


def _memory_page(panel):
    if not panel.current():
        panel.close()
        return
    try:
        key = _room_key(panel.user_id, _history_target(panel.fragment))
    except ValueError as exc:
        panel.error(str(exc))
        return
    def read(_):
        try:
            return _memory_read(key)
        except PlanError:
            return None
    def show(value):
        ui = panel.page("Память чата", panel.chat_options)
        if value is None:
            ui.label(ui.body, "Сохранённые данные повреждены. Их можно сбросить.", top=12)
        elif not value:
            ui.label(ui.body, "Сводка появится после быстрого ответа по нажатию ✦." if panel.prefs.memory else
                     "Запоминание диалогов выключено в настройках Суфлёра.", size=16, top=12)
        else:
            count = len(value["seen"])
            ui.label(ui.body, f"В контексте · {count}   Новых · {value.get('added', 0)}", top=8, color=ui.link)
            selection = value.get("selection")
            if selection:
                ui.label(ui.body, "Последний ответ", bold=True, top=16)
                note = ("Следующий вариант из того же ответа GPT." if selection.get("local") else
                        f"Подходящих вариантов · {selection.get('eligible', 1)}")
                edits = selection.get("edits", [])
                if edits:
                    switched = sum(item.get("source") == "choice" for item in edits)
                    counts = (("Правок", len(edits) - switched), ("Выборов", switched))
                    note += "\n" + "   ".join(f"{label} · {n}" for label, n in counts if n)
                if selection.get("trained"):
                    note += "\nПрименены предпочтения по вашим примерам."
                ui.label(ui.body, note, top=5)
            if value.get("style"):
                ui.label(ui.body, "Как вы пишете здесь", bold=True, top=16)
                ui.label(ui.body, value["style"], top=5)
            ui.label(ui.body, "Сводка разговора", bold=True, top=16)
            ui.label(ui.body, value.get("memo", ""), top=5)
        ui.label(ui.body, "Хранится на телефоне до 30 дней без новых запросов. "
                 "После разрыва связи со следующим запросом передаётся сводка.", top=14, size=14, color=ui.muted)
        if value is None or value:
            ui.row_action("Забыть этот чат", lambda: _forget_dialog(panel, key, panel.chat_options), destructive=True)
        ui.action("Готово", panel.chat_options)
    panel.run("Читаю с телефона…", read, show, panel.chat_options)


def _session_probe(panel, back):
    """Run the actual delta and encrypted storage path with an isolated fictional example."""
    first = ("Перенесём показ макета на четверг, на 15:00?", "да, в четверг в три удобно")
    followup = "Напомни, на какой день и время мы договорились?"
    def run(cancelled):
        key = _digest("probe/" + secrets.token_hex(24))
        target = _HistoryTarget(-1, 0, 0, "example")
        # Always use generic preferences. No real chat, user style or settings are read.
        class Defaults:
            @staticmethod
            def get_setting(name, default):
                return default
        prefs = _Preferences(Defaults())
        prefs.rank = prefs.learn_edits = False
        rows = {}
        def turn(contents):
            for text in contents:
                mid = len(rows) + 1
                rows[mid] = _HistoryEntry(mid, 1 if mid == 2 else 2, mid == 2, text, False)
            batch = _HistoryBatch(target, rows.copy(), len(rows), len(rows), 0, True, requested=100)
            return _quick_result(key, batch, prefs, {}, {"entries": []}, cancelled, lambda *_: None)
        try:
            _, n1, mode = turn(first)
            _ap_check_cancelled(cancelled)
            panel.status(cancelled, "Проверяю продолжение…")
            answer, n2, final = turn((followup,))
            return answer, n1, n2, mode, final
        finally:
            _memory_forget(key)
    def show(result):
        answer, n1, n2, mode, final = result
        ui = panel.page("Проверка сессии", back)
        live = final == "continued"
        ui.label(ui.body, "Тот же диалог GPT" if live else "Продолжение по сводке", bold=True,
                 color=ui.link, size=16, top=10)
        ui.label(ui.body, f"Первый запрос · {n1} реплики. Второй · {n2} новая.", top=8, color=ui.muted)
        ui.label(ui.body, "В начале договорились о четверге в 15:00.", top=14)
        ui.label(ui.body, followup, top=10, color=ui.muted)
        ui.label(ui.body, answer, bold=True, top=8, size=17)
        ui.label(ui.body, "Тестовая сессия удалена.", top=12, color=ui.muted, size=14)
        ui.action("Готово", back)
    panel.run("Проверяю первую реплику…", run, show, back)
