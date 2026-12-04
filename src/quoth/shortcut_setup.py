# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Shared presentation for desktop-managed shortcuts and manual toggle setup.

The Settings window and the onboarding page both show this: the `--toggle` command to
bind by hand, per-desktop steps, the launchers that open each desktop's shortcut
settings, and `portal_presentation` for the Flatpak's GlobalShortcuts session.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib
from loguru import logger

from quoth import APP_ID, environment
from quoth.portal_shortcuts import SHORTCUT_ID

# The button and row that copy the toggle command and open the shortcut settings.
OPEN_SETTINGS_LABEL = "Copy command and open settings"

# Shown by Settings and onboarding when no launcher opens the shortcut settings.
KEYBOARD_SETTINGS_FAILED_MSG = (
    "Couldn't open settings. The command is copied: add it as a custom shortcut by "
    "hand."
)

# A launcher that exits with an error this soon never showed a window, so the next one
# is tried; a later failure is the settings app's own and is only logged.
_LAUNCH_GRACE_S = 5.0


@dataclass(frozen=True)
class _ShortcutSettings:
    """Where a desktop adds a custom shortcut.

    `launchers` open its settings, deepest page first; `steps` say what is left there.
    """

    launchers: tuple[tuple[str, ...], ...]
    steps: str


_OPEN_LEAD = "The button below copies the command and opens your shortcut settings. "

# Each desktop's shortcut settings, keyed by a `desktop_names()` entry. Desktops with no
# settings GUI (Sway, Hyprland) and unknown ones have none; the copyable command and
# steps still guide them. GNOME ignores a page name after the panel's.
_SHORTCUT_SETTINGS: dict[str, _ShortcutSettings] = {
    "cosmic": _ShortcutSettings(
        (
            # The Custom shortcuts page has a command of its own from COSMIC 1.12;
            # older versions reject it and open at the Keyboard page instead.
            ("cosmic-settings", "keyboard", "shortcuts", "custom"),
            ("cosmic-settings", "keyboard"),
        ),
        _OPEN_LEAD + "In Custom shortcuts, under View and customize shortcuts, click "
        "Add shortcut. Name it Quoth, paste the command and set your key.",
    ),
    "gnome": _ShortcutSettings(
        (("gnome-control-center", "keyboard"),),
        _OPEN_LEAD + "Click View and Customize Shortcuts, then Custom Shortcuts, "
        "then Add Shortcut. Paste the command, name it Quoth and set your key.",
    ),
    "x-cinnamon": _ShortcutSettings(
        # Cinnamon before 5.8 has no tab option.
        (
            ("cinnamon-settings", "keyboard", "--tab=shortcuts"),
            ("cinnamon-settings", "keyboard"),
        ),
        _OPEN_LEAD + "Click Add custom shortcut, name it Quoth and paste the "
        "command. Then click unassigned under Keyboard bindings and press your key.",
    ),
    **dict.fromkeys(
        ("kde", "plasma"),
        _ShortcutSettings(
            # Plasma 5 names the app systemsettings5.
            (("systemsettings", "kcm_keys"), ("systemsettings5", "kcm_keys")),
            _OPEN_LEAD + "Click Add New, then Command or Script. Paste the command "
            "and set your key.",
        ),
    ),
}


def toggle_command() -> list[str]:
    """Return the command a user binds to a key to toggle dictation.

    `flatpak run <id> --toggle` inside a Flatpak, else `quoth --toggle`.
    """
    if environment.in_flatpak():
        return ["flatpak", "run", APP_ID, "--toggle"]
    return ["quoth", "--toggle"]


def toggle_command_str() -> str:
    """Return `toggle_command()` as a copy-pasteable string."""
    return " ".join(toggle_command())


def _shortcut_settings() -> _ShortcutSettings | None:
    """Return this desktop's shortcut settings, or None when it has no settings app."""
    names = environment.desktop_names()
    return next(
        (entry for key, entry in _SHORTCUT_SETTINGS.items() if key in names), None
    )


def has_keyboard_settings() -> bool:
    """Whether this desktop has a shortcut settings page for the view to open."""
    return _shortcut_settings() is not None


def open_keyboard_settings(on_failed: Callable[[], None]) -> None:
    """Open the desktop's shortcut settings at the deepest page it offers.

    Runs on the host, through `flatpak-spawn` inside a Flatpak. Never waits, since the
    settings app outlives us. A launcher that cannot start or quickly exits with an
    error gives way to the next; `on_failed` runs on the main loop once none is left.
    """
    entry = _shortcut_settings()
    _launch(list(entry.launchers) if entry else [], on_failed)


