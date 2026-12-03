# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Shared presentation for desktop-managed shortcuts and manual toggle setup.

The Settings window and the onboarding page both show this: the lines that bind the
`--toggle` command by hand, per-desktop steps and settings launchers, and
`portal_presentation` for the Flatpak's GlobalShortcuts session.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

from loguru import logger

from quoth import APP_ID, environment
from quoth.hotkey_capture import MODE_LABELS
from quoth.portal_shortcuts import SHORTCUT_ID
from quoth.trigger import PUSH_TO_HOLD

# Shown by Settings and onboarding when the keyboard-settings launcher fails.
KEYBOARD_SETTINGS_FAILED_MSG = (
    "Couldn't open settings: copy the command and bind it manually"
)

# Launchers for each desktop's keyboard-shortcut settings page, run natively, keyed by a
# `desktop_names()` entry. Desktops with no settings GUI (Sway, Hyprland) and unknown
# ones get None; the copyable lines and steps still guide them.
_SETTINGS_ARGV: dict[str, list[str]] = {
    "cosmic": ["cosmic-settings", "keyboard"],
    "gnome": ["gnome-control-center", "keyboard", "shortcuts"],
    "kde": ["systemsettings", "kcm_keys"],
    "plasma": ["systemsettings", "kcm_keys"],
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


def keyboard_settings_argv() -> list[str] | None:
    """Return the argv that opens this desktop's keyboard-settings page, or None.

    None when no launcher is known or inside a Flatpak, so the view shows no "Open
    settings" button; the copyable lines and steps stay.
    """
    if environment.in_flatpak():
        return None
    names = environment.desktop_names()
    for key, argv in _SETTINGS_ARGV.items():
        if key in names:
            return argv
    return None


def open_keyboard_settings() -> bool:
    """Open the desktop's keyboard-settings page; return whether it launched.

    Non-blocking, since the settings app outlives us. The caller keeps the copyable
    lines and steps visible either way.
    """
    argv = keyboard_settings_argv()
    if not argv:
        return False
    try:
        subprocess.Popen(
            argv,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except OSError as e:
        logger.warning("Could not open keyboard settings: {}", e)
        return False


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
    """Steps for setting a shortcut by hand, and the lines they ask the user to copy."""

    steps: str
    lines: tuple[ConfigLine, ...] = ()


def manual_setup() -> ManualSetup:
    """Return how to bind the toggle command by hand on this desktop.

    Hyprland and Sway keep their keys in a config file, so they get config lines;
    elsewhere the bare command goes into a custom shortcut.
    """
    # The command can't tell a held key from a tap, which is why Settings offers no
    # input mode here.
    lead = (
        "A desktop shortcut only starts and stops dictation, so "
        f"{MODE_LABELS[PUSH_TO_HOLD]} isn't available with it. "
    )
    note = "If Quoth isn't running, the command only starts it"
    # Super+Shift+D is free in the stock Hyprland and Sway configs and is not the
    # native default, so a desktop binding and a native listener never both toggle.
    names = environment.desktop_names()
    cmd = toggle_command_str()
    if "hyprland" in names:
        return ManualSetup(
            lead + "Add one of these lines to your Hyprland config and reload.",
            _hyprland_lines(f'hl.dsp.exec_cmd("{cmd}")', f"exec, {cmd}", note),
        )
    if "sway" in names:
        return ManualSetup(
            lead + "Add this line to your Sway config and reload.",
            (
                ConfigLine(
                    f"bindsym --no-repeat Mod4+Shift+d exec {cmd}", "Sway config", note
                ),
            ),
        )
    if keyboard_settings_argv():
        steps = (
            "Open keyboard settings, add a custom shortcut, paste the command, "
            "and press the key you want to use."
        )
    else:
        steps = (
            "In your desktop's keyboard-shortcut settings, add a custom shortcut that "
            "runs the command and assign it a key."
        )
    return ManualSetup(lead + steps, (ConfigLine(cmd, "Custom shortcut", note),))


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


def _hyprland_lines(
    lua_action: str, conf_action: str, note: str = ""
) -> tuple[ConfigLine, ...]:
    return (
        ConfigLine(f'hl.bind("SUPER + SHIFT + D", {lua_action})', "hyprland.lua", note),
        ConfigLine(f"bind = SUPER SHIFT, D, {conf_action}", "hyprland.conf", note),
    )


def portal_setup_lines() -> tuple[ConfigLine, ...]:
    """Return every line `portal_presentation` can show, so a view builds each once."""
    return manual_setup().lines + _portal_key_setup().lines


@dataclass(frozen=True)
class PortalPresentation:
    """What a setup view shows for the GlobalShortcuts session's current state.

    `action` labels the button that calls `PortalShortcuts.configure`, None for no
    button, and `can_configure` says whether it is enabled. `lines` are the lines to
    show, `manual` means the user binds the toggle command by hand, and `ready` means
    a key is bound.
    """

    title: str
    description: str
    action: str | None = None
    can_configure: bool = False
    lines: tuple[ConfigLine, ...] = ()
    manual: bool = False
    ready: bool = False


def portal_presentation(owner) -> PortalPresentation:
    """Return what a setup view shows for the `PortalShortcuts` session `owner`."""
    key = _portal_key_setup()
    if owner.status == "ready":
        if owner.version >= 2:
            return PortalPresentation(
                owner.binding or "Your dictation shortcut",
                "Your desktop manages this shortcut.",
                action="Change shortcut",
                can_configure=True,
                ready=True,
            )
        return PortalPresentation(
            owner.binding or "Your dictation shortcut",
            f"Change this shortcut {key.steps}.",
            lines=key.lines,
            ready=True,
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
