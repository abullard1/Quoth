# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Dictation hotkey capture, and the user-facing labels of a hotkey token and the modes.

Capture uses `Gtk.EventControllerKey`: one key event carries both the physical key (the
hardware keycode minus the XKB offset of 8 is the layout-independent evdev token the
listener binds to) and the layout's character (`keyval`) for a label that matches the
keycap. `hotkey_label` derives that glyph from a stored token through Gdk, so Settings
and onboarding show the same label at rest as at capture. The listener reads evdev; only
capture uses GTK, because evdev names keys by US-QWERTY position and so mislabels other
layouts.

Shared by Settings and the onboarding shortcut step, it knows nothing of `Config` or the
controller: it hands the chosen evdev token back through `on_selected` and each caller
persists it its own way.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gtk
from loguru import logger

from quoth import brand, keynames
from quoth.listener import key_name_for_scancode, scancode_for_key_name
from quoth.trigger import PUSH_TO_HOLD, TAP_TO_TOGGLE

_PROMPT = "Press a key or key combination to start dictation."
# A GTK hardware keycode is the evdev scancode plus this (the X11 legacy XKB kept).
_XKB_OFFSET = 8
_GDK_MODIFIERS = (
    ("CTRL", Gdk.ModifierType.CONTROL_MASK),
    ("ALT", Gdk.ModifierType.ALT_MASK),
    ("SHIFT", Gdk.ModifierType.SHIFT_MASK),
    ("SUPER", Gdk.ModifierType.SUPER_MASK),
)
# Unmodified, these work the warning's buttons; any other key is a new combination.
# Shift+Tab arrives as ISO_Left_Tab with Shift held.
_BUTTON_KEYS = frozenset(
    {
        Gdk.KEY_Tab,
        Gdk.KEY_ISO_Left_Tab,
        Gdk.KEY_Return,
        Gdk.KEY_KP_Enter,
        Gdk.KEY_space,
        Gdk.KEY_Left,
        Gdk.KEY_Right,
        Gdk.KEY_Up,
        Gdk.KEY_Down,
    }
)

# What onboarding and Settings call each input mode, so the two read the same.
MODE_LABELS = {
    TAP_TO_TOGGLE: "Tap to start and stop",
    PUSH_TO_HOLD: "Hold while you talk",
}


def token_for_keycode(keycode: int) -> str | None:
    """Return the evdev token for a GTK hardware keycode, or None if unmapped."""
    return key_name_for_scancode(keycode - _XKB_OFFSET)


def _parse_binding(hotkey: str) -> tuple[tuple[str, ...], str] | None:
    try:
        return keynames.split_hotkey(hotkey)
    except ValueError:
        return None


def hotkey_label(token: str) -> str:
    """Return the user's label for a hotkey `token`, its keycaps joined by "+"."""
    return "+".join(_key_labels(token))


def _key_labels(hotkey: str) -> list[str]:
    """Return the keycap label of each key in `hotkey`, modifiers first."""
    parsed = _parse_binding(hotkey)
    modifiers, key = parsed if parsed is not None else ((), hotkey)
    return [*map(keynames.modifier_label, modifiers), _key_glyph(key)]


def _key_glyph(key: str) -> str:
    """Return the glyph the first configured layout prints for `key`.

    `KEY_Y` reads "Z" on a German layout; a key that prints nothing reads as its
    friendly evdev name ("F13", "Space"). The key token is physical; only the label
    follows the layout.
    """
    code = scancode_for_key_name(key)
    display = Gdk.Display.get_default()
    if code is None or display is None:
        return keynames.format_key(key)
    ok, keyval, *_ = display.translate_key(code + _XKB_OFFSET, Gdk.ModifierType(0), 0)
    codepoint = Gdk.keyval_to_unicode(keyval) if ok else 0
    return keynames.printable_label(codepoint, key)


def hotkey_matches_event(hotkey: str, keycode: int, state: Gdk.ModifierType) -> bool:
    """Whether a GTK key event matches a configured key or modifier chord."""
    token = token_for_keycode(keycode)
    parsed = _parse_binding(hotkey)
    if token is None or parsed is None:
        return False
    modifiers, key = parsed
    if token != key:
        return False
    active = tuple(name for name, mask in _GDK_MODIFIERS if state & mask)
    return active == modifiers


