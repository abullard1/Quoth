# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Tests for `shortcut_setup`: desktop-managed shortcuts and manual toggle setup."""

import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from gi.repository import GLib

from quoth import APP_ID, environment, shortcut_setup
from tests.support import settle, wait_until


class TestToggleCommand:
    def test_flatpak_form(self):
        with patch.object(environment, "in_flatpak", return_value=True):
            assert shortcut_setup.toggle_command() == [
                "flatpak",
                "run",
                APP_ID,
                "--toggle",
            ]
            assert shortcut_setup.toggle_command_str() == (
                f"flatpak run {APP_ID} --toggle"
            )

    def test_native_form(self):
        with patch.object(environment, "in_flatpak", return_value=False):
            assert shortcut_setup.toggle_command() == ["quoth", "--toggle"]


_KDE = [["systemsettings", "kcm_keys"], ["systemsettings5", "kcm_keys"]]


class TestShortcutSettings:
    # Launchers are tried deepest page first, and a failure is reported once.
    @pytest.mark.parametrize(
        ("desktop", "launchers"),
        [
            (
                "pop:COSMIC",
                [
                    ["cosmic-settings", "keyboard", "shortcuts", "custom"],
                    ["cosmic-settings", "keyboard"],
                ],
            ),
            # GNOME ignores a page name after the panel's, so none is passed.
            ("ubuntu:GNOME", [["gnome-control-center", "keyboard"]]),
            (
                "X-Cinnamon",
                [
                    ["cinnamon-settings", "keyboard", "--tab=shortcuts"],
                    ["cinnamon-settings", "keyboard"],
                ],
            ),
            ("KDE", _KDE),
            ("plasma", _KDE),
        ],
    )
    # The Flatpak opens the host's settings; the sandbox has none.
    @pytest.mark.parametrize("flatpak", [False, True])
    def test_tries_each_page_in_turn(self, monkeypatch, desktop, launchers, flatpak):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
        monkeypatch.setattr(environment, "in_flatpak", lambda: flatpak)
        spawned, failed = [], []

        def refuse(argv, _flags):
            spawned.append(argv)
            raise GLib.Error("missing")

        with patch.object(shortcut_setup.Gio.Subprocess, "new", side_effect=refuse):
            shortcut_setup.open_keyboard_settings(lambda: failed.append(True))
        host = ["flatpak-spawn", "--host"] if flatpak else []
        assert spawned == [host + argv for argv in launchers]
        assert failed == [True]
        assert shortcut_setup.has_keyboard_settings()

    # A name that merely contains another desktop's is not that desktop.
    @pytest.mark.parametrize("desktop", ["sway", "Hyprland", "", "mygnome"])
    def test_none_without_a_settings_app(self, monkeypatch, desktop):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
        assert not shortcut_setup.has_keyboard_settings()


