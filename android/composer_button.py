"""A detachable action inside ChatActivityEnterView. No key, text or send hooks."""
from math import ceil

from android_utils import OnLongClickListener


def _sparkle(activity, color):
    from android.graphics import Bitmap, Canvas, Paint, Path
    size = int(round(26 * activity.getResources().getDisplayMetrics().density))
    icon = Bitmap.createBitmap(size, size, Bitmap.Config.ARGB_8888)
    canvas = Canvas(icon)
    canvas.scale(float(size / 26), float(size / 26))
    paint = Paint(Paint.ANTI_ALIAS_FLAG)
    # setColor(long) interprets Python integers as packed ColorSpace values on recent Android.
    paint.setARGB(255, (color >> 16) & 255, (color >> 8) & 255, color & 255)
    for x, y, r in ((10.8, 14.8, 9.7), (20.2, 5.6, 4.4), (21.5, 20.7, 2.7)):
        star = Path()
        star.moveTo(x, y - r)
        for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1)):
            star.cubicTo(x + (dx * .08 + dy * .29) * r, y + (dy * .08 - dx * .29) * r,
                         x + (dx * .29 + dy * .08) * r, y + (dy * .29 - dx * .08) * r,
                         x + dx * r, y + dy * r)
        star.close()
        canvas.drawPath(star, paint)
    return icon


class _ComposerLayout(dynamic_proxy(View.OnLayoutChangeListener)):
    def __init__(self, slot):
        super().__init__()
        self.slot = slot

    def onLayoutChange(self, view, *bounds):
        self.slot.schedule()


def _attachment_control(composer, parent):
    """Find the direct child sharing the editor's coordinate system.

    Some clients wrap the clip, bot and notification buttons in one row.
    Others keep the clip in the editor even when they collapse that row.
    """
    try:
        view = composer.getAttachButton()
        # Only inspect the local hierarchy. The composer itself may be an SDK
        # wrapper which a Java View cannot compare with Object.equals().
        for _ in range(4):
            if view is None:
                break
            owner = view.getParent()
            if owner == parent:
                return view
            view = owner
    except Exception:
        # Older hosts do not all expose getAttachButton.
        pass
    return None


