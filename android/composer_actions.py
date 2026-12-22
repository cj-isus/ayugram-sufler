"""Short-lived controls above the editor. They never take focus or send a Telegram message."""


def _dismiss_notice(slot):
    notice = getattr(slot, "notice", None)
    if notice is not None:
        notice.close()


class _EditorState:
    """Short-lived Android text, formatting and selection for a reversible insertion."""
    def __init__(self, field, original):
        self.value = original
        if original:
            try:
                from android.text import SpannedString
                self.value = SpannedString(field.getText())
            except Exception:
                pass
        self.end = field.getSelectionEnd()
        self.start = field.getSelectionStart()

    def restore(self, field):
        editable = field.getText()
        editable.replace(0, editable.length(), self.value)
        # Android offsets count UTF-16 code units, including surrogate pairs.
        n = editable.length()
        end = self.end if isinstance(self.end, int) and 0 <= self.end <= n else n
        if isinstance(self.start, int) and 0 <= self.start <= n and self.start != end:
            field.setSelection(self.start, end)
        else:
            field.setSelection(end)


def _action_timeout(activity, seconds):
    duration = int(seconds * 1000)
    try:
        # Android 10+ can request extra reading time for text with controls.
        manager = activity.getSystemService("accessibility")
        return max(duration, int(manager.getRecommendedTimeoutMillis(duration, 2 | 4)))
    except Exception:
        return duration


class _FirstEdit(dynamic_proxy(TextWatcher)):
    """Only observe a change while Undo is visible. Never read or retain typed characters."""
    def __init__(self, notice):
        super().__init__()
        self.notice = notice

    def beforeTextChanged(self, text, start, count, after):
        pass

    def onTextChanged(self, text, start, before, count):
        pass

    def afterTextChanged(self, editable):
        notice = self.notice
        if notice and not notice.closing:
            notice.closing = True
            notice.slot.last_inserted = None
            # Removing a watcher inside the notification can skip Telegram's own watchers.
            notice.slot.field.post(_Runnable(notice.close))


