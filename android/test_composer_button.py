"""Geometry of the actual composer slot in the single-file Android plugin."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_plugin_ui import load_plugin


class ComposerGeometryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ui = load_plugin()

    def make_slot(self, margin=4, *, width=312, nested=False, density=1):
        panel, field, parent, clip, group, icon = (Mock() for _ in range(6))
        fragment = Mock()
        fragment.getParentActivity.return_value.getResources.return_value.getDisplayMetrics.return_value.density = density
        panel.getAttachButton.return_value = clip
        panel.isEditingMessage.return_value = panel.isRecordingAudioVideo.return_value = False
        parent.getWidth.return_value = width
        parent.getPaddingLeft.return_value = parent.getPaddingRight.return_value = 0
        parent.findViewWithTag.return_value = None
        parent.indexOfChild.return_value = 1
        field.getLayoutParams.return_value = SimpleNamespace(leftMargin=round(52 * density), rightMargin=margin)
        field.getParent.return_value = icon.getParent.return_value = parent
        field.getVisibility.return_value = self.ui.View.VISIBLE
        field.isEnabled.return_value = True
        clip.getParent.return_value = group if nested else parent
        group.getParent.return_value = parent
        for view, dp in ((clip, 48), (group, 96)):
            size = round(dp * density)
            view.getVisibility.return_value = self.ui.View.VISIBLE
            view.getAlpha.return_value = 1.
            view.getWidth.return_value = view.getMeasuredWidth.return_value = size
            view.getLeft.return_value = width - size
            view.getTranslationX.return_value = 0.
        icon.getLayoutParams.return_value = SimpleNamespace(rightMargin=0)
        self.enterContext(patch.object(self.ui, 'ImageView', return_value=icon))
        self.enterContext(patch.object(self.ui, '_legible', return_value=1))
        self.enterContext(patch.object(self.ui, '_sparkle', return_value=Mock()))
        slot = self.ui._ComposerSlot(SimpleNamespace(loaded=True), fragment, panel, field)
        self.assertTrue(slot.install())
        slot.sync()
        return slot, clip, group

    def assert_separate(self, slot, edge):
        lp = slot.field.getLayoutParams()
        width = slot.parent.getWidth()
        icon_right = width - slot.icon.getLayoutParams().rightMargin
        self.assertLessEqual(icon_right, edge)
        self.assertLessEqual(width - lp.rightMargin, icon_right - slot.size)
        self.assertGreaterEqual(width - lp.leftMargin - lp.rightMargin, round(76 * slot.density))
        slot.icon.setVisibility.assert_called_with(self.ui.View.VISIBLE)

    def test_paperclip_stays_in_input_while_native_margin_shrinks(self):
        slot, clip, _ = self.make_slot(52)
        self.assert_separate(slot, 264)
        lp = slot.field.getLayoutParams()
        lp.rightMargin = 4
        slot.sync()
        self.assert_separate(slot, 264)
        self.assertEqual(slot.base, 4)
        for _ in range(4):
            reserved = lp.rightMargin
            slot.sync()
            self.assertEqual(lp.rightMargin, reserved)
        slot.remove()
        self.assertEqual(lp.rightMargin, 4)

    def test_clear_draft_does_not_confuse_telegram_margin_with_our_reservation(self):
        slot, clip, _ = self.make_slot(4)
        lp = slot.field.getLayoutParams()
        clip.getVisibility.return_value = self.ui.View.GONE
        slot.sync()
        self.assertEqual(slot.icon.getLayoutParams().rightMargin, 4)
        self.assertNotEqual(lp.rightMargin, 52)
        clip.getVisibility.return_value = self.ui.View.VISIBLE
        lp.rightMargin = 52
        slot.sync()
        self.assert_separate(slot, 264)
        slot.remove()
        self.assertEqual(lp.rightMargin, 52)

    def test_nested_actions_and_narrow_window(self):
        slot, _, group = self.make_slot(2, nested=True)
        self.assert_separate(slot, 216)
        group.getLeft.return_value = 143
        slot.parent.getWidth.return_value = 239
        slot.sync()
        slot.icon.setVisibility.assert_called_with(self.ui.View.GONE)
        self.assertEqual(slot.field.getLayoutParams().rightMargin, 2)
        group.getVisibility.return_value = self.ui.View.GONE
        slot.sync()
        self.assert_separate(slot, 239)
        slot.remove()
        group.removeOnLayoutChangeListener.assert_called_once_with(slot.listener)

    def test_moving_clip_and_progress_stay_separate_at_fractional_density(self):
        slot, clip, _ = self.make_slot(11, width=858, density=2.75)
        slot.spinner = Mock()
        slot.spinner.getLayoutParams.return_value = SimpleNamespace(rightMargin=11)
        clip.getTranslationX.return_value = -27.5
        slot.sync()
        self.assert_separate(slot, 698.5)
        self.assertEqual(slot.spinner.getLayoutParams().rightMargin, slot.icon.getLayoutParams().rightMargin)
        slot.composer.isEditingMessage.return_value = True
        slot.sync()
        slot.spinner.setVisibility.assert_called_with(self.ui.View.GONE)
        self.assertEqual(slot.field.getLayoutParams().rightMargin, 11)

    def test_hidden_clip_frees_its_slot_after_animation_and_callbacks_stop_on_remove(self):
        slot, clip, _ = self.make_slot()
        clip.getAlpha.return_value = 0.
        slot.settle.run()
        self.assertEqual(slot.icon.getLayoutParams().rightMargin, 4)
        clip.getAlpha.return_value = 1.
        slot.listener.onLayoutChange(clip)
        slot.field.post.call_args.args[0].run()
        self.assert_separate(slot, 264)
        slot.remove()
        slot.field.removeCallbacks.assert_called_with(slot.settle)
        clip.removeOnLayoutChangeListener.assert_called_once_with(slot.listener)
        slot.settle.run()
        self.assertEqual(slot.field.getLayoutParams().rightMargin, 4)

    def test_unmeasured_button_and_detached_host_never_use_the_last_slot(self):
        slot, clip, _ = self.make_slot()
        clip.getWidth.return_value = clip.getMeasuredWidth.return_value = 0
        slot.sync()
        self.assert_separate(slot, 264)
        clip.getParent.return_value = None
        slot.sync()
        self.assert_separate(slot, 264)

    def test_larger_native_margin_wins_and_external_layout_changes_survive_removal(self):
        slot, _, _ = self.make_slot(100)
        self.assertEqual(slot.icon.getLayoutParams().rightMargin, 100)
        lp = slot.field.getLayoutParams()
        lp.rightMargin = 148
        slot.remove()
        self.assertEqual(lp.rightMargin, 148)

    def test_android_views_are_never_compared_with_a_python_composer_proxy(self):
        class Native:
            def __init__(self, parent=None):
                self.parent = parent

            def getParent(self):
                return self.parent

            def __eq__(self, other):
                if not isinstance(other, Native):
                    raise TypeError("not a Java object")
                return self is other

        editor = Native()
        group = Native(editor)
        composer = SimpleNamespace(getAttachButton=lambda: Native(group))
        self.assertIs(self.ui._attachment_control(composer, editor), group)
