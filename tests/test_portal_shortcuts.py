# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Tests for `quoth.portal_shortcuts`, the app-owned GlobalShortcuts portal session."""

import pytest
from gi.repository import GLib

from quoth import environment
from quoth.portal_shortcuts import SHORTCUT_ID, PortalShortcuts
from tests.support import wait_until

_owners = []


@pytest.fixture(autouse=True)
def _outside_plasma_5(monkeypatch):
    monkeypatch.delenv("KDE_SESSION_VERSION", raising=False)


@pytest.fixture(autouse=True)
def _close_sessions(fake_portal):
    # Before the portal leaves the bus, which a live session would take for a restart.
    yield
    while _owners:
        _owners.pop().close()


def assignment(shortcut_id=SHORTCUT_ID, trigger="F13"):
    return (
        shortcut_id,
        {
            "description": GLib.Variant("s", "Start or stop dictation"),
            "trigger_description": GLib.Variant("s", trigger),
        },
    )


def _shortcuts(assignments):
    return GLib.Variant("a(sa{sv})", list(assignments))


class Harness:
    """A `PortalShortcuts` on its own connection, with the portal's answers by hand."""

    def __init__(self, fake_portal):
        self.desktop = fake_portal
        self.bus = fake_portal.client()
        self.name = self.bus.get_unique_name()
        self.session = None
        self.events = []
        self.owner = PortalShortcuts(
            lambda: self.events.append("pressed"),
            lambda: self.events.append("released"),
            lambda: self.events.append(f"lost:{self.owner.status}"),
            connect=lambda _cancellable, callback: callback(None, None),
            connect_finish=lambda _result: self.bus,
        )
        _owners.append(self.owner)

    def calls_to(self, method):
        return [c for c in self.desktop.calls_to(method) if c.sender == self.name]

    def calls_to_any(self):
        return [c for c in self.desktop.calls if c.sender == self.name]

    def last(self, method, count=1):
        wait_until(lambda: len(self.calls_to(method)) >= count)
        return self.calls_to(method)[-1]

    def sync(self):
        self.desktop.roundtrip(self.bus)

    def start(self, version=2, *, restore=False):
        self.desktop.version = version
        self.owner.start(restore=restore)

    def settled(self):
        wait_until(lambda: self.owner.status != "checking")

    def create(self, count=1):
        self.session = self.desktop.open_session(self.last("CreateSession", count))
        self.sync()

    def bind(self, outcome, count=1):
        """Answer a bind with assignments, or with a Response code."""
        call = self.last("BindShortcuts", count)
        if isinstance(outcome, int):
            self.desktop.answer(call, outcome)
        else:
            self.desktop.answer(call, results={"shortcuts": _shortcuts(outcome)})
        self.sync()

    def configured(self, error=None):
        self.desktop.reply(self.last("ConfigureShortcuts"), error)
        self.sync()

    def ready(self, assignments=(), *, version=2):
        assignments = list(assignments)
        self.start(version, restore=bool(assignments))
        self.create()
        if assignments:
            self.bind(assignments)

    def emit(self, name, shortcut_id, timestamp=1, session=None):
        params = (session or self.session, shortcut_id, timestamp, {})
        self.desktop.emit(self.name, name, GLib.Variant("(osta{sv})", params))
        self.sync()

    def emit_changed(self, assignments, session=None):
        params = (session or self.session, list(assignments))
        self.desktop.emit(
            self.name, "ShortcutsChanged", GLib.Variant("(oa(sa{sv}))", params)
        )
        self.sync()

    def emit_closed(self, session=None):
        self.desktop.close_session(session or self.session, self.name)
        self.sync()

    @property
    def bind_calls(self):
        return self.calls_to("BindShortcuts")

    @property
    def configure_calls(self):
        return self.calls_to("ConfigureShortcuts")

    @property
    def closed_sessions(self):
        unique = self.name.removeprefix(":").replace(".", "_")
        return [p for p in self.desktop.closed if f"/session/{unique}/" in p]