def hotkey_uses_keycode(hotkey: str, keycode: int) -> bool:
    """Whether a physical key is the main key or a modifier of `hotkey`."""
    token = token_for_keycode(keycode)
    parsed = _parse_binding(hotkey)
    if token is None or parsed is None:
        return False
    modifiers, key = parsed
    return token == key or any(
        token in keynames.HOTKEY_MODIFIERS[modifier] for modifier in modifiers
    )


def capture_hotkey(
    parent: Gtk.Widget,
    on_selected: Callable[[str], None],
    on_closed: Callable[[], None] | None = None,
) -> None:
    """Open a "press a key" dialog over `parent` and report the key the user confirms.

    A risky key gets a warning the user can override; `on_selected(evdev_token)` runs
    once a key is confirmed, and Cancel or Escape closes with no callback. `on_closed`,
    if given, fires however the dialog closes, so a caller can pause its own key
    handling around the capture (a PreferencesWindow's typeahead search would otherwise
    swallow the first keystroke).
    """
    _HotkeyCapture(parent, on_selected, on_closed).begin()


class _HotkeyCapture:
    """A staged capture dialog that reads a key or modifier chord.

    The stages run press -> warn/confirm. The warning keeps listening, so a new
    combination replaces it while its buttons still take the keyboard, and unmodified
    Escape cancels so it is not bound by accident.
    """

    def __init__(
        self,
        parent: Gtk.Widget,
        on_selected: Callable[[str], None],
        on_closed: Callable[[], None] | None = None,
    ):
        self._parent = parent
        self._on_selected = on_selected
        self._listening = False
        self._held_modifiers: dict[str, str] = {}
        self._pending_bare_modifier: str | None = None
        self._warned: str | None = None
        self._dialog = Adw.Dialog(title="Dictation key")
        self._dialog.set_content_width(480)
        if on_closed is not None:
            self._dialog.connect("closed", lambda _d: on_closed())
        controller = Gtk.EventControllerKey()
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        controller.connect("key-pressed", self._on_key_pressed)
        controller.connect("key-released", self._on_key_released)
        self._dialog.add_controller(controller)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", self._on_focus_left)
        self._dialog.add_controller(focus)

    def begin(self) -> None:
        logger.debug("Hotkey capture started")
        self._show_prompt()
        self._dialog.present(self._parent)

    def _on_key_pressed(self, _controller, keyval, keycode, state) -> bool:
        unmodified = not any(state & mask for _name, mask in _GDK_MODIFIERS)
        if keyval == Gdk.KEY_Escape and not self._held_modifiers and unmodified:
            self._dialog.close()
            return True
        if (
            not self._listening
            and keyval in _BUTTON_KEYS
            and (unmodified or keyval == Gdk.KEY_ISO_Left_Tab)
        ):
            return False
        token = token_for_keycode(keycode)
        if token is None:
            logger.debug(
                "Hotkey capture: unmapped scancode ignored (keycode={})", keycode
            )
            return True  # unmapped scancode: ignore, keep listening
        if (modifier := keynames.modifier_for_token(token)) is not None:
            self._held_modifiers[token] = modifier
            if self._listening:
                if self._pending_bare_modifier is None:
                    self._pending_bare_modifier = token
                self._held_keys.show(self._held_modifiers.values())
            return True
        self._pending_bare_modifier = None
        active = set(self._held_modifiers.values()) | {
            name for name, mask in _GDK_MODIFIERS if state & mask
        }
        mods = tuple(name for name in keynames.HOTKEY_MODIFIERS if name in active)
        binding = "+".join((*mods, token))
        if binding == self._warned:
            return True  # key repeat while the warning is up
        risk = keynames.hotkey_risk(binding)
        if risk is None:
            self._finish(binding)
        else:
            self._show_warning(binding, risk)
        return True

    def _on_key_released(self, _controller, _keyval, keycode, _state) -> None:
        token = token_for_keycode(keycode)
        if token is None or token not in self._held_modifiers:
            return
        del self._held_modifiers[token]
        if (
            self._listening
            and not self._held_modifiers
            and self._pending_bare_modifier is not None
        ):
            bare = self._pending_bare_modifier
            self._pending_bare_modifier = None
            self._show_warning(bare, "modifier")
        elif self._listening:
            self._held_keys.show(self._held_modifiers.values())

    def _on_focus_left(self, _controller) -> None:
        # Keys released after the dialog lost focus (Alt+Tab away) never reach it.
        self._held_modifiers.clear()
        self._pending_bare_modifier = None
        if self._listening:
            self._held_keys.show(())

    # --- stages ---

    def _show_prompt(self) -> None:
        self._held_modifiers.clear()
        self._pending_bare_modifier = None
        self._warned = None
        self._held_keys = _HeldKeys()
        self._set_stage(
            "Press a key",
            _PROMPT,
            [("Cancel", self._dialog.close, False)],
            visual=self._held_keys,
        )
        self._listening = True

    def _show_warning(self, token: str, risk: str) -> None:
        self._listening = False
        self._warned = token
        logger.debug("Hotkey capture: '{}' flagged risky ({})", token, risk)
        label = hotkey_label(token)
        # No visual: the key name is the headline.
        self._set_stage(
            label,
            keynames.hotkey_warning_text(label, risk),
            [
                ("Choose another", self._show_prompt, False),
                ("Use anyway", lambda: self._confirm_risky(token), True),
            ],
        )

    def _set_stage(
        self,
        title: str,
        description: str,
        buttons: list[tuple[str, Callable[[], None], bool]],
        visual: Gtk.Widget | None = None,
    ) -> None:
        page = brand.status_column(visual, title, description)
        # A named group, so a screen reader speaks the stage as the focus lands on it.
        # Centred: the dialog keeps the height of its tallest stage, so a shorter one
        # would otherwise leave its slack below the buttons.
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
            valign=Gtk.Align.CENTER,
            accessible_role=Gtk.AccessibleRole.GROUP,
        )
        box.update_property(
            [Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
            [title, description],
        )
        # Hold keyboard focus inside the dialog across a stage rebuild: the controller
        # hears only its own subtree, and destroying the focused button would drop
        # focus to the parent window. The box takes it, so the prompt shows no ring.
        box.set_focusable(True)
        box.append(page)
        row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=10, halign=Gtk.Align.CENTER
        )
        row.set_margin_bottom(12)
        for label, callback, suggested in buttons:
            button = Gtk.Button(label=label)
            button.add_css_class("pill")
            if suggested:
                button.add_css_class("suggested-action")
            button.connect("clicked", lambda _b, cb=callback: cb())
            row.append(button)
        box.append(row)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        toolbar.set_content(box)
        self._dialog.set_child(toolbar)
        box.grab_focus()  # re-arm: keep the capture controller on the key-delivery path

    def _confirm_risky(self, token: str) -> None:
        logger.info("Hotkey capture: risk override, using '{}' anyway", token)
        self._finish(token)

    def _finish(self, token: str) -> None:
        self._listening = False
        logger.debug("Hotkey capture finished: token='{}'", token)
        self._on_selected(token)
        self._dialog.close()


