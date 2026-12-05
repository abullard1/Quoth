# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Shared presentation for desktop-managed shortcuts and manual toggle setup.

The Settings window and the onboarding page both show this: how to bind the toggle
command by hand on each desktop, with its config lines or the launchers that open its
shortcut settings, and `portal_presentation` for the GlobalShortcuts portal session,
the hotkey where Quoth can't read the keyboard.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass

import gi

gi.require_version("Gio", "2.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk
from loguru import logger

from quoth import APP_ID, environment
from quoth.hotkey_capture import MODE_LABELS
from quoth.portal_shortcuts import SHORTCUT_ID
from quoth.trigger import PUSH_TO_HOLD

# The command bound to a key to toggle dictation, the same in every package. It hands
# the press to the running instance over D-Bus instead of starting Quoth again, and the
# packages' service file lets the bus start Quoth when none runs.
TOGGLE_COMMAND = f"gapplication action {APP_ID} toggle"

# The button and row that copy the toggle command and open the shortcut settings.
OPEN_SETTINGS_LABEL = "Copy command and open settings"

# Shown by Settings and onboarding when no launcher opens the shortcut settings.
KEYBOARD_SETTINGS_FAILED_MSG = (
    "Couldn't open settings. The command is copied: add it as a custom shortcut by "
    "hand."
)

# What the toggle command does where Quoth isn't running.
COMMAND_NOTE = "If Quoth isn't running, the command only starts it"

# A launcher that exits with an error this soon never showed a window, so the next one
# is tried; a later failure is the settings app's own.
_LAUNCH_GRACE_S = 5.0


@dataclass(frozen=True)
class ConfigLine:
    """A line to copy into a shortcut setup, captioned with where it goes.

    `note` says what the line does, where that needs saying.
    """

    text: str
    caption: str
    note: str = ""


@dataclass(frozen=True)
class ManualSetup:
    """Steps for setting a shortcut by hand, and the lines they ask the user to copy.

    `launchers` open the desktop's shortcut settings, deepest page first, where it has
    a settings app; the command then goes to the clipboard as the settings open.
    """

    steps: str
    lines: tuple[ConfigLine, ...] = ()
    launchers: tuple[tuple[str, ...], ...] = ()


def _hyprland_lines(
    lua_action: str, conf_action: str, note: str = ""
) -> tuple[ConfigLine, ...]:
    return (
        ConfigLine(f'hl.bind("SUPER + SHIFT + D", {lua_action})', "hyprland.lua", note),
        ConfigLine(
            f"bind = SUPER SHIFT, D, {conf_action}", "hyprland.conf, before 0.57", note
        ),
    )


# How each desktop binds the toggle command, keyed by a `desktop_names()` entry, first
# match winning. Hyprland and Sway keep their keys in a config file; Super+Shift+D is
# free in their stock configs and is not the native default, so a desktop binding and a
# native listener never both toggle.
_MANUAL_SETUP: dict[str, ManualSetup] = {
    "hyprland": ManualSetup(
        "Add one of these lines to your Hyprland config and reload.",
        _hyprland_lines(
            f'hl.dsp.exec_cmd("{TOGGLE_COMMAND}")',
            f"exec, {TOGGLE_COMMAND}",
            COMMAND_NOTE,
        ),
    ),
    "sway": ManualSetup(
        "Add this line to your Sway config and reload.",
        (
            ConfigLine(
                f"bindsym --no-repeat Mod4+Shift+d exec {TOGGLE_COMMAND}",
                "Sway config",
                COMMAND_NOTE,
            ),
        ),
    ),
    "cosmic": ManualSetup(
        "In Custom shortcuts, under View and customize shortcuts, click Add shortcut. "
        "Name it Quoth, paste the command and set a key or key combination.",
        launchers=(
            # The Custom shortcuts page has a command of its own from COSMIC 1.12;
            # older versions reject it and open at the Keyboard page instead.
            ("cosmic-settings", "keyboard", "shortcuts", "custom"),
            ("cosmic-settings", "keyboard"),
        ),
    ),
    "gnome": ManualSetup(
        "Click View and Customize Shortcuts, then Custom Shortcuts, then Add Shortcut. "
        "Paste the command, name it Quoth and set a key or key combination.",
        # GNOME ignores a page name after the panel's.
        launchers=(("gnome-control-center", "keyboard"),),
    ),
    "x-cinnamon": ManualSetup(
        "Click Add custom shortcut, name it Quoth and paste the command. Then click "
        "unassigned under Keyboard bindings and press a key or key combination.",
        launchers=(("cinnamon-settings", "keyboard", "--tab=shortcuts"),),
    ),
    "kde": ManualSetup(
        "Add a new command or script, paste the command and set a key or key "
        "combination.",
        # Plasma 5 names the app systemsettings5.
        launchers=(("systemsettings", "kcm_keys"), ("systemsettings5", "kcm_keys")),
    ),
}

_ANY_DESKTOP = ManualSetup(
    "In your desktop's keyboard-shortcut settings, add a custom shortcut that runs the "
    "command and assign it a key or key combination.",
    (ConfigLine(TOGGLE_COMMAND, "Custom shortcut", COMMAND_NOTE),),
)


def manual_setup() -> ManualSetup:
    """Return how to bind the toggle command by hand on this desktop."""
    names = environment.desktop_names()
    setup = next(
        (entry for key, entry in _MANUAL_SETUP.items() if key in names), _ANY_DESKTOP
    )
    # The command can't tell a held key from a tap, which is why Settings offers no
    # input mode here.
    lead = (
        f"This shortcut toggles dictation, so {MODE_LABELS[PUSH_TO_HOLD]} isn't "
        "available with it. "
    )
    return ManualSetup(lead + setup.steps, setup.lines, setup.launchers)


def open_keyboard_settings(on_failed: Callable[[], None]) -> None:
    """Open the desktop's shortcut settings at the deepest page it offers.

    Runs on the host, through `flatpak-spawn` inside a Flatpak. Never waits, since the
    settings app outlives us. A launcher that cannot start or quickly exits with an
    error gives way to the next; `on_failed` runs on the main loop once none is left.
    """
    _launch(list(manual_setup().launchers), on_failed)


def _launch(launchers: list[tuple[str, ...]], on_failed: Callable[[], None]) -> None:
    if not launchers:
        logger.warning("Could not open the keyboard settings")
        on_failed()
        return
    argv, rest = list(launchers[0]), launchers[1:]
    try:
        proc = Gio.Subprocess.new(
            environment.host_argv(argv),
            Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE,
        )
    except GLib.Error as e:
        logger.debug("Keyboard settings {} did not start: {}", argv, e.message)
        _launch(rest, on_failed)
        return
    started = time.monotonic()

    def exited(proc: Gio.Subprocess, result: Gio.AsyncResult) -> None:
        try:
            proc.wait_check_finish(result)
        except GLib.Error as e:
            logger.debug(
                "Keyboard settings {} exited with an error: {}", argv, e.message
            )
            if time.monotonic() - started < _LAUNCH_GRACE_S:
                _launch(rest, on_failed)

    proc.wait_check_async(None, exited)


def _portal_key_setup() -> ManualSetup:
    """Return where this desktop sets the portal shortcut's key, as a closing phrase.

    Only Hyprland's portal leaves the key to its config file, so only it has lines.
    """
    names = environment.desktop_names()
    if "hyprland" in names:
        name = f"{APP_ID}:{SHORTCUT_ID}"
        return ManualSetup(
            "with one of these lines in your Hyprland config, then reload",
            _hyprland_lines(f'hl.dsp.global("{name}")', f"global, {name}"),
        )
    if "gnome" in names:
        # GNOME lists portal shortcuts under the app, not in its keyboard settings.
        return ManualSetup("in Settings → Apps → Quoth → Global Shortcuts")
    return ManualSetup("in your desktop's keyboard settings")


def portal_setup_lines() -> tuple[ConfigLine, ...]:
    """Return every line `portal_presentation` can show, so a view builds each once."""
    return manual_setup().lines + _portal_key_setup().lines


@dataclass(frozen=True)
class PortalPresentation:
    """What a setup view shows for the GlobalShortcuts session's current state.

    `action` labels the button that calls `PortalShortcuts.configure`, None for no
    button, and `can_configure` says whether it is enabled. `lines` are the lines to
    show, `manual` means the user binds the toggle command by hand, and `ready` means
    a key is bound. `key` names that key, empty where the desktop doesn't say.
    """

    title: str
    description: str
    action: str | None = None
    can_configure: bool = False
    lines: tuple[ConfigLine, ...] = ()
    manual: bool = False
    ready: bool = False
    key: str = ""


# A GTK accelerator standing alone, as in GNOME's "Press <Control><Alt>d".
_GTK_ACCELERATOR = re.compile(r"(?<!\w)(?:<\w+>)*\w+(?!\w)")


def _key_name(description: str) -> str:
    """Return the key a desktop's trigger description names, as the user reads it.

    GNOME puts GTK accelerators in a sentence, which become GTK's own labels
    ("Ctrl+Alt+D"); other desktops already send readable text, Hyprland none.
    """
    # KDE's Qt names hold words GTK would misread, as "Up" in "Volume Up".
    if "gnome" not in environment.desktop_names():
        return description
    labels = []
    for accelerator in _GTK_ACCELERATOR.findall(description):
        # A lone letter is more likely a word, such as "o" in Spanish's "or".
        if len(accelerator) < 2:
            continue
        _ok, key, modifiers = Gtk.accelerator_parse(accelerator)
        if key:
            labels.append(Gtk.accelerator_get_label(key, modifiers))
    return " or ".join(labels) or description


def portal_presentation(owner) -> PortalPresentation:
    """Return what a setup view shows for the `PortalShortcuts` session `owner`."""
    key = _portal_key_setup()
    if owner.status == "ready":
        name = _key_name(owner.binding)
        if owner.version >= 2:
            return PortalPresentation(
                name or "Your dictation shortcut",
                "Your desktop manages this shortcut.",
                action="Change shortcut",
                can_configure=True,
                ready=True,
                key=name,
            )
        return PortalPresentation(
            name or "Your dictation shortcut",
            f"Change this shortcut {key.steps}.",
            lines=key.lines,
            ready=True,
            key=name,
        )
    if owner.status == "needs-key":
        if owner.version >= 2:
            return PortalPresentation(
                "Choose a dictation key",
                "Your desktop added the shortcut without a key. "
                f"You can also assign one {key.steps}.",
                action="Choose a key",
                can_configure=True,
                lines=key.lines,
            )
        return PortalPresentation(
            "Choose a dictation key", f"Assign it a key {key.steps}.", lines=key.lines
        )
    if owner.status == "unavailable":
        setup = manual_setup()
        return PortalPresentation(
            "Bind a dictation key", setup.steps, lines=setup.lines, manual=True
        )
    title, description, action = {
        "checking": (
            "Checking shortcut support",
            "Checking your desktop's shortcut service.",
            None,
        ),
        "unbound": (
            "Set up your dictation key",
            "Choose a global shortcut through your desktop.",
            "Set up shortcut",
        ),
        "requesting": (
            "Waiting for your desktop",
            "Complete the shortcut setup in your desktop's dialog.",
            None,
        ),
        "denied": (
            "Shortcut not allowed",
            "You can try again when you want to allow a shortcut.",
            "Try again",
        ),
        "closed": (
            "Shortcut needs setup",
            "The desktop shortcut session closed. Set it up again to dictate with a key.",
            "Set up shortcut",
        ),
        "error": (
            "Couldn't set up the shortcut",
            "You can try setting up the shortcut again.",
            "Try again",
        ),
    }[owner.status]
    return PortalPresentation(
        title, description, action, can_configure=action is not None
    )