def test_start_restores_only_when_prior_user_intent_requests_it(fake_portal):
    harness = Harness(fake_portal)
    changes = []
    harness.owner.subscribe(lambda: changes.append(harness.owner.status))

    harness.ready([assignment(trigger="Super+Space")])

    assert harness.owner.version == 2
    assert harness.owner.status == "ready"
    assert harness.owner.binding == "Super+Space"
    assert len(harness.bind_calls) == 1
    assert harness.configure_calls == []
    assert changes[-1] == "ready"

    fresh = Harness(fake_portal)
    fresh.ready()
    assert fresh.owner.status == "unbound"
    assert fresh.bind_calls == []


def test_the_bind_request_names_the_shortcut_on_the_created_session(fake_portal):
    harness = Harness(fake_portal)
    harness.start(restore=True)
    assert harness.last("CreateSession").options["session_handle_token"].isidentifier()

    harness.create()
    session, shortcuts, parent, _options = harness.last("BindShortcuts").params

    assert session == harness.session
    assert shortcuts == [
        (
            SHORTCUT_ID,
            {"description": "Start or stop dictation", "preferred_trigger": ""},
        )
    ]
    assert parent == ""


def test_only_the_owned_shortcut_dispatches_press_and_release(fake_portal):
    harness = Harness(fake_portal)
    harness.ready([assignment()])

    harness.emit("Activated", "someone-else", 1)
    harness.emit("Activated", SHORTCUT_ID, 2, session="/another/session")
    harness.emit("Activated", SHORTCUT_ID, 3)
    harness.emit("Activated", SHORTCUT_ID, 4)
    harness.emit("Deactivated", "someone-else", 5)
    harness.emit("Deactivated", SHORTCUT_ID, 6)

    assert harness.events == ["pressed", "released"]


@pytest.mark.parametrize(
    ("error", "message", "status"),
    [
        ("org.freedesktop.DBus.Error.UnknownInterface", "absent", "unavailable"),
        (
            "org.freedesktop.DBus.Error.InvalidArgs",
            "No such interface “org.freedesktop.portal.GlobalShortcuts”",
            "unavailable",
        ),
        ("org.freedesktop.DBus.Error.NoReply", "timed out", "error"),
    ],
    ids=["missing", "cosmic", "broken"],
)
def test_missing_interface_is_unavailable_but_other_probe_error_is_error(
    fake_portal, error, message, status
):
    fake_portal.version_error = (error, message)
    harness = Harness(fake_portal)
    harness.owner.start()
    harness.settled()
    assert harness.owner.status == status


def test_plasma_5_is_unavailable_although_it_has_the_portal(fake_portal, monkeypatch):
    monkeypatch.setenv("KDE_SESSION_VERSION", "5")
    harness = Harness(fake_portal)
    harness.start(version=1, restore=True)
    harness.settled()

    assert harness.owner.status == "unavailable"
    assert harness.calls_to("CreateSession") == []


def test_a_reply_without_a_session_handle_is_an_error(fake_portal):
    harness = Harness(fake_portal)
    harness.start(restore=True)
    fake_portal.answer(harness.last("CreateSession"))
    harness.settled()

    assert harness.owner.status == "error"
    assert harness.owner.configure() is True


def test_a_bind_reply_without_shortcuts_is_an_error(fake_portal):
    harness = Harness(fake_portal)
    harness.start(restore=True)
    harness.create()
    fake_portal.answer(harness.last("BindShortcuts"))
    harness.settled()

    assert harness.owner.status == "error"
    assert harness.owner.configure() is True