class _ComposerSlot:
    """Track only the space this button reserved. Telegram owns the other margins."""
    def __init__(self, plugin, fragment, composer, field):
        self.plugin = plugin
        self.fragment = fragment
        self.composer = composer
        self.field = field
        self.parent = field.getParent()
        self.attachment = _attachment_control(composer, self.parent)
        self.watched = (self.field, self.parent, self.composer)
        if self.attachment is not None:
            self.watched += (self.attachment,)
        self.settle = _Runnable(self.sync)
        self.pending = self.removed = False
        self.quick = None
        self.spinner = None
        self.notice = None
        self.last_inserted = None
        self.offered = None
        self.reserved = None
        self.base = field.getLayoutParams().rightMargin
        self.listener = _ComposerLayout(self)
        activity = fragment.getParentActivity()
        self.density = activity.getResources().getDisplayMetrics().density
        self.size = round(48 * self.density)
        self.tint = _legible(Theme.getColor(Theme.key_dialogButton), Theme.getColor(Theme.key_dialogBackground),
                             Theme.getColor(Theme.key_dialogTextBlack), 3.0)
        self.icon = ImageView(activity)
        self.icon.setImageBitmap(_sparkle(activity, self.tint))
        self.icon.setScaleType(ImageView.ScaleType.CENTER)
        self.icon.setContentDescription("Суфлёр")
        self.icon.setFocusable(True)
        self.icon.setTag("sufler_composer_action")
        self.icon.setBackground(RippleDrawable(ColorStateList.valueOf(0x22888888), None, None))
        self.icon.setOnClickListener(OnClickListener(lambda _: self.open(False)))
        self.icon.setOnLongClickListener(OnLongClickListener(lambda _: self.open(True)))

    def install(self):
        if self.parent.findViewWithTag("sufler_composer_action") is not None:
            return False
        params = FrameLayout.LayoutParams(self.size, self.size, Gravity.BOTTOM | Gravity.RIGHT)
        params.rightMargin = self.base
        self.icon.setVisibility(View.GONE)
        self.parent.addView(self.icon, self.parent.indexOfChild(self.field) + 1, params)
        for view in self.watched:
            view.addOnLayoutChangeListener(self.listener)
        self.schedule()
        return True

    def schedule(self):
        if self.pending or self.removed:
            return
        self.pending = True
        self.field.post(_Runnable(self.sync))
        if self.attachment is not None:
            # Alpha and translation animations can finish without another layout.
            self.field.removeCallbacks(self.settle)
            self.field.postDelayed(self.settle, 300)

    def _button_margin(self, width):
        control = self.attachment
        if control is None or control.getParent() != self.parent:
            # Without a reliable anchor keep one native action slot free.
            return max(self.base, self.size)
        if control.getVisibility() != View.VISIBLE:
            return self.base
        if control.getAlpha() <= 0:
            return self.base
        if control.getWidth() <= 0:
            # A newly visible attachment row might not have been laid out yet.
            return max(self.base, self.size, control.getMeasuredWidth())
        # Reserve the entire hit rectangle, including a leftward translation.
        # Never move into the native slot as the clip slides out to the right.
        left = control.getLeft() + min(0, control.getTranslationX())
        return max(self.base, ceil(width - self.parent.getPaddingRight() - left))

    def sync(self):
        self.pending = False
        if self.removed:
            return
        try:
            if not self.plugin.loaded or self.field.getParent() != self.parent or self.icon.getParent() != self.parent:
                self.remove()
                return
            lp = self.field.getLayoutParams()
            if lp.rightMargin != self.reserved:
                self.base = lp.rightMargin
                self.reserved = None
            width = self.parent.getWidth()
            inset = self._button_margin(width)
            # Keep space for the cursor. A plain 48dp reservation is ambiguous:
            # after clearing a draft, Telegram's own 4dp + 48dp looks identical.
            reserve = inset + self.size + round(3 * self.density)
            room = width - self.parent.getPaddingLeft() - self.parent.getPaddingRight() - lp.leftMargin - reserve
            visible = (self.field.getVisibility() == View.VISIBLE and self.field.isEnabled() and
                       not self.composer.isRecordingAudioVideo() and not self.composer.isEditingMessage()
                       and room >= round(76 * self.density))
            right = reserve if visible else self.base
            self.reserved = right if visible else None
            if lp.rightMargin != right:
                lp.rightMargin = right
                self.field.setLayoutParams(lp)
            ip = self.icon.getLayoutParams()
            if ip.rightMargin != inset:
                ip.rightMargin = inset
                self.icon.setLayoutParams(ip)
            spinner = getattr(self, "spinner", None)
            if spinner is not None:
                sp = spinner.getLayoutParams()
                if sp.rightMargin != inset:
                    sp.rightMargin = inset
                    spinner.setLayoutParams(sp)
                spinner.setVisibility(View.VISIBLE if visible else View.GONE)
            self.icon.setVisibility(View.VISIBLE if visible else View.GONE)
            notice = getattr(self, "notice", None)
            if notice:
                notice.reposition()
        except Exception:
            self.remove()

    def open(self, long_press):
        if self.removed or not self.plugin.loaded or self.plugin.panel:
            return True
        try:
            if (get_last_fragment() != self.fragment or self.fragment.getChatActivityEnterView() != self.composer
                    or self.composer.isRecordingAudioVideo() or self.composer.isEditingMessage()):
                return True
            if _cancel_quick(self) and not long_press:
                BulletinHelper.show_info("Подбор ответа отменён")
                return True
            if not long_press:
                text = str(self.field.getText())
                if text.strip() and _digest(text) != self.last_inserted:
                    _open_draft(self)
                    return True
            action = "detail" if long_press else _COMPOSER_MODES[_setting_index(self.plugin, "button_action")]
            if action == "quick":
                if not _setting_enabled(self.plugin, "review"):
                    _start_quick(self)
                    return True
                action = "review"
            self.plugin.open_panel({"fragment": self.fragment}, shortcut=action)
        except Exception:
            BulletinHelper.show_error("Откройте Суфлёр через меню чата.")
        return True

    def clear_offer(self, key=None):
        offered = getattr(self, "offered", None)
        if offered is not None and (key is None or offered.key == key):
            offered.expire()
            self.offered = None

    def remove(self):
        if self.removed:
            return
        self.removed = True
        _dismiss_notice(self)
        self.clear_offer()
        _cancel_quick(self)
        self.field.removeCallbacks(self.settle)
        for view in self.watched:
            try:
                view.removeOnLayoutChangeListener(self.listener)
            except Exception:
                pass
        self.icon.setOnClickListener(None)
        self.icon.setOnLongClickListener(None)
        if self.icon.getParent() == self.parent:
            self.parent.removeView(self.icon)
        lp = self.field.getLayoutParams()
        if lp is not None and lp.rightMargin == self.reserved:
            lp.rightMargin = self.base
            self.field.setLayoutParams(lp)