class _HeldKeys(Gtk.Stack):
    """The prompt's visual: a keyboard until a modifier goes down, then the held keys.

    Each held modifier shows as a pressed keycap in canonical order, and a cap slides in
    as its key goes down, so the chord builds on screen before the main key ends it.
    Every view takes the size of the widest chord, so the dialog holds still.
    """

    def __init__(self):
        super().__init__(hhomogeneous=True, vhomogeneous=True)
        keyboard = Gtk.Image(icon_name="input-keyboard-symbolic", pixel_size=128)
        keyboard.add_css_class("dim-label")
        self.add_named(keyboard, "keyboard")
        # Never shown: every modifier held at once, so the stack sizes for it.
        widest = _key_row()
        for i, name in enumerate(keynames.HOTKEY_MODIFIERS):
            cap = _keycap(keynames.modifier_label(name))
            widest.insert(cap, i)
            cap.set_reveal_child(True)
        _fit_row(widest, len(keynames.HOTKEY_MODIFIERS) + 1, 3)
        self.add_named(widest, "widest")
        self._row = _key_row()
        self.add_named(self._row, "keys")
        self._caps: dict[str, Gtk.Revealer] = {}

    def show(self, held: Iterable[str]) -> None:
        """Show the modifiers in `held`, canonical names in any order."""
        held = set(held)
        if held == set(self._caps):
            return  # a key's auto-repeat while held
        for name in set(self._caps) - held:
            self._row.remove(self._caps.pop(name).get_parent())
        names = []
        for name in keynames.HOTKEY_MODIFIERS:
            if name not in held:
                continue
            names.append(keynames.modifier_label(name))
            if name not in self._caps:
                self._caps[name] = cap = _keycap(names[-1])
                self._row.insert(cap, len(names) - 1)
                cap.set_reveal_child(True)
        _fit_row(self._row, len(names) + 1, 3)
        self.set_visible_child_name("keys" if held else "keyboard")
        self.announce(
            "+".join(names) if names else "Press a key",
            Gtk.AccessibleAnnouncementPriority.MEDIUM,
        )


