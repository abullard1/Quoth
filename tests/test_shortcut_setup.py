# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Tests for `shortcut_setup`: desktop-managed shortcuts and manual toggle setup."""

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from gi.repository import Gio, GLib, Gtk

from quoth import APP_ID, environment, hotkey_capture, shortcut_setup
from quoth.trigger import PUSH_TO_HOLD
from tests.support import wait_until

_SERVICE_TEMPLATE = Path(__file__).parents[1] / "data" / "dev.quoth.Quoth.service.in"


def test_the_setup_copy():
    assert shortcut_setup.OPEN_SETTINGS_LABEL == "Copy command and open settings"
    assert shortcut_setup.KEYBOARD_SETTINGS_FAILED_MSG == (
        "Couldn't open settings. The command is copied: add it as a custom shortcut "
        "by hand."
    )
    assert shortcut_setup.COMMAND_NOTE == (
        "If Quoth isn't running, the command only starts it"
    )


@pytest.mark.skipif(shutil.which("gapplication") is None, reason="needs gapplication")
class TestServiceFile:
    @pytest.fixture
    def bus_services(self, tmp_path):
        # The rendered service file; its Exec runs a `quoth` that marks its start.
        self.started = tmp_path / "started"
        bindir = tmp_path / "bin"
        bindir.mkdir()
        quoth = bindir / "quoth"
        quoth.write_text(
            f'#!/bin/sh\ntouch {self.started}\nexec {sys.executable} -m quoth "$@"\n'
        )
        quoth.chmod(0o755)
        services = tmp_path / "services"
        services.mkdir()
        (services / "dev.quoth.Quoth.service").write_text(
            _SERVICE_TEMPLATE.read_text().replace("@BINDIR@", str(bindir))
        )
        return services

    def test_the_shortcut_command_starts_quoth(self, display, private_bus):
        # With no instance running, the bus runs the service file's Exec line and hands
        # the new instance the action. `quit` stands in for `toggle`, which would start
        # dictation, so the instance it started exits on its own.
        env = {**os.environ, "DBUS_SESSION_BUS_ADDRESS": private_bus}
        command = shlex.split(shortcut_setup.TOGGLE_COMMAND)
        assert command[-1] == "toggle"
        result = subprocess.run(
            [*command[:-1], "quit"], env=env, capture_output=True, text=True, timeout=60
        )
        assert result.returncode == 0, result.stderr
        assert self.started.exists()
        bus = Gio.DBusConnection.new_for_address_sync(
            private_bus,
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None,
            None,
        )
        # The started instance quits, so its name leaves the bus.
        wait_until(
            lambda: (
                not bus.call_sync(
                    "org.freedesktop.DBus",
                    "/org/freedesktop/DBus",
                    "org.freedesktop.DBus",
                    "NameHasOwner",
                    GLib.Variant("(s)", ("dev.quoth.Quoth",)),
                    None,
                    Gio.DBusCallFlags.NONE,
                    -1,
                    None,
                ).unpack()[0]
            ),
            timeout=15,
        )


