# Android views for the single, bottom-aligned panel. Included in sufler.plugin.
from android import R as AndroidR
from android.animation import ValueAnimator
from android.app import Dialog
from android.content import DialogInterface
from android.content.res import ColorStateList
from android.graphics import Rect, Typeface
from android.graphics.drawable import ColorDrawable, GradientDrawable, RippleDrawable
from android.os import Build
from android.text import InputType, TextUtils, TextWatcher
from android.view import Gravity, KeyEvent, MotionEvent, View, WindowManager
from android.view.inputmethod import EditorInfo
from android.widget import (EditText, FrameLayout, HorizontalScrollView, ImageView, LinearLayout,
                            ProgressBar, ScrollView, SeekBar, Switch, TextView)
from android_utils import OnClickListener
from java import dynamic_proxy
from java.lang import Runnable
from org.telegram.ui.ActionBar import Theme


def _mix(background, foreground, fraction):
    """Android ColorInt is a signed ARGB integer."""
    color = -16777216
    for bit in (16, 8, 0):
        a = (background >> bit) & 255
        b = (foreground >> bit) & 255
        color += round(a + (b - a) * fraction) << bit
    return color


def _luminance(color):
    def linear(channel):
        c = channel / 255
        return c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4

    return sum(weight * linear((color >> bit) & 255)
               for weight, bit in ((.2126, 16), (.7152, 8), (.0722, 0)))


def _legible(color, background, ink, minimum=4.5):
    """Respect custom themes while keeping small text readable."""
    page = _luminance(background) + .05
    for step in range(11):
        candidate = _mix(color, ink, step / 10)
        value = _luminance(candidate) + .05
        if max(page, value) / min(page, value) >= minimum:
            return candidate
    return ink


class _Runnable(dynamic_proxy(Runnable)):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def run(self):
        self.fn()


class _TextChange(dynamic_proxy(TextWatcher)):
    def __init__(self, changed):
        super().__init__()
        self.changed = changed

    def beforeTextChanged(self, text, start, count, after):
        pass

    def onTextChanged(self, text, start, before, count):
        pass

    def afterTextChanged(self, editable):
        self.changed(str(editable))


class _LayoutListener(dynamic_proxy(View.OnLayoutChangeListener)):
    def __init__(self, callback):
        super().__init__()
        self.callback = callback

    def onLayoutChange(self, view, left, top, right, bottom, old_left, old_top, old_right, old_bottom):
        if right - left != old_right - old_left or bottom - top != old_bottom - old_top:
            self.callback(view)


class _ScrollListener(dynamic_proxy(View.OnScrollChangeListener)):
    def __init__(self, changed):
        super().__init__()
        self.changed = changed

    def onScrollChange(self, view, x, y, old_x, old_y):
        self.changed(y)


class _PageSeek(dynamic_proxy(SeekBar.OnSeekBarChangeListener)):
    def __init__(self, preview, move):
        super().__init__()
        self.preview = preview
        self.move = move
        self.tracking = False

    def onStartTrackingTouch(self, bar):
        self.tracking = True

    def onProgressChanged(self, bar, progress, from_user):
        if from_user:
            self.preview(progress)
            if not self.tracking:
                self.move(progress)

    def onStopTrackingTouch(self, bar):
        self.tracking = False
        self.move(bar.getProgress())


class _DismissListener(dynamic_proxy(DialogInterface.OnDismissListener)):
    def __init__(self, release):
        super().__init__()
        self.release = release

    def onDismiss(self, dialog):
        self.release()


class _BackListener(dynamic_proxy(DialogInterface.OnKeyListener)):
    def __init__(self, back):
        super().__init__()
        self.back = back

    def onKey(self, dialog, code, event):
        if code != KeyEvent.KEYCODE_BACK:
            return False
        if event.getAction() == KeyEvent.ACTION_UP and not event.isCanceled():
            self.back()
        return True


class _InsetsListener(dynamic_proxy(View.OnApplyWindowInsetsListener)):
    def __init__(self, sheet):
        super().__init__()
        self.sheet = sheet

    def onApplyWindowInsets(self, view, insets):
        # The default Android dialog insets work on older releases.
        from android.view import WindowInsets
        safe = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout())
        ime = insets.getInsets(WindowInsets.Type.ime()).bottom
        view.setPadding(safe.left, safe.top, safe.right, ime)
        self.sheet.surface.setPadding(0, 0, 0, 0 if ime else safe.bottom)
        self.sheet.fit_footer(view.getHeight() - safe.top - max(ime, safe.bottom))
        return insets


