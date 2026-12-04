# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Tests for `shortcut_setup`: desktop-managed shortcuts and manual toggle setup."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from quoth import APP_ID, environment, shortcut_setup
from tests.support import wait_until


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


class TestHasKeyboardSettings:
    # A name that merely contains another desktop's is not that desktop.
    @pytest.mark.parametrize(
        ("desktop", "offered"),
        [
            ("pop:COSMIC", True),
            ("ubuntu:GNOME", True),
            ("X-Cinnamon", True),
            ("KDE", True),
            ("sway", False),
            ("Hyprland", False),
            ("", False),
            ("mygnome", False),
        ],
    )
    def test_only_where_the_desktop_has_a_settings_app(
        self, monkeypatch, desktop, offered
    ):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
        assert shortcut_setup.has_keyboard_settings() is offered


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

    def test_gui_desktop_walks_through_its_own_page(self, monkeypatch):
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