class _ComposerNotice(_ComposerOverlay):
    def __init__(self, slot, label, action, callback, more, pending):
        super().__init__(slot)
        dp = self.dp
        self.closing = False
        self.watcher = None
        self.expiry = None
        self.layout = _LayoutListener(lambda _: self.reposition())
        self.buttons = []
        self.bar.setOrientation(LinearLayout.HORIZONTAL)
        self.bar.setGravity(Gravity.CENTER_VERTICAL)
        self.bar.setPadding(dp(6), dp(1), dp(2), dp(1))
        self.caption = caption = TextView(self.activity)
        self.label = label
        caption.setText(label)
        if label.startswith("Вариант "):
            caption.setContentDescription(label + ". Без нового запроса GPT")
        caption.setTextSize(15.0 if pending else 14.0)
        caption.setTextColor(self.ink if pending else self.muted)
        caption.setMaxLines(2)
        caption.setEllipsize(TextUtils.TruncateAt.END)
        caption.setPaddingRelative(dp(8), dp(5), dp(2), dp(5))
        caption.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE)
        self.bar.addView(caption, LinearLayout.LayoutParams(0, -2, 1.0))
        self.more = self.button("Ещё вариант", more, "Ещё вариант без нового запроса GPT") if more else None
        self.action = self.button(action, callback, "Показать готовый ответ" if pending else None)
        self.button("×", self.close, "Скрыть подсказку", icon=True)
        self.pending = pending
        self.last_width = None

    def button(self, text, callback, description=None, icon=False):
        dp = self.dp
        view = TextView(self.activity)
        view.setText(text)
        if icon:
            view.setTextSize(0, float(dp(23)))
        else:
            view.setTextSize(15.0)
        view.setTextColor(self.muted if icon else self.accent)
        if not icon:
            view.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL))
        if description:
            view.setContentDescription(description)
        view.setGravity(Gravity.CENTER)
        view.setMinimumHeight(dp(48))
        view.setMinimumWidth(dp(48))
        view.setIncludeFontPadding(False)
        if not icon:
            view.setPadding(dp(10), dp(6), dp(10), dp(6))
        view.setFocusable(True)
        mask = GradientDrawable()
        mask.setColor(-1)
        mask.setCornerRadius(float(dp(14)))
        view.setBackground(RippleDrawable(ColorStateList.valueOf(0x22888888), None, mask))

        def tap(_):
            slot = self.slot
            if self.closing or getattr(slot, "notice", None) is not self:
                return
            self.close()
            if not icon and not slot.removed and not slot.quick and not slot.plugin.panel:
                callback()

        view.setOnClickListener(OnClickListener(tap))
        self.buttons.append(view)
        self.bar.addView(view, LinearLayout.LayoutParams(dp(48) if icon else -2, -2))
        return view

    def show(self, seconds):
        self.slot.notice = self
        self.mount()
        self.root.addOnLayoutChangeListener(self.layout)
        if not self.pending:
            self.watcher = _FirstEdit(self)
            self.slot.field.addTextChangedListener(self.watcher)
        if not self.reposition():
            self.close()
            return
        if not self.closing:
            self.expiry = _Runnable(self.close)
            self.bar.postDelayed(self.expiry, _action_timeout(self.activity, seconds))

    def reposition(self):
        if self.closing:
            return
        try:
            if not self.anchor():
                return
            width = self.bar.getLayoutParams().width
            if self.last_width != width:
                self.last_width = width
                self.fit(width)
            self.bar.setVisibility(View.VISIBLE)
            return True
        except Exception:
            self.close()

    def fit(self, width):
        # Preserve readable text and full hit areas when system text is large.
        dp = self.dp
        room = width - dp(56)
        def need(view, text):
            return max(dp(48), int(view.getPaint().measureText(text)) + dp(22))
        required = need(self.action, str(self.action.getText()))
        if self.more:
            short = room - required < need(self.more, "Ещё вариант") + dp(74)
            self.more.setText("Ещё" if short else "Ещё вариант")
            required += need(self.more, str(self.more.getText()))
        tight = room - required < dp(74)
        if not tight:
            label = self.label
            available = room - required - dp(12)
            measure = self.caption.getPaint().measureText
            if label.startswith("Вариант ") and measure("Вариант") > available:
                label = label.removeprefix("Вариант ")
            elif "\n" in label and measure(label.split("\n", 1)[1]) > available:
                self.caption.setContentDescription(self.label)
                label = label.split("\n", 1)[0]
            self.caption.setText(label)
        self.caption.setVisibility(View.GONE if tight else View.VISIBLE)
        for button in (self.more, self.action):
            if button:
                button.setLayoutParams(LinearLayout.LayoutParams(0, -2, 1.0) if tight
                                       else LinearLayout.LayoutParams(-2, -2))

    def close(self):
        if getattr(self.slot, "notice", None) is not self:
            return
        self.closing = True
        self.slot.notice = None
        try:
            if self.expiry:
                self.bar.removeCallbacks(self.expiry)
                self.expiry = None
            for button in self.buttons:
                button.setOnClickListener(None)
            self.root.removeOnLayoutChangeListener(self.layout)
            if self.watcher:
                self.watcher.notice = None
                try:
                    self.slot.field.removeTextChangedListener(self.watcher)
                except Exception:
                    pass  # The host may have already detached its EditText.
                self.watcher = None
        finally:
            self.unmount()


def _show_notice(slot, label, action, callback, *, more=None, pending=False):
    _dismiss_notice(slot)
    seconds = _NOTICE_SECONDS[_setting_index(slot.plugin, "notice")]
    if not seconds and not pending:
        return False
    try:
        notice = _ComposerNotice(slot, label, action, callback, more, pending)
        notice.show(max(25, seconds) if pending else seconds)
        return slot.notice is notice
    except Exception:
        _dismiss_notice(slot)
        return False


def _result_waiting(job, show):
    """Keep the editor and keyboard active if the user started typing meanwhile."""
    def reveal():
        if job.current() and not job.slot.quick:
            show()
    if not _show_notice(job.slot, "Ответ готов", "Показать", reveal, pending=True):
        _quick_bulletin(job.slot, "Ответ готов", "Показать", reveal)


def _after_insert(job, reply, label, undo, redo, *, quick=False):
    slot = job.slot

    def unchanged(expected):
        return job.current() and not slot.quick and str(slot.field.getText()) == expected

    def restore():
        if not unchanged(reply):
            return
        undo()
        if unchanged(job.initial):
            def reapply():
                if unchanged(job.initial):
                    redo()
            _show_notice(slot, "Исходный текст" if job.initial else "Ответ убран", "Повторить", reapply)

    def another():
        if not unchanged(reply) or slot.last_inserted != _digest(reply):
            return
        try:
            next_job = _QuickJob(slot, _history_target(slot.fragment))
            if not next_job.own_draft or next_job.prefs.review:
                return
            next_job.selection.cached_only = True
            _start_quick(slot, next_job)
        except (ValueError, PlanError) as exc:
            BulletinHelper.show_error(str(exc))

    offered = getattr(slot, "offered", None)
    more = another if quick and offered and offered.others and time.monotonic() < offered.expires else None
    action = "Вернуть" if job.initial else "Убрать"
    if not _show_notice(slot, label, action, restore, more=more):
        _quick_bulletin(slot, label, action, restore)