@pytest.mark.parametrize(("response", "status"), [(1, "denied"), (2, "error")])
def test_configure_binds_once_and_explicit_retry_follows_bind_failure(
    fake_portal, response, status
):
    harness = Harness(fake_portal)
    harness.ready()

    assert harness.owner.status == "unbound"
    assert harness.owner.configure() is True
    assert harness.owner.configure() is False
    assert harness.owner.status == "requesting"

    harness.bind(response)
    assert harness.owner.status == status
    assert len(harness.bind_calls) == 1
    assert len(harness.calls_to("CreateSession")) == 1

    first = harness.session
    assert harness.owner.configure() is True
    harness.create(count=2)
    assert harness.closed_sessions == [first]
    bind = harness.last("BindShortcuts", count=2)
    assert bind.params[0] == harness.session != first
    harness.bind([assignment(trigger="Ctrl+Space")], count=2)
    assert harness.owner.status == "ready"
    assert harness.owner.binding == "Ctrl+Space"


def test_version_two_reconfigures_but_version_one_guides_to_desktop_settings(
    fake_portal,
):
    modern = Harness(fake_portal)
    modern.ready([assignment()], version=2)
    assert modern.owner.configure() is True
    assert modern.last("ConfigureShortcuts").params == (modern.session, "", {})
    modern.configured()
    assert len(modern.bind_calls) == 1
    assert modern.owner.status == "ready"

    legacy = Harness(fake_portal)
    legacy.ready([assignment()], version=1)
    assert legacy.owner.configure() is False
    legacy.sync()
    assert legacy.configure_calls == []
    assert len(legacy.bind_calls) == 1
    assert legacy.owner.status == "ready"


def test_a_failed_reconfiguration_is_an_error(fake_portal):
    harness = Harness(fake_portal)
    harness.ready([assignment(trigger="F13")], version=2)
    assert harness.owner.configure() is True

    harness.configured(("org.freedesktop.DBus.Error.Failed", "no dialog"))

    assert harness.owner.status == "error"


@pytest.mark.parametrize(
    "assignments",
    # GNOME leaves a shortcut given no key out of a successful reply; KDE returns it
    # with an empty trigger.
    [[], [assignment(trigger="")]],
    ids=["gnome", "kde"],
)
def test_a_shortcut_accepted_without_a_key_is_configured_through_the_desktop(
    fake_portal, assignments
):
    harness = Harness(fake_portal)
    harness.ready()
    harness.owner.configure()
    harness.bind(assignments)
    assert harness.owner.status == "needs-key"
    assert harness.owner.binding == ""

    assert harness.owner.configure() is True
    harness.configured()
    assert len(harness.configure_calls) == 1
    assert harness.owner.status == "needs-key"

    harness.emit_changed([assignment(trigger="Pause")])
    assert harness.owner.status == "ready"
    assert harness.owner.binding == "Pause"
    assert harness.events == []

    legacy = Harness(fake_portal)
    legacy.ready([assignment(trigger="")], version=1)
    assert legacy.owner.status == "needs-key"
    assert legacy.owner.configure() is False


def test_a_press_proves_a_key_the_desktop_does_not_name(fake_portal):
    harness = Harness(fake_portal)
    harness.ready([assignment(trigger="")])
    assert harness.owner.status == "needs-key"
    seen = []
    harness.owner.subscribe(lambda: seen.append(harness.owner.status))

    harness.emit("Activated", SHORTCUT_ID)

    assert seen == ["ready"]
    assert harness.owner.binding == ""
    assert harness.events == ["pressed"]


def test_losing_the_binding_while_pressed_delivers_lost_once(fake_portal, caplog):
    harness = Harness(fake_portal)
    harness.ready([assignment()])
    harness.emit("Activated", SHORTCUT_ID)

    harness.emit_changed([])
    harness.emit_changed([])

    assert harness.owner.status == "unbound"
    assert harness.owner.binding == ""
    assert harness.events == ["pressed", "lost:unbound"]
    # The desktop dropping the shortcut is in the log, once.
    assert (
        caplog.messages.count("GlobalShortcuts shortcut no longer ready: unbound") == 1
    )
    assert caplog.messages[-2:] == [
        "GlobalShortcuts: status=unbound binding='' version=2",
        "GlobalShortcuts shortcut no longer ready: unbound",
    ]