class TestManualSetup:
    # The snippets avoid Pause, the native hotkey, so a desktop binding and a native
    # listener that starts later never both toggle on one press.
    def test_hyprland_gives_the_lua_and_the_conf_form(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "Hyprland")
        lua = 'hl.bind("SUPER + SHIFT + D", hl.dsp.exec_cmd("gapplication action dev.quoth.Quoth toggle"))'
        setup = shortcut_setup.manual_setup()
        assert [(line.text, line.caption) for line in setup.lines] == [
            (lua, "hyprland.lua"),
            (
                "bind = SUPER SHIFT, D, exec, gapplication action dev.quoth.Quoth toggle",
                "hyprland.conf, before 0.57",
            ),
        ]
        assert "one of these lines" in setup.steps

    def test_sway_binds_a_free_key_once_per_press(self, monkeypatch):
        # Super+D is the stock launcher; a held key must not toggle repeatedly.
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "sway")
        setup = shortcut_setup.manual_setup()
        assert [(line.text, line.caption) for line in setup.lines] == [
            (
                "bindsym --no-repeat Mod4+Shift+d exec gapplication action dev.quoth.Quoth toggle",
                "Sway config",
            )
        ]
        assert "this line" in setup.steps

    # A settings app's one control copies the command, so no line repeats it. A name
    # that merely contains another desktop's is not that desktop.
    @pytest.mark.parametrize(
        ("desktop", "settings_app"),
        [
            ("pop:COSMIC", True),
            ("ubuntu:GNOME", True),
            ("X-Cinnamon", True),
            ("KDE", True),
            ("plasma", True),
            ("", False),
            ("mygnome", False),
        ],
    )
    def test_a_settings_app_takes_the_place_of_the_command_line(
        self, monkeypatch, desktop, settings_app
    ):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
        setup = shortcut_setup.manual_setup()
        assert bool(setup.launchers) is settings_app
        lines = [line.text for line in setup.lines]
        assert lines == ([] if settings_app else [shortcut_setup.TOGGLE_COMMAND])

    def test_steps_say_why_the_command_cannot_hold(self, monkeypatch):
        # Settings drops the input mode here, so the steps must say why.
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "Hyprland")
        steps = shortcut_setup.manual_setup().steps
        assert hotkey_capture.MODE_LABELS[PUSH_TO_HOLD] in steps

    @pytest.mark.parametrize(
        ("desktop", "snippet"), [("swayfx", "bindsym"), ("hyprland-git", "hyprland")]
    )
    def test_a_name_containing_another_is_not_that_desktop(
        self, monkeypatch, desktop, snippet
    ):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
        assert snippet not in str(shortcut_setup.manual_setup().lines)


class TestOpenKeyboardSettings:
    @pytest.fixture
    def flatpak(self):
        return False

    @pytest.fixture
    def opened(self, monkeypatch, tmp_path, flatpak):
        """Each launch's arguments, logged by a stand-in `cosmic-settings` on the host.

        Like COSMIC 1.9, it exits with status 2 for the Custom shortcuts page. PATH
        holds only the stand-ins, so in the Flatpak only `flatpak-spawn --host` reaches
        it.
        """
        log = tmp_path / "opened"
        host, sandbox = tmp_path / "host", tmp_path / "sandbox"
        scripts = {
            host / "cosmic-settings": f'echo "$*" >> {log}\n[ "$#" -eq 1 ] || exit 2',
            sandbox / "flatpak-spawn": (
                f'[ "$1" = --host ] || exit 1\nshift\nexport PATH={host}\nexec "$@"'
            ),
        }
        for tool, body in scripts.items():
            tool.parent.mkdir(exist_ok=True)
            tool.write_text(f"#!/bin/sh\n{body}\n")
            tool.chmod(0o755)
        monkeypatch.setattr(environment, "in_flatpak", lambda: flatpak)
        monkeypatch.setenv("PATH", str(sandbox if flatpak else host))
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "COSMIC")
        return log

    # The Flatpak opens the host's settings; the sandbox has none.
    @pytest.mark.parametrize("flatpak", [False, True])
    def test_falls_back_when_the_deep_page_is_rejected(self, opened, flatpak):
        failed = []
        shortcut_setup.open_keyboard_settings(lambda: failed.append(True))
        wait_until(lambda: opened.exists() and opened.read_text().count("\n") == 2)
        assert opened.read_text().splitlines() == [
            "keyboard shortcuts custom",
            "keyboard",
        ]
        assert not failed

    def test_a_late_error_is_the_settings_apps_own(self, monkeypatch, opened):
        # A window that was open for a while is not relaunched one page higher.
        monkeypatch.setattr(shortcut_setup, "_LAUNCH_GRACE_S", 0.0)
        failed = []
        shortcut_setup.open_keyboard_settings(lambda: failed.append(True))
        with pytest.raises(AssertionError, match="timed out"):
            wait_until(
                lambda: (
                    failed or (opened.exists() and opened.read_text().count("\n") > 1)
                ),
                timeout=1.0,
            )
        assert opened.read_text().splitlines() == ["keyboard shortcuts custom"]

    def test_without_a_settings_app_it_fails_at_once(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "sway")
        failed = []
        shortcut_setup.open_keyboard_settings(lambda: failed.append(True))
        assert failed == [True]


