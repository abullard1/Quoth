# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Launch-at-login via the freedesktop autostart spec.

Writes (or removes) `<app-id>.desktop` in the XDG autostart directory
(~/.config/autostart by default) so the desktop session launches Quoth on login. It is
named after the application id because startup-application managers key off the
desktop id, and the spec's Hidden=true override only works for same-named files.

Inside a Flatpak that path is the sandbox's own config dir, which the session never
reads, so there the entry is the Background portal's to write: it puts the right
`flatpak run` line on the host, with the user's consent.
"""

import shutil
from collections.abc import Callable
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib
from loguru import logger

from quoth import APP_ID, atomic_write, environment, paths, portal

DESKTOP_FILENAME = f"{APP_ID}.desktop"

# A login start opens no window, since nobody at the desktop asked for one.
_DESKTOP_ENTRY = f"""[Desktop Entry]
Type=Application
Name=Quoth
Comment=Private voice dictation
Exec=quoth --background
Icon={APP_ID}
Terminal=false
X-GNOME-Autostart-enabled=true
"""


def _desktop_path() -> Path:
    return paths.autostart_dir() / DESKTOP_FILENAME


class Autostart:
    """Keep the login entry in step with the latest choice on the main loop.

    `on_declined` receives True only when the desktop lacks the Background portal.
    """

    def __init__(self, on_declined: Callable[[bool], None] | None = None) -> None:
        self._on_declined = on_declined
        self._in_flight: bool | None = None
        self._pending: bool | None = None

    def set_enabled(self, enabled: bool) -> None:
        """Apply a native choice immediately or let the desktop finish its prompt."""
        if not environment.in_flatpak():
            _set_native(enabled)
            return
        if self._in_flight is not None:
            # Even the same choice can be a retry of a prompt about to be declined.
            self._pending = enabled
            return
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        except GLib.Error as error:
            logger.warning("Autostart portal: no session bus ({})", error.message)
            return
        self._in_flight = enabled
        # The portal writes `flatpak run --command=quoth <app id> --background`.
        portal.request(
            bus,
            "org.freedesktop.portal.Background",
            "RequestBackground",
            lambda options: GLib.Variant("(sa{sv})", ("", options)),
            {
                "reason": GLib.Variant("s", "Start Quoth when you log in"),
                "autostart": GLib.Variant("b", enabled),
                "dbus-activatable": GLib.Variant("b", False),
                "commandline": GLib.Variant("as", ["quoth", "--background"]),
            },
            None,
            self._on_done,
        )

    def _on_done(self, outcome: dict | GLib.Error) -> None:
        enabled, self._in_flight = self._in_flight, None
        if self._pending is not None:
            pending, self._pending = self._pending, None
            self.set_enabled(pending)
            return
        if isinstance(outcome, GLib.Error):
            # The portal lacks the interface when no backend implements it, as on
            # COSMIC, Sway and Hyprland.
            if portal.lacks(outcome, "org.freedesktop.portal.Background"):
                logger.warning(
                    "Autostart portal: this desktop has no Background portal"
                )
                if self._on_declined:
                    self._on_declined(True)
                return
            if not outcome.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                logger.warning("Autostart portal unavailable: {}", outcome.message)
                return
            accepted = False  # the user cancelled, or background use is denied
        else:
            # The portal drops the entry on any successful answer to a disable.
            accepted = outcome.get("autostart", False) or not enabled
        if accepted:
            logger.info("Autostart {} via portal", "enabled" if enabled else "disabled")
            return
        logger.info("Autostart portal declined: wanted {}", enabled)
        if self._on_declined:
            self._on_declined(False)


def _set_native(enabled: bool) -> None:
    """Leave an entry the desktop has switched off as the desktop left it."""
    path = _desktop_path()
    try:
        if enabled:
            atomic_write.write_text(path, _DESKTOP_ENTRY)
            logger.info("Autostart enabled ({})", path)
            # The entry runs `quoth` from PATH, where a uv, pipx or source install may
            # not be at login.
            logger.debug("Autostart command resolves to {}", shutil.which("quoth"))
        elif is_enabled():
            path.unlink()
            logger.info("Autostart disabled ({})", path)
    except OSError as e:
        logger.error(
            "Autostart {} failed ({}): {}", "enable" if enabled else "disable", path, e
        )


def is_enabled() -> bool:
    """Whether the native autostart entry exists and the desktop has not turned it off.

    Desktops switch an entry off in place, with `Hidden=true` or GNOME's
    `X-GNOME-Autostart-enabled=false`. Inside a Flatpak the entry is the portal's, on
    the host, and not visible from here: the config is the record.
    """
    entry = GLib.KeyFile()
    try:
        entry.load_from_file(str(_desktop_path()), GLib.KeyFileFlags.NONE)
    except GLib.Error:
        return False
    return not _flag(entry, "Hidden", False) and _flag(
        entry, "X-GNOME-Autostart-enabled", True
    )


def _flag(entry: GLib.KeyFile, key: str, default: bool) -> bool:
    try:
        return entry.get_boolean(GLib.KEY_FILE_DESKTOP_GROUP, key)
    except GLib.Error:
        return default