def test_another_sessions_change_is_ignored(fake_portal):
    harness = Harness(fake_portal)
    harness.ready([assignment()])

    harness.emit_changed([], session="/another/session")

    assert harness.owner.status == "ready"
    assert harness.events == []


def test_changed_binding_retires_a_held_press_after_publishing_ready(fake_portal):
    harness = Harness(fake_portal)
    harness.ready([assignment()])
    harness.emit("Activated", SHORTCUT_ID)

    harness.emit_changed([assignment(trigger="Ctrl+Space")])

    assert harness.owner.status == "ready"
    assert harness.owner.binding == "Ctrl+Space"
    assert harness.events == ["pressed", "lost:ready"]


def test_external_session_close_cancels_a_held_press_and_stops_listening(
    fake_portal,
):
    harness = Harness(fake_portal)
    harness.ready([assignment()])
    harness.emit("Activated", SHORTCUT_ID)

    harness.emit_closed()
    harness.emit("Deactivated", SHORTCUT_ID)
    harness.emit("Activated", SHORTCUT_ID)

    assert harness.owner.status == "closed"
    assert harness.owner.binding == ""
    assert harness.events == ["pressed", "lost:closed"]
    assert harness.closed_sessions == []


def test_external_session_close_reports_loss_even_while_idle(fake_portal):
    harness = Harness(fake_portal)
    harness.ready([assignment()])

    harness.emit_closed()

    assert harness.owner.status == "closed"
    assert harness.events == ["lost:closed"]


def test_another_sessions_close_is_ignored(fake_portal):
    harness = Harness(fake_portal)
    harness.ready([assignment()])

    harness.emit_closed(session=harness.session + "_other")

    assert harness.owner.status == "ready"


def test_explicit_configure_restarts_after_a_session_failure(fake_portal):
    fake_portal.failures["CreateSession"] = (
        "org.freedesktop.DBus.Error.NoReply",
        "timed out",
    )
    harness = Harness(fake_portal)
    harness.start()
    harness.settled()
    assert harness.owner.status == "error"

    del fake_portal.failures["CreateSession"]
    assert harness.owner.configure() is True
    harness.create(count=2)

    assert harness.owner.status == "requesting"
    assert harness.last("BindShortcuts").params[0] == harness.session


def test_a_restarted_portal_gets_the_shortcut_bound_again(fake_portal):
    harness = Harness(fake_portal)
    harness.ready([assignment()])
    harness.emit("Activated", SHORTCUT_ID)

    fake_portal.restart()
    harness.create(count=2)
    harness.bind([assignment()], count=2)

    assert harness.owner.status == "ready"
    # The new portal hears Quoth's name before the session it makes.
    assert len(harness.calls_to("Register")) == 2
    # The held press can't be released by a portal that went away.
    assert harness.events == ["pressed", "lost:checking"]
    assert harness.last("BindShortcuts", 2).params[0] == harness.session


def test_a_portal_that_appears_later_gets_a_session(fake_portal):
    # At login Quoth can start before the portal, which then answers nothing.
    fake_portal.version_error = (
        "org.freedesktop.DBus.Error.ServiceUnknown",
        "The name is not activatable",
    )
    harness = Harness(fake_portal)
    harness.start(restore=True)
    harness.settled()
    assert harness.owner.status == "unavailable"

    fake_portal.version_error = None
    fake_portal.restart()
    harness.create()
    harness.bind([assignment()])

    assert harness.owner.status == "ready"


def test_a_portal_restart_leaves_a_declined_shortcut_unbound(fake_portal):
    harness = Harness(fake_portal)
    harness.start(restore=True)
    harness.create()
    harness.bind(1)
    assert harness.owner.status == "denied"

    fake_portal.restart()
    harness.create(count=2)

    assert harness.owner.status == "unbound"
    assert len(harness.bind_calls) == 1