@pytest.mark.parametrize("version", [1, 2])
def test_portal_binding_is_desktop_authority(version):
    view = shortcut_setup.portal_presentation(
        SimpleNamespace(status="ready", binding="Super+D", version=version)
    )
    assert view.title == "Super+D"
    assert view.ready and not view.manual
    unnamed = shortcut_setup.portal_presentation(
        SimpleNamespace(status="ready", binding="", version=version)
    )
    assert unnamed.title and unnamed.ready and not unnamed.key
    assert bool(view.action) == (version >= 2)


@pytest.mark.parametrize(
    ("desktop", "description", "accelerators"),
    [
        # GNOME puts GTK accelerators in a sentence; KDE sends its own labels.
        ("GNOME", "Press <Control><Alt>d", ["<Control><Alt>d"]),
        (
            "ubuntu:GNOME",
            "Press <Super>space or <Shift>F9",
            ["<Super>space", "<Shift>F9"],
        ),
        ("GNOME", "Pulse F8 o F9", ["F8", "F9"]),
        ("KDE", "Meta+Volume Up", []),
        ("KDE", "Media Next", []),
    ],
)
def test_portal_key_reads_as_its_key_labels(
    monkeypatch, desktop, description, accelerators
):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
    view = shortcut_setup.portal_presentation(
        SimpleNamespace(status="ready", binding=description, version=2)
    )
    # GTK translates its labels, so they are built here rather than spelled out.
    labels = [
        Gtk.accelerator_get_label(*Gtk.accelerator_parse(a)[1:]) for a in accelerators
    ]
    assert view.title == view.key == (" or ".join(labels) or description)


@pytest.mark.parametrize("version", [1, 2])
def test_portal_shortcut_without_a_key_points_to_the_desktop(monkeypatch, version):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    view = shortcut_setup.portal_presentation(
        SimpleNamespace(status="needs-key", binding="", version=version)
    )
    assert view.title
    assert "your desktop's keyboard settings" in view.description
    assert not view.ready and not view.manual
    assert bool(view.action) == (version >= 2)


@pytest.mark.parametrize(
    ("desktop", "place"),
    [
        ("ubuntu:GNOME", "Settings → Apps → Quoth → Global Shortcuts."),
        ("Hyprland", "your Hyprland config"),
        ("KDE", "your desktop's keyboard settings."),
        # A name that only contains another desktop's is not that desktop.
        ("GNOME-Classic", "your desktop's keyboard settings."),
        ("hyprland-git", "your desktop's keyboard settings."),
    ],
)
def test_portal_key_steps_name_where_the_desktop_keeps_them(
    monkeypatch, desktop, place
):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
    for status in ("needs-key", "ready"):
        view = shortcut_setup.portal_presentation(
            SimpleNamespace(status=status, binding="", version=1)
        )
        assert place in view.description


@pytest.mark.parametrize("status", ["needs-key", "ready"])
def test_hyprland_portal_lines_give_the_global_shortcut_a_key(monkeypatch, status):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "Hyprland")
    view = shortcut_setup.portal_presentation(
        SimpleNamespace(status=status, binding="", version=1)
    )
    name = f"{APP_ID}:toggle-dictation"
    assert [line.text for line in view.lines] == [
        f'hl.bind("SUPER + SHIFT + D", hl.dsp.global("{name}"))',
        f"bind = SUPER SHIFT, D, global, {name}",
    ]
    assert set(view.lines) <= set(shortcut_setup.portal_setup_lines())
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    assert not shortcut_setup.portal_presentation(
        SimpleNamespace(status=status, binding="", version=1)
    ).lines


@pytest.mark.parametrize(
    "status",
    ["checking", "unbound", "requesting", "denied", "closed", "error", "unavailable"],
)
def test_portal_setup_actions_follow_status(monkeypatch, status):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
    view = shortcut_setup.portal_presentation(SimpleNamespace(status=status))
    assert view.title and view.description
    assert not view.ready
    assert view.manual == (status == "unavailable")
    # Where no settings app copies the command, only binding by hand leaves a line.
    assert bool(view.lines) == view.manual
    assert bool(view.action) == (status in {"unbound", "denied", "closed", "error"})
