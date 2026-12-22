"""Foreground progress shared by the inline button and the detailed sheet."""
from android.os import Handler, Looper


class _RunSignal(threading.Event):
    def __init__(self, effort, text, timeout=40):
        super().__init__()
        self.effort = self.actual_effort = effort
        self.started = time.monotonic()
        self.part = ""
        self.items = 0
        self.changes = None
        self.stage(text, timeout)

    def stage(self, text, timeout=40, done=0, total=0):
        self.snapshot = (text.rstrip("…"), time.monotonic() + timeout if timeout else 0, done, total)

    def elapsed(self):
        return max(0, int(time.monotonic() - self.started))

    def expired(self):
        deadline = self.snapshot[1]
        return bool(deadline and time.monotonic() >= deadline)

    def alert(self):
        if self.snapshot[0] in ("Подключаюсь к GPT", "Проверяю вход", "Открываю сессию"):
            return "Не удаётся подключиться к GPT. Проверьте сеть и повторите запрос."
        return "Время ожидания истекло. Попробуйте ещё раз."

    def change_label(self):
        n = self.changes
        if n is None:
            return ""
        if not n:
            return "Без изменений"
        word = "изменений"
        if not 11 <= n % 100 <= 14:
            if n % 10 == 1:
                word = "изменение"
            elif 2 <= n % 10 <= 4:
                word = "изменения"
        return f"{n} {word}"

    def details(self):
        parts = []
        if self.part:
            parts.append(self.part)
        elif self.items:
            parts.append(f"{self.items} сообщ.")
            if self.changes is not None:
                parts.append(self.change_label())
        if self.actual_effort in _REASONING_EFFORTS:
            parts.append(_PICKERS["effort"][2][_REASONING_EFFORTS.index(self.actual_effort)])
        parts.append(f"{self.elapsed()} с")
        return " · ".join(parts)


def _progress_tick(callback):
    Handler(Looper.getMainLooper()).postDelayed(_Runnable(callback), 420)


def _above_last_row(bottom, height, row, dp):
    """Keep the last question visible without scrolling or resizing the conversation."""
    if not row:
        return bottom
    start, end = row
    if end <= bottom - height - dp(6) or start >= bottom or end <= start:
        return bottom
    # Leave the last lines of a tall message readable. In landscape the header
    # and room to tap the actions take priority over lifting the strip.
    space = bottom - height - dp(84)
    if space < dp(32):
        return bottom
    return max(start - dp(6), bottom - min(dp(96), space))


class _ComposerOverlay:
    """Share one anchor for progress and the short-lived actions, including above the IME."""
    def __init__(self, slot):
        self.slot = slot
        self.dp = lambda n: round(slot.density * n)
        dp = self.dp
        self.activity = activity = slot.fragment.getParentActivity()
        self.root = activity.findViewById(AndroidR.id.content)
        if not isinstance(self.root, FrameLayout):
            raise ValueError("Нет контейнера")
        self.bg = bg = Theme.getColor(Theme.key_dialogBackground)
        self.ink = ink = Theme.getColor(Theme.key_dialogTextBlack)
        self.accent = _legible(Theme.getColor(Theme.key_dialogButton), bg, ink)
        self.muted = _legible(Theme.getColor(Theme.key_dialogTextGray3), bg, ink)
        self.bar = LinearLayout(activity)
        self.bar.setClickable(True)
        self.bar.setFocusable(False)
        self.bar.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO)
        self._position = self._last_row = None
        self.bar.setElevation(float(dp(5)))
        surface = GradientDrawable()
        surface.setCornerRadius(float(dp(17)))
        surface.setColor(bg)
        surface.setStroke(max(1, dp(.6)), _mix(bg, ink, .14))
        self.bar.setBackground(surface)

    def mount(self):
        self.bar.setVisibility(View.INVISIBLE)
        self.root.addView(self.bar, FrameLayout.LayoutParams(-1, -2, Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL))

    def last_row(self, bottom):
        # Only geometry of attached views. No message objects or text are needed.
        try:
            feed = self.slot.fragment.getChatListView()
            if not isinstance(feed, View) or not feed.isShown():
                return None
            box, last = Rect(), None
            for i in range(min(feed.getChildCount(), 40)):
                child = feed.getChildAt(i)
                if child.getVisibility() != View.VISIBLE or child.getHeight() <= 0:
                    continue
                child.getDrawingRect(box)
                self.root.offsetDescendantRectToMyCoords(child, box)
                if box.top < bottom and (last is None or box.bottom > last[1]):
                    last = (box.top, box.bottom)
            return last
        except Exception:
            return None

    def anchor(self):
        if self.bar.getParent() != self.root:
            return False
        dp, room = self.dp, self.root.getHeight()
        frame = Rect()
        field = self.slot.field
        field.getDrawingRect(frame)
        self.root.offsetDescendantRectToMyCoords(field, frame)
        top = frame.top
        # A reply/quote can occupy the space immediately above the EditText.
        # Keep the header reachable when the host exposes its enter view.
        composer = self.slot.composer
        if isinstance(composer, View) and composer.isAttachedToWindow():
            composer.getDrawingRect(frame)
            self.root.offsetDescendantRectToMyCoords(composer, frame)
            if 0 < top - frame.top < dp(132):
                top = frame.top
        y = max(0, min(room, top - dp(9)))
        if (y < max(dp(76), self.bar.getHeight() + dp(8)) or not field.isShown()
                or self.slot.icon.getVisibility() != View.VISIBLE):
            self.bar.setVisibility(View.INVISIBLE)
            return False
        lp = self.bar.getLayoutParams()
        width = max(1, min(self.root.getWidth() - dp(24), dp(464)))
        # Re-evaluate only if the editor moved (e.g. keyboard or quote), so that
        # scrolling and progress ticks never move an action under the user's finger.
        position = (room, width, y)
        if self._position != position:
            self._position = position
            self._last_row = self.last_row(y)
        y = _above_last_row(y, self.bar.getHeight() or dp(60), self._last_row, dp)
        margin = max(0, room - y - self.root.getPaddingBottom())
        if lp.width != width or lp.bottomMargin != margin:
            lp.width, lp.bottomMargin = width, margin
            self.bar.setLayoutParams(lp)
        return True

    def unmount(self):
        if self.bar.getParent() == self.root:
            self.root.removeView(self.bar)


