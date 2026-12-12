# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Tests for `autostart`."""

import os
import resource
import signal
from pathlib import Path

import pytest
from gi.repository import GLib

from quoth import autostart


def _desktop_file():
    return Path(os.environ["XDG_CONFIG_HOME"], "autostart", autostart.DESKTOP_FILENAME)


def test_enable_writes_desktop_file(monkeypatch, caplog):
    monkeypatch.setattr(autostart.shutil, "which", lambda name: f"/opt/bin/{name}")
    autostart.Autostart().set_enabled(True)
    desktop = _desktop_file()
    assert desktop.exists()
    assert "Exec=quoth --background\n" in desktop.read_text()
    assert autostart.is_enabled() is True
    # Whether the entry's command is found is the first question when it does nothing.
    assert caplog.messages[-1] == "Autostart command resolves to /opt/bin/quoth"


def test_disable_removes_desktop_file():
    autostart.Autostart().set_enabled(True)
    autostart.Autostart().set_enabled(False)
    assert not _desktop_file().exists()
    assert autostart.is_enabled() is False


@pytest.mark.parametrize("switch", ["Hidden=true", "X-GNOME-Autostart-enabled=false"])
def test_an_entry_the_desktop_switched_off_reads_as_off(switch):
    autostart.Autostart().set_enabled(True)
    desktop = _desktop_file()
    desktop.write_text(
        desktop.read_text().replace("X-GNOME-Autostart-enabled=true", switch)
    )
    assert autostart.is_enabled() is False


def test_disable_leaves_an_entry_the_desktop_switched_off():
    autostart.Autostart().set_enabled(True)
    desktop = _desktop_file()
    desktop.write_text(desktop.read_text() + "Hidden=true\n")
    autostart.Autostart().set_enabled(False)
    assert "Hidden=true" in desktop.read_text()


def test_disable_when_absent_is_noop():
    autostart.Autostart().set_enabled(False)  # should not raise
    assert autostart.is_enabled() is False


def test_set_enabled_swallows_and_logs_oserror(caplog):
    # A filesystem failure (here a plain file where the autostart dir must be) is
    # logged and swallowed, so a launch-at-login toggle can't crash the app.
    autostart_dir = _desktop_file().parent
    autostart_dir.parent.mkdir()
    autostart_dir.write_text("not a directory")

    caplog.set_level("ERROR")
    autostart.Autostart().set_enabled(True)  # must not raise

    [record] = caplog.records
    assert "Autostart enable failed" in record.getMessage()
    assert record.exc_info is None


def test_a_write_cut_short_leaves_no_entry():
    # The disk fills partway through the entry; half an entry would read as enabled.
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    previous = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(
        resource.RLIMIT_FSIZE, (autostart._DESKTOP_ENTRY.index("Exec="), hard)
    )
    try:
        autostart.Autostart().set_enabled(True)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
        signal.signal(signal.SIGXFSZ, previous)

    assert autostart.is_enabled() is False
    assert list(_desktop_file().parent.iterdir()) == []


# GDBus's reply when the portal exports no Background interface, as on COSMIC.
_NO_BACKGROUND_PORTAL = (
    "org.freedesktop.DBus.Error.UnknownMethod",
    "No such interface “org.freedesktop.portal.Background”",
)


class TestFlatpakPortal:
    """The Background portal request and how its answer is read."""

    @pytest.fixture
    def desktop(self, fake_portal, monkeypatch):
        client = fake_portal.client()
        monkeypatch.setattr(autostart.environment, "in_flatpak", lambda: True)
        monkeypatch.setattr(autostart.Gio, "bus_get_sync", lambda _type: client)
        fake_portal.quoth = client
        return fake_portal

    @pytest.mark.parametrize("enabled", [True, False])
    def test_request_carries_the_autostart_wish(self, desktop, enabled):
        autostart.Autostart().set_enabled(enabled)
        call = desktop.wait_for("RequestBackground")
        parent, options = call.params
        assert call.interface == "org.freedesktop.portal.Background"
        assert parent == ""
        assert options["commandline"] == ["quoth", "--background"]
        assert options["autostart"] is enabled
        assert options["dbus-activatable"] is False

    @pytest.mark.parametrize(
        ("enabled", "answer", "declined"),
        [
            (True, {"autostart": True}, []),
            (True, {"autostart": False, "background": True}, [False]),
            (True, {}, [False]),
            (False, {"background": False}, []),
            (True, 1, [False]),
            (False, 1, [False]),
            (True, 2, []),
            (True, _NO_BACKGROUND_PORTAL, [True]),
            (False, _NO_BACKGROUND_PORTAL, [True]),
        ],
    )
    def test_only_an_actual_decline_is_reported(
        self, desktop, enabled, answer, declined
    ):
        if isinstance(answer, tuple):
            desktop.failures["RequestBackground"] = answer
        reported = []
        autostart.Autostart(reported.append).set_enabled(enabled)
        call = desktop.wait_for("RequestBackground")
        if isinstance(answer, int):
            desktop.answer(call, answer)
        elif isinstance(answer, dict):
            results = {key: GLib.Variant("b", value) for key, value in answer.items()}
            desktop.answer(call, results=results)
        desktop.roundtrip(desktop.quoth)
        assert reported == declined

    @pytest.mark.parametrize("reply", [0, 1, 2, _NO_BACKGROUND_PORTAL])
    @pytest.mark.parametrize("retry", [False, True])
    def test_a_pending_choice_waits_for_the_prompt_and_supersedes_its_reply(
        self, desktop, reply: int | tuple[str, str], retry: bool
    ) -> None:
        reported = []
        login = autostart.Autostart(reported.append)
        if isinstance(reply, tuple):
            desktop.failures["RequestBackground"] = reply
        login.set_enabled(True)
        login.set_enabled(False)
        if retry:
            login.set_enabled(True)
        first = desktop.wait_for("RequestBackground")
        if isinstance(reply, int):
            desktop.roundtrip(desktop.quoth)
            assert desktop.calls_to("RequestBackground") == [first]
            desktop.answer(first, reply, {"autostart": GLib.Variant("b", True)})
        latest = desktop.wait_for("RequestBackground", 2)
        assert latest.options["autostart"] is retry
        if isinstance(reply, int):
            desktop.answer(latest, 1)
        desktop.roundtrip(desktop.quoth)
        assert reported == [isinstance(reply, tuple)]

    def test_host_path_never_reports_a_decline(self):
        autostart_dir = _desktop_file().parent
        autostart_dir.parent.mkdir()
        autostart_dir.write_text("not a directory")
        declined = []
        autostart.Autostart(declined.append).set_enabled(True)
        assert declined == []

    def test_no_bus_is_logged_not_raised(self, desktop, monkeypatch, caplog):
        def no_bus(_type):
            raise GLib.Error("no bus")

        monkeypatch.setattr(autostart.Gio, "bus_get_sync", no_bus)
        caplog.set_level("WARNING")
        autostart.Autostart().set_enabled(True)  # must not raise
        assert desktop.calls == []
        assert [r.levelname for r in caplog.records] == ["WARNING"]