def _launch(launchers: list[tuple[str, ...]], on_failed: Callable[[], None]) -> None:
    if not launchers:
        on_failed()
        return
    argv, rest = list(launchers[0]), launchers[1:]
    try:
        proc = Gio.Subprocess.new(
            environment.host_argv(argv),
            Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE,
        )
    except GLib.Error as e:
        logger.warning("Could not open keyboard settings with {}: {}", argv, e.message)
        _launch(rest, on_failed)
        return
    started = time.monotonic()

    def exited(proc: Gio.Subprocess, result: Gio.AsyncResult) -> None:
        try:
            proc.wait_finish(result)
        except GLib.Error as e:
            logger.warning("Lost track of keyboard settings {}: {}", argv, e.message)
            return
        if proc.get_successful():
            return
        if time.monotonic() - started > _LAUNCH_GRACE_S:
            logger.debug("Keyboard settings {} exited with an error", argv)
            return
        logger.warning("Keyboard settings {} failed to open", argv)
        _launch(rest, on_failed)

    proc.wait_async(None, exited)


def setup_steps() -> str:
    """Return short instructions for binding the toggle command on this desktop.

    A config snippet for tiling WMs, a custom-shortcut walkthrough where a settings GUI
    exists, else a generic line. The view shows the copyable command itself.
    """
    names = environment.desktop_names()
    cmd = toggle_command_str()
    # Super+Shift+D is free in the stock configs and is not the native default, so a
    # desktop binding and a native listener never both toggle on one press.
    if "hyprland" in names:
        return (
            "Add to your Hyprland config and reload. In hyprland.lua:\n"
            f'    hl.bind("SUPER + SHIFT + D", hl.dsp.exec_cmd("{cmd}"))\n'
            f"In hyprland.conf:\n    bind = SUPER SHIFT, D, exec, {cmd}"
        )
    if "sway" in names:
        return (
            "Add to your Sway config and reload:\n"
            f"    bindsym --no-repeat Mod4+Shift+d exec {cmd}"
        )
    if entry := _shortcut_settings():
        return entry.steps
    return (
        "In your desktop's keyboard-shortcut settings, add a custom shortcut that runs "
        "the command shown and assign it a key."
    )


def _in_key_settings(lead: str) -> str:
    """Return `lead` and where this desktop sets the portal shortcut's key."""
    names = environment.desktop_names()
    if "hyprland" in names:
        name = f"{APP_ID}:{SHORTCUT_ID}"
        return (
            f"{lead} in your Hyprland config, then reload. In hyprland.lua:\n"
            f'    hl.bind("SUPER + SHIFT + D", hl.dsp.global("{name}"))\n'
            f"In hyprland.conf:\n    bind = SUPER SHIFT, D, global, {name}"
        )
    if "gnome" in names:
        # GNOME lists portal shortcuts under the app, not in its keyboard settings.
        return f"{lead} in Settings → Apps → Quoth → Global Shortcuts."
    return f"{lead} in your desktop's keyboard settings."


@dataclass(frozen=True)
class PortalPresentation:
    """What a setup view shows for the GlobalShortcuts session's current state.

    `action` labels the button that calls `PortalShortcuts.configure`, None for no
    button, and `can_configure` says whether it is enabled. `manual` shows the toggle
    command to bind by hand; `ready` means a key is bound.
    """

    title: str
    description: str
    action: str | None = None
    can_configure: bool = False
    manual: bool = False
    ready: bool = False


def portal_presentation(owner) -> PortalPresentation:
    """Return what a setup view shows for the `PortalShortcuts` session `owner`."""
    if owner.status == "ready":
        return PortalPresentation(
            owner.binding or "Your dictation shortcut",
            "Your desktop manages this shortcut."
            if owner.version >= 2
            else _in_key_settings("Change this shortcut"),
            action="Change shortcut" if owner.version >= 2 else None,
            can_configure=owner.version >= 2,
            ready=True,
        )
    if owner.status == "needs-key":
        return PortalPresentation(
            "Choose a dictation key",
            "Your desktop added the shortcut without a key. "
            + _in_key_settings("You can also assign one")
            if owner.version >= 2
            else _in_key_settings("Assign it a key"),
            action="Choose a key" if owner.version >= 2 else None,
            can_configure=owner.version >= 2,
        )
    if owner.status == "unavailable":
        return PortalPresentation(
            "Bind a dictation key",
            "Tap your shortcut to start and stop dictation. " + setup_steps(),
            manual=True,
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