class _InlineProgress(_ComposerOverlay):
    def __init__(self, slot, signal, cancel):
        super().__init__(slot)
        self.signal = signal
        dp, activity = self.dp, self.activity
        bg, ink, accent, muted = self.bg, self.ink, self.accent, self.muted
        self.bar.setOrientation(LinearLayout.VERTICAL)
        self.bar.setPadding(dp(14), dp(6), dp(4), dp(6))
        row = LinearLayout(activity)
        row.setGravity(Gravity.CENTER_VERTICAL)
        self.bar.addView(row, LinearLayout.LayoutParams(-1, -2))
        copy = LinearLayout(activity)
        copy.setOrientation(LinearLayout.VERTICAL)
        row.addView(copy, LinearLayout.LayoutParams(0, -2, 1.0))
        def label(size, color):
            v = TextView(activity)
            v.setTextColor(color)
            v.setTextSize(float(size))
            v.setIncludeFontPadding(False)
            v.setMaxLines(2)
            v.setEllipsize(TextUtils.TruncateAt.END)
            copy.addView(v, LinearLayout.LayoutParams(-1, -2))
            return v
        self.title = label(15, ink)
        self.title.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL))
        self.title.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE)
        self.subtitle = label(13, muted)
        self.subtitle.setPadding(0, dp(3), 0, 0)
        self.stop = TextView(activity)
        self.stop.setText("×")
        self.stop.setTextSize(0, float(dp(24)))
        self.stop.setTextColor(accent)
        self.stop.setGravity(Gravity.CENTER)
        self.stop.setContentDescription("Отменить запрос")
        self.stop.setBackground(RippleDrawable(ColorStateList.valueOf(0x22888888), None, None))
        self.stop.setOnClickListener(OnClickListener(lambda _: cancel()))
        row.addView(self.stop, LinearLayout.LayoutParams(dp(48), dp(48)))
        self.line = ProgressBar(activity, None, AndroidR.attr.progressBarStyleHorizontal)
        self.line.setIndeterminate(False)
        self.line.setProgressTintList(ColorStateList.valueOf(accent))
        self.line.setProgressBackgroundTintList(ColorStateList.valueOf(_mix(bg, ink, .14)))
        self.line.setMax(1000)
        lp = LinearLayout.LayoutParams(-1, dp(6))
        lp.setMarginEnd(dp(10))
        self.bar.addView(self.line, lp)
        self.last = (None, None)
        self.mount()

    def update(self):
        if not self.anchor():
            return
        title, _, done, total = self.signal.snapshot
        if title == "Готовлю ответ":
            title = getattr(self.signal, "action_title", title)
        subtitle = self.signal.details()
        if title != self.last[0]:
            self.title.setText(title)
        if subtitle != self.last[1]:
            self.subtitle.setText(subtitle)
        self.last = (title, subtitle)
        self.line.setVisibility(View.VISIBLE if total else View.GONE)
        if total:
            self.line.setProgress(int(min(1, done / total) * 1000))
        self.bar.setVisibility(View.VISIBLE)

    def close(self):
        self.stop.setOnClickListener(None)
        self.unmount()
