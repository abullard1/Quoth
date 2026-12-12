# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Tests for `quoth.hotkey_capture`, whose widgets need a display."""

from unittest.mock import ANY, patch

import pytest
from gi.repository import Gdk, Gtk

from tests.support import button, shown_texts


@pytest.fixture
def capture(display):
    """The capture dialog at its prompt, and the tokens it has chosen."""
    from quoth import hotkey_capture

    chosen = []
    capture = hotkey_capture._HotkeyCapture(None, chosen.append)
    capture._show_prompt()
    return capture, chosen


def _shown(capture) -> list[str]:
    return shown_texts(capture._dialog.get_child())


def _held(capture) -> list[str]:
    return [t for t in _shown(capture) if t in ("Ctrl", "Alt", "Shift", "Super")]


def test_a_safe_key_is_selected_by_its_evdev_token(capture):
    capture, chosen = capture
    # GTK's hardware keycode is the evdev scancode plus 8: F13 is 183 in evdev.
    capture._on_key_pressed(None, Gdk.KEY_F13, 191, 0)

    assert chosen == ["KEY_F13"]


def test_a_modifier_chord_matches_gtk_key_events():
    from quoth import hotkey_capture

    # Evdev 183 (F13) -> GTK 191; evdev 29 (KEY_LEFTCTRL) -> GTK 37.
    assert hotkey_capture.hotkey_matches_event(
        "CTRL+KEY_F13", 191, Gdk.ModifierType.CONTROL_MASK
    )
    assert not hotkey_capture.hotkey_matches_event(
        "CTRL+KEY_F13", 191, Gdk.ModifierType(0)
    )
    assert not hotkey_capture.hotkey_matches_event(
        "CTRL+KEY_F13",
        191,
        Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK,
    )
    assert hotkey_capture.hotkey_uses_keycode("CTRL+KEY_F13", 37)
    assert hotkey_capture.hotkey_uses_keycode("CTRL+KEY_F13", 191)
    assert not hotkey_capture.hotkey_uses_keycode("CTRL+KEY_F13", 38)


def test_a_modifier_chord_is_captured_and_bare_modifier_warns(display):
    from quoth import hotkey_capture

    selected = []
    capture = hotkey_capture._HotkeyCapture(None, selected.append)
    capture._show_prompt()
    capture._on_key_pressed(None, Gdk.KEY_Control_L, 37, 0)
    capture._on_key_pressed(None, Gdk.KEY_F13, 191, Gdk.ModifierType.CONTROL_MASK)
    assert selected == ["CTRL+KEY_F13"]

    selected.clear()
    capture = hotkey_capture._HotkeyCapture(None, selected.append)
    capture._show_prompt()
    capture._on_key_pressed(None, Gdk.KEY_Control_L, 37, 0)
    capture._on_key_released(None, Gdk.KEY_Control_L, 37, 0)
    assert selected == []
    assert any(
        "Ctrl (Left) is a modifier key" in t
        for t in shown_texts(capture._dialog.get_child())
    )
    button(capture._dialog.get_child(), "Use anyway").emit("clicked")
    assert selected == ["KEY_LEFTCTRL"]


def test_a_risky_key_is_selected_only_once_confirmed(capture):
    capture, chosen = capture
    capture._on_key_pressed(None, Gdk.KEY_a, 38, 0)  # KEY_A (evdev 30): a typing key
    assert chosen == []

    button(capture._dialog.get_child(), "Use anyway").emit("clicked")
    assert chosen == ["KEY_A"]


def test_the_warning_takes_enter_and_reads_a_new_combination(capture):
    capture, chosen = capture
    capture._on_key_pressed(None, Gdk.KEY_a, 38, 0)
    warning = capture._dialog.get_child()

    # Holding the key repeats it; the warning stays as it is.
    capture._on_key_pressed(None, Gdk.KEY_a, 38, 0)
    assert capture._dialog.get_child() is warning
    # Enter (evdev 28) activates the focused button instead of becoming the key.
    assert capture._on_key_pressed(None, Gdk.KEY_Return, 36, 0) is False
    # Shift+Tab (evdev 15) moves back through the buttons.
    shift = Gdk.ModifierType.SHIFT_MASK
    assert capture._on_key_pressed(None, Gdk.KEY_ISO_Left_Tab, 23, shift) is False
    capture._on_key_pressed(None, Gdk.KEY_F13, 191, 0)
    assert chosen == ["KEY_F13"]


def test_the_warning_shows_the_key_label_verbatim(display, monkeypatch):
    from quoth import hotkey_capture

    monkeypatch.setattr(hotkey_capture, "hotkey_label", lambda _t: "<")
    capture = hotkey_capture._HotkeyCapture(None, lambda _token: None)
    capture._show_warning("KEY_102ND", "typing")
    assert any(
        t.startswith("< is a normal typing key")
        for t in shown_texts(capture._dialog.get_child())
    )