class TestSetupSteps:
    # The snippets avoid Pause, the native hotkey, so a desktop binding and a native
    # listener that starts later never both toggle on one press.
    @pytest.fixture(autouse=True)
    def _native(self, monkeypatch):
        monkeypatch.setattr(environment, "in_flatpak", lambda: False)

    def test_hyprland_gives_the_lua_and_the_conf_form(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "Hyprland")
        steps = shortcut_setup.setup_steps()
        lua = 'hl.bind("SUPER + SHIFT + D", hl.dsp.exec_cmd("quoth --toggle"))'
        assert "hyprland.lua" in steps and lua in steps
        assert "hyprland.conf" in steps
        assert "bind = SUPER SHIFT, D, exec, quoth --toggle" in steps
        assert "Pause" not in steps

    def test_sway_binds_a_free_key_once_per_press(self, monkeypatch):
        # Super+D is the stock launcher; a held key must not toggle repeatedly.
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "sway")
        steps = shortcut_setup.setup_steps()
        assert "bindsym --no-repeat Mod4+Shift+d exec quoth --toggle" in steps
        assert "Pause" not in steps

    @pytest.mark.parametrize("flatpak", [False, True])
    def test_gui_desktop_walks_through_its_own_page(self, monkeypatch, flatpak):
        monkeypatch.setattr(environment, "in_flatpak", lambda: flatpak)
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "COSMIC")
        steps = shortcut_setup.setup_steps()
        assert "In Custom shortcuts" in steps

    def test_unknown_generic(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        steps = shortcut_setup.setup_steps()
        assert "custom shortcut" in steps.lower()

    @pytest.mark.parametrize(
        ("desktop", "snippet"), [("swayfx", "bindsym"), ("hyprland-git", "hyprland")]
    )
    def test_a_name_containing_another_is_not_that_desktop(
        self, monkeypatch, desktop, snippet
    ):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
        assert snippet not in shortcut_setup.setup_steps()


def _settle_for(seconds: float) -> None:
    """Run the main loop for `seconds`, for outcomes that must not happen."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        settle()
        time.sleep(0.01)


class TestOpenKeyboardSettings:
    """Real host processes stand in for the settings apps."""

    @pytest.fixture(autouse=True)
    def _native(self, monkeypatch):
        monkeypatch.setattr(environment, "in_flatpak", lambda: False)
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "COSMIC")

    def _launchers(self, monkeypatch, *launchers):
        monkeypatch.setitem(
            shortcut_setup._SHORTCUT_SETTINGS,
            "cosmic",
            shortcut_setup._ShortcutSettings(launchers, "steps"),
        )

    def test_falls_back_when_the_deep_page_is_rejected(self, monkeypatch, tmp_path):
        # An older COSMIC exits at once with status 2 for the Custom shortcuts page.
        opened = tmp_path / "opened"
        self._launchers(monkeypatch, ("sh", "-c", "exit 2"), ("touch", str(opened)))
        failed = []
        shortcut_setup.open_keyboard_settings(lambda: failed.append(True))
        wait_until(opened.exists)
        assert not failed

    def test_a_late_error_is_the_settings_apps_own(self, monkeypatch, tmp_path):
        # A window that was open for a while is not relaunched one page higher.
        opened = tmp_path / "opened"
        monkeypatch.setattr(shortcut_setup, "_LAUNCH_GRACE_S", 0.0)
        self._launchers(monkeypatch, ("false",), ("touch", str(opened)))
        failed = []
        shortcut_setup.open_keyboard_settings(lambda: failed.append(True))
        _settle_for(1.0)
        assert not failed and not opened.exists()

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
    assert unnamed.title and unnamed.ready
    assert view.can_configure == (version >= 2)
    assert bool(view.action) == view.can_configure


@pytest.mark.parametrize("version", [1, 2])
def test_portal_shortcut_without_a_key_points_to_the_desktop(monkeypatch, version):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    view = shortcut_setup.portal_presentation(
        SimpleNamespace(status="needs-key", binding="", version=version)
    )
    assert view.title
    assert "your desktop's keyboard settings" in view.description
    assert not view.ready and not view.manual
    assert view.can_configure == (version >= 2)
    assert bool(view.action) == view.can_configure


@pytest.mark.parametrize(
    ("desktop", "place"),
    [
        ("ubuntu:GNOME", "Settings → Apps → Quoth → Global Shortcuts."),
        ("Hyprland", "bind = SUPER SHIFT, D, global, dev.quoth.Quoth:toggle-dictation"),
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


@pytest.mark.parametrize(
    "status",
    ["checking", "unbound", "requesting", "denied", "closed", "error", "unavailable"],
)
def test_portal_setup_actions_follow_status(status):
    view = shortcut_setup.portal_presentation(SimpleNamespace(status=status))
    assert view.title and view.description
    assert not view.ready
    assert view.manual == (status == "unavailable")
    assert view.can_configure == (status in {"unbound", "denied", "closed", "error"})