_ROW = {
    "selection_mode": Gtk.SelectionMode.NONE,
    "can_focus": False,
    "column_spacing": 8,
    "row_spacing": 8,
    "halign": Gtk.Align.CENTER,
    "valign": Gtk.Align.CENTER,
}


def _fit_row(row: Gtk.FlowBox, keys: int, per_line: int) -> None:
    """Size `row` for its `keys` children, at least `per_line` of them a line.

    FlowBox's natural width spaces out max_children_per_line slots, filled or not,
    which would push the keys left of centre; with a minimum of one it would stack them.
    """
    row.set_max_children_per_line(keys)
    row.set_min_children_per_line(min(per_line, keys))


class Keycaps(Gtk.FlowBox):
    """A hotkey shown as one keycap per key, joined by plus signs.

    It wraps between keys where the window is too narrow for them all, which a
    Gtk.ShortcutLabel can't.
    """

    def __init__(self, hotkey: str):
        # One named group, so a screen reader speaks the shortcut, not a grid of caps.
        super().__init__(**_ROW, accessible_role=Gtk.AccessibleRole.GROUP)
        self.add_css_class("quoth-keycaps")
        self._caps: list[Gtk.Widget] = []
        self.set_hotkey(hotkey)

    def set_hotkey(self, hotkey: str) -> None:
        self.remove_all()
        labels = _key_labels(hotkey)
        self._caps = [_cap(label, "title-1") for label in labels]
        for cap in self._caps[:-1]:
            self.append(_joined(cap))
        self.append(self._caps[-1])
        _fit_row(self, len(labels), 2)
        self.update_property([Gtk.AccessibleProperty.LABEL], ["+".join(labels)])
        if len(labels) > 3:
            self.add_css_class("long")
        else:
            self.remove_css_class("long")

    def set_pressed(self, pressed: bool) -> None:
        for cap in self._caps:
            if pressed:
                cap.add_css_class("pressed")
            else:
                cap.remove_css_class("pressed")


def _key_row() -> Gtk.FlowBox:
    """Build an empty row of held keys, ending in the ellipsis for the key to come.

    It wraps onto two lines at most, so the dialog stays short.
    """
    row = Gtk.FlowBox(**_ROW)
    row.add_css_class("quoth-held-keys")
    more = Gtk.Label(label="…")
    more.add_css_class("title-2")
    row.append(more)
    _fit_row(row, 1, 3)
    return row


def _keycap(label: str) -> Gtk.Revealer:
    """Build a held key, still folded: a pressed keycap and the plus that joins it on.

    Revealing it once it is in the row widens it from nothing, so the keys already
    there slide aside to make room rather than jump.
    """
    cap = _cap(label)
    cap.add_css_class("pressed")
    revealer = Gtk.Revealer(
        child=_joined(cap), transition_type=Gtk.RevealerTransitionType.SLIDE_LEFT
    )
    # The Revealer reads only gtk-enable-animations, not the portal's reduced motion.
    if not brand.motion_enabled():
        revealer.set_transition_duration(0)
    return revealer


def _cap(label: str, *label_classes: str) -> Gtk.Box:
    cap = Gtk.Box(valign=Gtk.Align.CENTER)
    cap.add_css_class("quoth-keycap")
    cap.append(Gtk.Label(label=label, css_classes=list(label_classes)))
    return cap


def _joined(cap: Gtk.Widget) -> Gtk.Box:
    """Return `cap` beside the plus that joins it to the next key."""
    plus = Gtk.Label(label="+", css_classes=["title-2", "dim-label"])
    item = Gtk.Box(spacing=8)
    item.append(cap)
    item.append(plus)
    return item
