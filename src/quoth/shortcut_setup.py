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
from quoth.portal_shortcuts import SHORTCUT_ID

# Shown by Settings and onboarding when the keyboard-settings launcher fails.
KEYBOARD_SETTINGS_FAILED_MSG = (
    "Couldn't open settings: copy the command and bind it manually"
)

# Launchers for each desktop's keyboard-shortcut settings page, run natively, keyed by a
# `desktop_names()` entry. Desktops with no settings GUI (Sway, Hyprland) and unknown
# ones get None; the copyable command and steps still guide them.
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
    settings" button; the copyable command and steps stay.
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
    command and steps visible either way.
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
    """A line to copy into a shortcut setup, and where it goes."""

    text: str
    place: str


def toggle_lines() -> tuple[ConfigLine, ...]:
    """Return the lines that bind the toggle command on this desktop.

    Config lines on Hyprland and Sway, which keep their keys in a config file, else
    the bare command for a custom shortcut.
    """
    # Super+Shift+D is free in the stock Hyprland and Sway configs and is not the
    # native default, so a desktop binding and a native listener never both toggle.
    names = environment.desktop_names()
    cmd = toggle_command_str()
    if "hyprland" in names:
        return _hyprland_lines(f'hl.dsp.exec_cmd("{cmd}")', f"exec, {cmd}")
    if "sway" in names:
        return (
            ConfigLine(f"bindsym --no-repeat Mod4+Shift+d exec {cmd}", "Sway config"),
        )
    return (ConfigLine(cmd, "Bind this command to a key"),)


def portal_lines() -> tuple[ConfigLine, ...]:
    """Return the config lines that give the portal shortcut a key, where it needs any.

    Only Hyprland's portal leaves the key to its config file.
    """
    if "hyprland" not in environment.desktop_names():
        return ()
    name = f"{APP_ID}:{SHORTCUT_ID}"
    return _hyprland_lines(f'hl.dsp.global("{name}")', f"global, {name}")


def _hyprland_lines(lua_action: str, conf_action: str) -> tuple[ConfigLine, ...]:
    return (
        ConfigLine(f'hl.bind("SUPER + SHIFT + D", {lua_action})', "hyprland.lua"),
        ConfigLine(f"bind = SUPER SHIFT, D, {conf_action}", "hyprland.conf"),
    )


def setup_steps() -> str:
    """Return short instructions for binding `toggle_lines()` on this desktop."""
    names = environment.desktop_names()
    # The command can't tell a held key from a tap, which is why Settings offers no
    # input mode here.
    lead = (
        "This command starts and stops dictation, so Hold while you talk isn't "
        "available with it. "
    )
    if "hyprland" in names:
        return lead + "Add one of these lines to your Hyprland config and reload."
    if "sway" in names:
        return lead + "Add this line to your Sway config and reload."
    if keyboard_settings_argv():
        return lead + (
            "Open keyboard settings, add a custom shortcut, paste the command, "
            "and press the key you want to use."
        )
    return lead + (
        "In your desktop's keyboard-shortcut settings, add a custom shortcut that runs "
        "the command and assign it a key."
    )


def _in_key_settings(lead: str) -> str:
    """Return `lead` and where this desktop sets the portal shortcut's key."""
    names = environment.desktop_names()
    if "hyprland" in names:
        return f"{lead} with one of these lines in your Hyprland config, then reload."
    if "gnome" in names:
        # GNOME lists portal shortcuts under the app, not in its keyboard settings.
        return f"{lead} in Settings → Apps → Quoth → Global Shortcuts."
    return f"{lead} in your desktop's keyboard settings."


@dataclass(frozen=True)
class PortalPresentation:
    """What a setup view shows for the GlobalShortcuts session's current state.

    `action` labels the button that calls `PortalShortcuts.configure`, None for no
    button, and `can_configure` says whether it is enabled. `manual` shows
    `toggle_lines()` to bind by hand, `in_config` shows `portal_lines()`, and `ready`
    means a key is bound.
    """

    title: str
    description: str
    action: str | None = None
    can_configure: bool = False
    manual: bool = False
    in_config: bool = False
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
            in_config=owner.version < 2,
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
            in_config=True,
        )
    if owner.status == "unavailable":
        return PortalPresentation("Bind a dictation key", setup_steps(), manual=True)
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