def test_a_native_quoth_names_itself_before_it_probes(fake_portal):
    harness = Harness(fake_portal)
    harness.ready()

    (register,) = harness.calls_to("Register")
    assert register.params == ("dev.quoth.Quoth", {})
    # The portal names a connection at its first call, so nothing may come before.
    assert harness.calls_to_any()[0] is register


@pytest.mark.parametrize(
    ("message", "status"),
    [
        ("Connection already associated with an application ID", "unbound"),
        ("App info not found for 'dev.quoth.Quoth'", "unavailable"),
    ],
    ids=["named-already", "no-desktop-file"],
)
def test_a_name_the_portal_refuses_leaves_no_shortcut(fake_portal, message, status):
    fake_portal.failures["Register"] = ("org.freedesktop.portal.Error.Failed", message)
    harness = Harness(fake_portal)
    harness.start()
    if status == "unbound":
        harness.create()
    harness.settled()

    assert harness.owner.status == status


def test_the_flatpak_is_named_by_its_sandbox(fake_portal, monkeypatch):
    monkeypatch.setattr(environment, "in_flatpak", lambda: True)
    harness = Harness(fake_portal)
    harness.ready()

    assert harness.calls_to("Register") == []
    assert harness.owner.status == "unbound"


def test_close_discards_a_late_session_and_closes_its_request(fake_portal):
    harness = Harness(fake_portal)
    harness.start()
    create = harness.last("CreateSession")

    harness.owner.close()
    wait_until(lambda: fake_portal.closed)
    fake_portal.answer(
        create, results={"session_handle": GLib.Variant("s", "/a/late/session")}
    )
    harness.sync()

    assert fake_portal.closed == [create.request]
    assert harness.owner.status == "closed"
    assert harness.events == []


def test_close_discards_a_late_bind_and_closes_the_session(fake_portal):
    harness = Harness(fake_portal)
    harness.start(restore=True)
    harness.create()
    bind = harness.last("BindShortcuts")

    harness.owner.close()
    wait_until(lambda: harness.closed_sessions and bind.request in fake_portal.closed)
    fake_portal.answer(bind, results={"shortcuts": _shortcuts([assignment()])})
    harness.emit("Activated", SHORTCUT_ID)

    assert harness.owner.status == "closed"
    assert harness.owner.binding == ""
    assert harness.events == []
    assert harness.closed_sessions == [harness.session]
    assert bind.request in fake_portal.closed


def test_unsubscribe_uses_subscription_identity_and_is_idempotent(fake_portal):
    harness = Harness(fake_portal)
    calls = []

    first = harness.owner.subscribe(lambda: calls.append("first"))
    second = harness.owner.subscribe(lambda: calls.append("second"))
    first()
    first()
    harness.ready()

    assert set(calls) == {"second"}
    before = len(calls)
    second()
    harness.owner.close()
    assert len(calls) == before


def test_a_failing_subscriber_does_not_stop_session_creation(
    fake_portal, callback_raises
):
    harness = Harness(fake_portal)
    statuses = []

    def broken():
        raise RuntimeError("view gone")

    harness.owner.subscribe(broken)
    harness.owner.subscribe(lambda: statuses.append(harness.owner.status))
    harness.ready()
    undisturbed = Harness(fake_portal)
    undisturbed.ready()

    assert harness.owner.status == undisturbed.owner.status != "checking"
    assert statuses[-1] == undisturbed.owner.status
    assert callback_raises == ["Callback broken raised"] * 2


def test_close_retires_subscribers_before_publishing_closed(fake_portal):
    harness = Harness(fake_portal)
    harness.ready()
    calls = []
    harness.owner.subscribe(lambda: calls.append(harness.owner.status))

    harness.owner.close()

    assert harness.owner.status == "closed"
    assert calls == []