class _GripListener(dynamic_proxy(View.OnTouchListener)):
    def __init__(self, surface, close):
        super().__init__()
        self.surface = surface
        self.close = close
        self.start = 0

    def onTouch(self, view, event):
        action = event.getActionMasked()
        if action == MotionEvent.ACTION_DOWN:
            self.surface.animate().cancel()
            self.surface.setAlpha(1.0)
            self.start = event.getRawY() - self.surface.getTranslationY()
        elif action == MotionEvent.ACTION_MOVE:
            self.surface.setTranslationY(max(0.0, event.getRawY() - self.start))
        elif action in (MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL):
            if action == MotionEvent.ACTION_UP and self.surface.getTranslationY() > self.surface.getHeight() * .22:
                self.close()
            else:
                self.surface.animate().translationY(0.0).setDuration(150).start()
        return True


class _Sheet:
    """One Android window across compose, review, progress, result and settings."""
    def __init__(self, activity, on_close, on_back):
        self.activity = activity
        self.close = on_close
        self.back = on_back
        self.revision = 0
        self.fields = {}
        self.listeners = []
        self.watchers = []
        self.action_groups = []
        self.sliders = []
        self.density = activity.getResources().getDisplayMetrics().density
        self.background = Theme.getColor(Theme.key_dialogBackground)
        self.ink = Theme.getColor(Theme.key_dialogTextBlack)
        self.muted = _legible(Theme.getColor(Theme.key_dialogTextGray3), self.background, self.ink)
        self.soft = _mix(self.background, self.ink, .065)
        self.accent = _legible(Theme.getColor(Theme.key_dialogButton), self.background, self.ink, 3.0)
        self.link = _legible(self.accent, self.background, self.ink)
        self.tint = _mix(self.background, self.accent, .11)
        self.danger = _legible(-2531061, self.background, self.ink)
        self.primary = _legible(self.accent, -1, -16777216, 4.5)
        self.on_accent = -1
        self.dialog = Dialog(activity, AndroidR.style.Theme_Material_Light_NoActionBar)
        window = self.dialog.getWindow()
        window.setBackgroundDrawable(ColorDrawable(0))
        window.addFlags(WindowManager.LayoutParams.FLAG_DIM_BEHIND)
        window.setDimAmount(.30)
        window.setWindowAnimations(0)
        window.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE |
                                WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_HIDDEN)
        self.root = FrameLayout(activity)
        self.root.setOnClickListener(OnClickListener(lambda _: self.close()))
        self.surface = self.column()
        self.surface.setClickable(True)
        self.surface.setFocusableInTouchMode(True)
        background = self.shape(self.background, 0)
        background.setCornerRadii([float(self.dp(23))] * 4 + [0.0] * 4)
        self.surface.setBackground(background)
        self.surface.setClipToOutline(True)
        params = FrameLayout.LayoutParams(-1, -2, Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL)
        self.root.addView(self.surface, params)
        self.width_listener = _LayoutListener(self.resize)
        self.root.addOnLayoutChangeListener(self.width_listener)
        if Build.VERSION.SDK_INT >= 30:
            window.setDecorFitsSystemWindows(False)
            self.root.setOnApplyWindowInsetsListener(_InsetsListener(self))
        window.setNavigationBarColor(self.background)
        window.setStatusBarColor(0)
        if _luminance(self.background) > .5 and Build.VERSION.SDK_INT >= 26:
            decor = window.getDecorView()
            decor.setSystemUiVisibility(decor.getSystemUiVisibility() | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR)
        self.grip = grip = FrameLayout(activity)
        line = View(activity)
        line.setBackground(self.shape(_mix(self.background, self.ink, .20), 2))
        grip.addView(line, FrameLayout.LayoutParams(self.dp(36), self.dp(4), Gravity.CENTER))
        grip.setOnTouchListener(_GripListener(self.surface, on_close))
        self.surface.addView(grip, LinearLayout.LayoutParams(-1, self.dp(18)))
        self.scroll = ScrollView(activity)
        self.scroll.setVerticalScrollBarEnabled(False)
        self.scroll_listener = _LayoutListener(self.reveal_editor)
        self.scroll.addOnLayoutChangeListener(self.scroll_listener)
        self.scroll.setOverScrollMode(View.OVER_SCROLL_IF_CONTENT_SCROLLS)
        self.content = self.column()
        self.body = self.add(self.content, self.column())
        self.pad(self.body, 16, 0, 16, 8)
        self.scroll.addView(self.content)
        self.surface.addView(self.scroll, LinearLayout.LayoutParams(-1, -2, 1.0))
        self.footer = self.column()
        self.pad(self.footer, 16, 4, 16, 12)
        self.surface.addView(self.footer, LinearLayout.LayoutParams(-1, -2))
        self.dialog.setContentView(self.root)
        window.setLayout(-1, -1)
        self.dialog.setOnDismissListener(_DismissListener(on_close))
        self.dialog.setOnKeyListener(_BackListener(on_back))
        self.dialog.setCancelable(True)

    def dp(self, value):
        return round(value * self.density)

    def resize(self, root):
        params = self.surface.getLayoutParams()
        available = root.getWidth() - root.getPaddingLeft() - root.getPaddingRight()
        width = self.dp(540) if available > self.dp(540) else -1
        if params.width != width:
            params.width = width
            self.surface.setLayoutParams(params)
        self.fit_footer(root.getHeight() - root.getPaddingTop() - root.getPaddingBottom()
                        - self.surface.getPaddingBottom())

    def fit_footer(self, room):
        # A landscape keyboard can leave less than 100 dp for the entire dialog.
        # Let the action scroll with the editor instead of covering the caret.
        if room <= 0:
            return
        compact = room < self.dp(210)
        parent = self.content if compact else self.surface
        if self.footer.getParent() != parent:
            self.footer.getParent().removeView(self.footer)
            self.add(parent, self.footer)
        self.scroll.setVerticalScrollBarEnabled(compact)

    def reveal_editor(self, scroll):
        focus = scroll.findFocus()
        if focus is None or focus not in self.fields.values():
            return
        def reveal():
            if not focus.isFocused() or not focus.isAttachedToWindow():
                return
            room = scroll.getHeight() - self.dp(12)
            if focus.getHeight() <= room:
                focus.requestRectangleOnScreen(Rect(0, 0, focus.getWidth(), focus.getHeight()), True)
            else:
                focus.bringPointIntoView(max(0, focus.getSelectionEnd()))
        scroll.post(_Runnable(reveal))

    def shape(self, color, radius):
        shape = GradientDrawable()
        shape.setColor(color)
        shape.setCornerRadius(float(self.dp(radius)))
        return shape

    def pad(self, view, left, top, right, bottom):
        view.setPaddingRelative(*[self.dp(n) for n in (left, top, right, bottom)])

    def add(self, parent, view, *, width=-1, height=-2, top=0, start=0, weight=0.0):
        params = LinearLayout.LayoutParams(width, height, float(weight))
        params.topMargin = self.dp(top)
        params.setMarginStart(self.dp(start))
        parent.addView(view, params)
        return view

    def column(self):
        layout = LinearLayout(self.activity)
        layout.setOrientation(LinearLayout.VERTICAL)
        return layout

    def row(self, parent, **options):
        layout = LinearLayout(self.activity)
        layout.setOrientation(LinearLayout.HORIZONTAL)
        layout.setGravity(Gravity.CENTER_VERTICAL)
        return self.add(parent, layout, **options)

    def quote(self, title, text, *, full):
        row = self.row(self.body, top=14)
        self.pad(row, 0, 0, 4, 0)
        row.setBackground(self.shape(self.tint, 12))
        line = View(self.activity)
        line.setBackground(self.shape(self.accent, 2))
        self.add(row, line, width=self.dp(3), height=-1)
        block = self.add(row, self.column(), width=0, weight=1)
        self.pad(block, 12, 10, 4, 10)
        self.label(block, title, size=13, bold=True, color=self.link)
        preview = self.label(block, text, size=15, top=4)
        if not full:
            preview.setMaxLines(3)
            preview.setEllipsize(TextUtils.TruncateAt.END)
        return row

    def label(self, parent, text, *, size=15, color=None, bold=False, **options):
        label = TextView(self.activity)
        label.setText(str(text))
        label.setTextSize(float(size))
        label.setTextColor(self.ink if color is None else color)
        label.setIncludeFontPadding(False)
        label.setGravity(Gravity.START | Gravity.CENTER_VERTICAL)
        if bold:
            label.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL))
        return self.add(parent, label, **options)

    def bind(self, view, action, color=0, radius=12):
        revision = self.revision
        def click(_):
            if self.revision == revision and self.dialog.isShowing():
                action()
        ripple = ColorStateList.valueOf((self.ink & 0x00ffffff) | 0x20000000)
        view.setBackground(RippleDrawable(ripple, self.shape(color, radius), self.shape(-1, radius)))
        view.setOnClickListener(OnClickListener(click))
        view.setFocusable(True)
        self.listeners.append(view)
        return view

    def icon(self, parent, kind, description, action, *, accent=False):
        names = {
            "close": ("msg_close", "×"), "back": ("msg_arrow_back", "←"),
            "more": ("ic_ab_other", "⋯"), "copy": ("msg_copy", "⧉"),
            "edit": ("msg_edit", "✎"),
        }
        name, fallback = names[kind]
        resources = self.activity.getResources()
        icon_id = resources.getIdentifier(name, "drawable", self.activity.getPackageName())
        tint = self.link if accent else self.muted
        if icon_id:
            view = ImageView(self.activity)
            view.setImageResource(icon_id)
            view.setColorFilter(tint)
            view.setScaleType(ImageView.ScaleType.FIT_CENTER)
            self.pad(view, 12, 12, 12, 12)
            self.add(parent, view, width=self.dp(48), height=self.dp(48))
        else:
            view = self.label(parent, fallback, size=23, color=tint,
                              width=self.dp(48), height=self.dp(48))
            view.setTextSize(0, float(self.dp(23)))
            view.setGravity(Gravity.CENTER)
        view.setContentDescription(description)
        return self.bind(view, action, radius=24)

    def button(self, parent, text, action, *, primary=False, subtle=False, color=None, **options):
        fg = self.on_accent if primary else self.link
        bg = self.primary if primary else (0 if subtle else self.tint)
        button = self.label(parent, text, size=16 if primary else 14, color=fg if color is None else color,
                            bold=True, **options)
        button.setGravity(Gravity.CENTER)
        button.setMinHeight(self.dp(50 if primary else 48))
        self.pad(button, 8, 9, 8, 9)
        return self.bind(button, action, bg, 15)

    def action(self, text, fn, *, copy=None):
        self.footer.setVisibility(View.VISIBLE)
        if copy:
            row = self.row(self.footer)
            self.icon(row, "copy", "Скопировать ответ", copy, accent=True)
            return self.button(row, text, fn, primary=True, width=0, weight=1, start=6)
        return self.button(self.footer, text, fn, primary=True)

    def jump_action(self, anchor, title):
        """Only pin navigation for long results. Never hide the last reply under it."""
        revision = self.revision
        at_replies = False
        threshold = 0
        def jump():
            target = 0 if at_replies else max(0, anchor.getTop() - self.dp(12))
            self.scroll.smoothScrollTo(0, target)
        button = self.action(title, jump)
        def changed(y):
            nonlocal at_replies
            reached = y >= threshold
            if self.revision == revision and at_replies != reached:
                at_replies = reached
                button.setText("К началу разбора" if reached else title)
        def measure(_):
            nonlocal threshold
            if self.revision != revision or not self.scroll.getHeight():
                return
            pinned = self.footer.getParent() == self.surface
            height = self.scroll.getHeight()
            room = height + (self.footer.getHeight() if self.footer.getVisibility() == View.VISIBLE and pinned else 0)
            overflow = pinned and self.body.getHeight() > room + self.dp(2)
            self.footer.setVisibility(View.VISIBLE if overflow else View.GONE)
            threshold = max(1, min(anchor.getTop() - self.dp(16), self.body.getHeight() - height - self.dp(8)))
            changed(self.scroll.getScrollY())
        listener = _LayoutListener(measure)
        for view in (self.scroll, self.body):
            view.addOnLayoutChangeListener(listener)
            self.action_groups.append((view, listener))
        self.scroll.setOnScrollChangeListener(_ScrollListener(changed))
        self.body.post(_Runnable(lambda: measure(None)))

    def divider(self):
        line = View(self.activity)
        line.setBackgroundColor(_mix(self.background, self.ink, .115))
        self.add(self.body, line, height=max(1, self.dp(.5)), top=4)

    def tabs(self, items, selected, change):
        track = self.add(self.body, HorizontalScrollView(self.activity), top=2)
        track.setFillViewport(True)
        track.setHorizontalScrollBarEnabled(False)
        tabs = LinearLayout(self.activity)
        tabs.setGravity(Gravity.CENTER_VERTICAL)
        track.addView(tabs)
        config = self.activity.getResources().getConfiguration()
        available = self.dp(min(540, config.screenWidthDp) - 32)
        size = 14 if config.screenWidthDp < 360 and config.fontScale > 1.5 else 15
        for key, title in items.items():
            active = key == selected
            group = self.add(tabs, self.column(), width=-2, weight=1)
            group.setGravity(Gravity.CENTER_HORIZONTAL)
            tab = self.label(group, title, size=size, bold=True, width=-2, color=self.link if active else self.muted)
            tab.setMinHeight(self.dp(45))
            tab.setGravity(Gravity.CENTER)
            room = (available / len(items) - tab.getPaint().measureText(title)) / (2 * self.density)
            padding = min(10, max(1, int(room)))
            self.pad(tab, padding, 8, padding, 8)
            tab.setSingleLine(True)
            tab.setSelected(active)
            group.setSelected(active)
            self.bind(group, lambda m=key: change(m), radius=10)
            underline = View(self.activity)
            underline.setBackground(self.shape(self.accent if active else 0, 2))
            self.add(group, underline, width=round(tab.getPaint().measureText(title)) + self.dp(8), height=self.dp(3))
            if active:
                track.post(_Runnable(lambda v=group: track.scrollTo(max(0, v.getRight() - track.getWidth()), 0)))
        line = View(self.activity)
        line.setBackgroundColor(_mix(self.background, self.ink, .10))
        self.add(self.body, line, height=max(1, self.dp(.5)))

    def actions(self, items, *, subtle=False):
        """Fit each action as a whole; larger fonts can use another row."""
        group = self.add(self.body, self.column(), top=5 if subtle else 10)
        gap = 0 if subtle else self.dp(6)
        buttons = []
        for label, fn in items:
            button = self.button(group, label, fn, subtle=subtle)
            button.measure(0, 0)
            buttons.append((button, button.getMeasuredWidth() + self.dp(2)))
        last_width = 0
        def layout(container):
            nonlocal last_width
            available = container.getWidth()
            if available <= 0 or available == last_width:
                return
            last_width = available
            container.removeAllViews()
            used = 0
            for button, minimum in buttons:
                if button.getParent() is not None:
                    button.getParent().removeView(button)
                if not used or used + gap + minimum > available:
                    row = self.row(container, top=4 if used else 0)
                    used = 0
                spacing = gap if used else 0
                params = LinearLayout.LayoutParams(min(minimum, available), -2, 1.0)
                params.setMarginStart(spacing)
                row.addView(button, params)
                used += spacing + minimum
        listener = _LayoutListener(layout)
        group.addOnLayoutChangeListener(listener)
        self.action_groups.append((group, listener))
        # Set the initial row before the enter animation where possible.
        if self.body.getWidth() > 0:
            group.post(_Runnable(lambda: layout(group)))

    def input(self, name, value, hint, *, minimum=2, maximum=6, top=10):
        edit = EditText(self.activity)
        edit.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE |
                          InputType.TYPE_TEXT_FLAG_CAP_SENTENCES)
        edit.setImeOptions(EditorInfo.IME_FLAG_NO_EXTRACT_UI | EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING)
        edit.setGravity(Gravity.TOP | Gravity.START)
        edit.setTextColor(self.ink)
        edit.setHintTextColor(_legible(self.muted, self.soft, self.ink))
        edit.setTextSize(16.0)
        edit.setText(value)
        edit.setHint(hint)
        edit.setContentDescription(hint)
        if Build.VERSION.SDK_INT >= 29:
            cursor = self.shape(self.accent, 1)
            cursor.setSize(self.dp(2), self.dp(20))
            edit.setTextCursorDrawable(cursor)
        edit.setBackground(self.shape(self.soft, 15))
        edit.setMinLines(minimum)
        edit.setMaxLines(maximum)
        edit.setMinHeight(self.dp(50))
        edit.setVerticalScrollBarEnabled(True)
        self.pad(edit, 14, 12, 14, 12)
        self.fields[name] = self.add(self.body, edit, top=top)
        return edit

    def watch(self, edit, changed):
        watcher = _TextChange(changed)
        edit.addTextChangedListener(watcher)
        self.watchers.append((edit, watcher))

    def read(self, name, default=""):
        field = self.fields.get(name)
        return str(field.getText()) if field is not None else default

    def leading_icon(self, row, kind, color):
        fallback = {"recent": "◷", "select": "✓", "edit": "✎", "add": "＋", "clear": "×", "settings": "⚙", "discussion": "☷"}
        resources = self.activity.getResources()
        icon_id = resources.getIdentifier("msg_" + kind, "drawable", self.activity.getPackageName())
        if icon_id:
            icon = ImageView(self.activity)
            icon.setImageResource(icon_id)
            icon.setScaleType(ImageView.ScaleType.FIT_CENTER)
            icon.setColorFilter(color)
            self.add(row, icon, width=self.dp(24), height=self.dp(24))
        else:
            icon = self.label(row, fallback[kind], size=20, color=color, width=self.dp(24), height=self.dp(24))
            icon.setTextSize(0, float(self.dp(19)))
            icon.setGravity(Gravity.CENTER)
        icon.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO)

    def option(self, title, value, action):
        config = self.activity.getResources().getConfiguration()
        if config.fontScale > 1.3 or config.screenWidthDp < 340:
            self.row_action(title, action, value)
            return
        row = self.row(self.body, top=2)
        row.setMinimumHeight(self.dp(50))
        self.pad(row, 10, 8, 10, 8)
        self.label(row, title, size=15, width=0, weight=.44)
        text = self.label(row, value, size=15, color=self.link, width=0, weight=.56, start=6)
        text.setGravity(Gravity.END | Gravity.CENTER_VERTICAL)
        arrow = self.label(row, "›", size=21, color=self.muted, width=-2, start=8)
        arrow.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO)
        self.bind(row, action)

    def row_action(self, title, action, detail="", *, destructive=False, filled=False, icon=None, preview=False,
                   immediate=False):
        row = self.row(self.body, top=8 if filled else 2)
        row.setMinimumHeight(self.dp(52))
        padding = 8 if immediate else 11
        self.pad(row, 12, padding, 12, padding)
        if icon:
            self.leading_icon(row, icon, self.link if filled or immediate else self.muted)
        block = self.add(row, self.column(), width=0, weight=1, start=14 if icon else 0)
        self.label(block, title, size=16, color=self.danger if destructive else self.ink, bold=bool(filled and icon))
        if detail:
            subtitle = self.label(block, detail, size=14, color=self.muted, top=3)
            if preview:
                subtitle.setMaxLines(2)
                subtitle.setEllipsize(TextUtils.TruncateAt.END)
        if not immediate:
            chevron = self.label(row, "›", size=21, color=self.link if filled else self.muted, width=-2, start=10)
            chevron.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO)
        self.bind(row, action, self.tint if filled else 0)

    def switch(self, title, checked, on_change, detail="", *, off_detail=None):
        row = self.row(self.body, top=4)
        row.setMinimumHeight(self.dp(52))
        self.pad(row, 12, 10, 10, 10)
        block = self.add(row, self.column(), width=0, weight=1)
        self.label(block, title, size=16)
        subtitle = self.label(block, detail, size=14, color=self.muted, top=4) if detail else None
        control = Switch(self.activity)
        control.setClickable(False)
        control.setFocusable(False)
        control.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO)
        self.add(row, control, width=-2, start=12)
        def display(enabled):
            control.setChecked(enabled)
            if off_detail is not None and subtitle is not None:
                subtitle.setText(detail if enabled else off_detail)
            control.setThumbTintList(ColorStateList.valueOf(self.accent if enabled else self.muted))
            track = _mix(self.background, self.accent if enabled else self.ink, .36 if enabled else .16)
            control.setTrackTintList(ColorStateList.valueOf(track))
            row.setContentDescription(title + (". Включено" if enabled else ". Выключено"))
        def toggle():
            enabled = not control.isChecked()
            on_change(enabled)
            display(enabled)
        display(checked)
        self.bind(row, toggle)

    def selection(self, row, key, chosen, update):
        check = self.label(row, "", size=15, width=self.dp(24), height=self.dp(24), start=10, bold=True)
        check.setGravity(Gravity.CENTER)
        check.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO)
        def paint():
            active = key in chosen
            check.setText("✓" if active else "")
            check.setTextColor(self.on_accent)
            indicator = self.shape(self.primary if active else 0, 12)
            if not active:
                indicator.setStroke(self.dp(2), self.muted)
            check.setBackground(indicator)
            row.setSelected(active)
        def toggle():
            chosen.symmetric_difference_update({key})
            paint()
            update()
        self.bind(row, toggle, self.soft)
        paint()
        return paint

    def history_position(self, page, pages, total, move):
        """Scrub across a long selection without rendering every intermediate page."""
        revision = self.revision
        caption = self.label(self.body, "", color=self.link, bold=True, size=14, top=8)
        def display(position):
            end = total - (pages - 1 - position) * _HISTORY_PAGE
            caption.setText(f"{max(1, end - _HISTORY_PAGE + 1)}–{end} из {total}")
        def chosen(position):
            target = pages - 1 - position
            if target != page and revision == self.revision:
                move(target)
        display(pages - page - 1)
        if pages > 3:
            bar = SeekBar(self.activity)
            bar.setMax(pages - 1)
            bar.setProgress(pages - page - 1)
            bar.setContentDescription("Положение в истории")
            bar.setThumbTintList(ColorStateList.valueOf(self.accent))
            bar.setProgressTintList(ColorStateList.valueOf(self.accent))
            bar.setProgressBackgroundTintList(ColorStateList.valueOf(self.muted))
            bar.setOnSeekBarChangeListener(_PageSeek(display, chosen))
            self.sliders.append(self.add(self.body, bar, height=self.dp(44)))

    def clear_actions(self):
        # A Java widget holding a Python callback that captures its panel can keep
        # the previous Activity alive after switching chats or unloading the plugin.
        for view in self.listeners:
            view.setOnClickListener(None)
        self.listeners.clear()
        for edit, watcher in self.watchers:
            edit.removeTextChangedListener(watcher)
        self.watchers.clear()
        for group, listener in self.action_groups:
            group.removeOnLayoutChangeListener(listener)
        self.action_groups.clear()
        for slider in self.sliders:
            slider.setOnSeekBarChangeListener(None)
        self.sliders.clear()
        self.scroll.setOnScrollChangeListener(None)
        self.fields.clear()

    def begin(self, title, *, back=None, settings=None, copy=None):
        self.revision += 1
        self.clear_actions()
        if self.dialog.isShowing() and self.dialog.getCurrentFocus() is not None:
            self.activity.getSystemService("input_method").hideSoftInputFromWindow(self.root.getWindowToken(), 0)
        self.surface.requestFocus()
        self.body.removeAllViews()
        self.footer.removeAllViews()
        self.footer.setVisibility(View.GONE)
        self.scroll.scrollTo(0, 0)
        header = self.row(self.body)
        if back:
            self.icon(header, "back", "Назад", back)
        self.label(header, title, size=20, bold=True, width=0, weight=1, start=0 if back else 4)
        if settings:
            self.icon(header, "more", "Параметры чата", settings)
        if copy:
            self.icon(header, "copy", "Скопировать ответ", copy, accent=True)
        self.icon(header, "close", "Закрыть", self.close)

    def present(self):
        if not self.dialog.isShowing():
            self.dialog.show()
            self.root.requestApplyInsets()
            if Build.VERSION.SDK_INT >= 26 and ValueAnimator.areAnimatorsEnabled():
                self.surface.setTranslationY(float(self.dp(30)))
                self.surface.setAlpha(.5)
                self.surface.animate().translationY(0.0).alpha(1.0).setDuration(165).start()

    def dismiss(self):
        self.revision += 1
        self.surface.animate().cancel()
        self.clear_actions()
        self.root.setOnClickListener(None)
        self.grip.setOnTouchListener(None)
        self.root.removeOnLayoutChangeListener(self.width_listener)
        self.scroll.removeOnLayoutChangeListener(self.scroll_listener)
        self.root.setOnApplyWindowInsetsListener(None)
        self.dialog.setOnKeyListener(None)
        self.dialog.setOnDismissListener(None)
        self.dialog.dismiss()

    def progress(self, message):
        row = self.row(self.body, top=10)
        self.pad(row, 8, 10, 8, 18)
        spinner = ProgressBar(self.activity)
        spinner.setIndeterminateTintList(ColorStateList.valueOf(self.accent))
        self.add(row, spinner, width=self.dp(24), height=self.dp(24))
        return self.label(row, message, start=14, width=0, weight=1, size=16)