def test_a_shorter_stage_sits_centred_in_the_dialog(display):
    from gi.repository import Adw

    from quoth import hotkey_capture
    from tests.support import wait_until

    window = Adw.Window(default_width=760, default_height=720)
    window.present()
    capture = hotkey_capture._HotkeyCapture(window, lambda _token: None)
    capture.begin()
    wait_until(capture._dialog.get_mapped)
    Gtk.test_widget_wait_for_draw(window)
    # Ctrl+V (evdev 47) warns, and the warning is shorter than the prompt.
    capture._on_key_pressed(None, Gdk.KEY_v, 55, Gdk.ModifierType.CONTROL_MASK)
    Gtk.test_widget_wait_for_draw(window)

    toolbar = capture._dialog.get_child()
    _, bounds = toolbar.get_content().compute_bounds(toolbar)
    above = bounds.get_y() - toolbar.get_top_bar_height()
    below = toolbar.get_height() - bounds.get_y() - bounds.get_height()
    assert above > 0
    assert abs(above - below) <= 1
    window.destroy()


def test_each_stage_is_a_named_group(capture):
    # The focus lands on this box, and a screen reader speaks a named group.
    capture, _ = capture
    box = capture._dialog.get_child().get_content()
    assert Gtk.test_accessible_has_role(box, Gtk.AccessibleRole.GROUP)
    for prop in (Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION):
        assert Gtk.test_accessible_has_property(box, prop)


def test_a_shortcut_shows_one_keycap_per_key(display):
    from quoth.hotkey_capture import Keycaps, hotkey_label

    keycaps = Keycaps("CTRL+ALT+KEY_F13")
    f13 = hotkey_label("KEY_F13")
    assert shown_texts(keycaps) == ["Ctrl", "+", "Alt", "+", f13]
    assert hotkey_label("CTRL+ALT+KEY_F13") == f"Ctrl+Alt+{f13}"
    keycaps.set_hotkey("KEY_F13")
    assert shown_texts(keycaps) == [f13]
    # A screen reader reads them as one named shortcut.
    assert Gtk.test_accessible_has_role(keycaps, Gtk.AccessibleRole.GROUP)
    assert Gtk.test_accessible_has_property(keycaps, Gtk.AccessibleProperty.LABEL)


def test_held_keys_slide_in_only_with_motion(display, monkeypatch):
    from quoth import brand, hotkey_capture

    monkeypatch.setattr(brand, "_MOTION_ENABLED", False)
    assert hotkey_capture._keycap("Ctrl").get_transition_duration() == 0


def test_keycaps_are_only_as_wide_as_their_keys(display):
    # Width beyond the keys would sit on one side and push them off centre.
    from quoth.hotkey_capture import Keycaps

    keycaps = Keycaps("CTRL+ALT+KEY_F13")
    for hotkey in ("CTRL+ALT+KEY_F13", "KEY_PAUSE"):
        keycaps.set_hotkey(hotkey)
        keys = list(keycaps.observe_children())
        width = sum(key.measure(Gtk.Orientation.HORIZONTAL, -1)[1] for key in keys)
        width += keycaps.get_column_spacing() * (len(keys) - 1)
        assert keycaps.measure(Gtk.Orientation.HORIZONTAL, -1)[1] == width


@patch("quoth.brand.announce")
def test_held_modifiers_show_as_keycaps_as_the_chord_builds(announce, capture):
    # All four at once is what a Hyper key sends.
    capture, chosen = capture
    assert _held(capture) == []  # the keyboard, until a key goes down

    state = Gdk.ModifierType(0)
    for keyval, keycode, mask in (
        (Gdk.KEY_Shift_L, 50, Gdk.ModifierType.SHIFT_MASK),
        (Gdk.KEY_Super_L, 133, Gdk.ModifierType.SUPER_MASK),
        (Gdk.KEY_Control_L, 37, Gdk.ModifierType.CONTROL_MASK),
        (Gdk.KEY_Alt_L, 64, Gdk.ModifierType.ALT_MASK),
    ):
        capture._on_key_pressed(None, keyval, keycode, state)
        state |= mask
    assert _held(capture) == ["Ctrl", "Alt", "Shift", "Super"]  # the saved order
    announce.assert_called_with(ANY, "Ctrl+Alt+Shift+Super")

    capture._on_key_released(None, Gdk.KEY_Shift_L, 50, state)
    assert _held(capture) == ["Ctrl", "Alt", "Super"]
    capture._on_key_pressed(
        None, Gdk.KEY_Shift_L, 50, state & ~Gdk.ModifierType.SHIFT_MASK
    )
    capture._on_key_pressed(None, Gdk.KEY_F13, 191, state)
    assert chosen == ["CTRL+ALT+SHIFT+SUPER+KEY_F13"]


def test_held_keys_are_forgotten_when_the_dialog_loses_focus(capture):
    capture, chosen = capture
    capture._on_key_pressed(None, Gdk.KEY_Alt_L, 64, 0)  # evdev 56
    assert _held(capture) == ["Alt"]

    capture._on_focus_left(None)  # Alt+Tab: the release goes to the desktop
    assert _held(capture) == []
    capture._on_key_pressed(None, Gdk.KEY_F13, 191, 0)
    assert chosen == ["KEY_F13"]