_COMPOSER_MODES = ("quick", "recent", "question", "history", "plain", "detail")


def _remove_composer(plugin, fragment=None):
    slot = getattr(plugin, "composer_slot", None)
    if slot is not None and (fragment is None or slot.fragment == fragment):
        plugin.composer_slot = None
        try:
            slot.remove()
        except Exception:
            pass


def _attach_composer(plugin, fragment=None, retries=2):
    if not plugin.loaded:
        return
    try:
        current = get_last_fragment()
        if fragment is not None and current != fragment:
            return
        if current is None or not hasattr(current, "getChatActivityEnterView"):
            return
        if not _setting_enabled(plugin, "button") or current.getChatMode() not in (0, 3):
            _remove_composer(plugin)
            return
        composer = current.getChatActivityEnterView()
        field = composer.getEditField() if composer else None
        if field is None or field.getParent() is None:
            if retries:
                run_on_ui_thread(lambda: _attach_composer(plugin, current, retries - 1), 250)
            return
        old = getattr(plugin, "composer_slot", None)
        if old is not None and old.field == field and not old.removed:
            old.schedule()
            return
        _remove_composer(plugin)
        if not isinstance(field.getParent(), FrameLayout):
            return
        slot = _ComposerSlot(plugin, current, composer, field)
        plugin.composer_slot = slot
        if not slot.install():
            _remove_composer(plugin)
    except Exception:
        _remove_composer(plugin)


def _bind_composer(plugin):
    plugin.composer_slot = None
    plugin.composer_hooks = []
    try:
        from java.lang import Class
        from org.telegram.messenger import ApplicationLoader
        loader = ApplicationLoader.applicationContext.getClassLoader()
        chat = Class.forName("org.telegram.ui.ChatActivity", False, loader)
        def shown(param):
            fragment = param.thisObject
            run_on_ui_thread(lambda: _attach_composer(plugin, fragment), 90)
        def left(param):
            fragment = param.thisObject
            run_on_ui_thread(lambda: _remove_composer(plugin, fragment))
        for method, callback in (("onResume", shown), ("onBecomeFullyVisible", shown),
                                 ("onPause", left), ("onFragmentDestroy", left)):
            try:
                hooks = plugin.hook_all_methods(chat, method, after=callback)
                plugin.composer_hooks.extend(hooks or [])
            except Exception:
                continue
        run_on_ui_thread(lambda: _attach_composer(plugin), 120)
    except Exception:
        # The two standard plugin menus still work in hosts without UI hooks.
        return


def _unbind_composer(plugin):
    for hook in getattr(plugin, "composer_hooks", []):
        try:
            plugin.unhook_method(hook)
        except Exception:
            pass
    plugin.composer_hooks = []
    run_on_ui_thread(lambda: _remove_composer(plugin))
