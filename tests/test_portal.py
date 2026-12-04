# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Tests for `quoth.portal`, portal Requests over plain D-Bus."""

import pytest
from gi.repository import Gio, GLib

from quoth import portal
from tests.support import wait_until


def _start(fake_portal, cancellable=None):
    client = fake_portal.client()
    outcomes = []
    portal.request(
        client,
        "org.freedesktop.portal.Background",
        "RequestBackground",
        lambda options: GLib.Variant("(sa{sv})", ("", options)),
        {"autostart": GLib.Variant("b", True)},
        cancellable,
        outcomes.append,
    )
    calls = len(fake_portal.calls_to("RequestBackground"))
    return fake_portal.wait_for("RequestBackground", calls + 1), outcomes, client


def test_the_answer_on_the_request_path_reaches_the_caller(fake_portal):
    call, outcomes, _client = _start(fake_portal)
    fake_portal.answer(call, results={"autostart": GLib.Variant("b", True)})

    wait_until(lambda: outcomes)
    assert outcomes == [{"autostart": True}]
    assert call.options["autostart"] is True
    token = call.options["handle_token"]
    assert token.isidentifier()
    assert token != _start(fake_portal)[0].options["handle_token"]


@pytest.mark.parametrize(
    ("code", "error"),
    [(1, Gio.IOErrorEnum.CANCELLED), (2, Gio.IOErrorEnum.FAILED)],
    ids=["dismissed", "failed"],
)
def test_unsuccessful_responses_become_io_errors(fake_portal, code, error):
    call, outcomes, _client = _start(fake_portal)
    fake_portal.answer(call, code)

    wait_until(lambda: outcomes)
    assert outcomes[0].matches(Gio.io_error_quark(), error)


def test_a_failed_call_reports_its_error_once(fake_portal):
    fake_portal.failures["RequestBackground"] = (
        "org.freedesktop.DBus.Error.UnknownMethod",
        "No such interface",
    )
    call, outcomes, client = _start(fake_portal)

    wait_until(lambda: outcomes)
    fake_portal.roundtrip(client)
    assert len(outcomes) == 1
    assert outcomes[0].matches(Gio.DBusError.quark(), Gio.DBusError.UNKNOWN_METHOD)
    assert call.request is None


def test_cancelling_closes_the_request_and_ignores_a_late_answer(fake_portal):
    cancellable = Gio.Cancellable()
    call, outcomes, client = _start(fake_portal, cancellable)

    cancellable.cancel()
    wait_until(lambda: fake_portal.closed)
    fake_portal.answer(call)
    fake_portal.roundtrip(client)

    assert len(outcomes) == 1
    assert outcomes[0].matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED)
    assert fake_portal.closed == [call.request]


def test_an_answer_before_cancelling_leaves_the_request_alone(fake_portal):
    cancellable = Gio.Cancellable()
    call, outcomes, client = _start(fake_portal, cancellable)
    fake_portal.answer(call)
    wait_until(lambda: outcomes)

    cancellable.cancel()
    fake_portal.roundtrip(client)

    assert outcomes == [{}]
    assert fake_portal.closed == []


def test_an_already_cancelled_request_is_never_sent(fake_portal):
    cancellable = Gio.Cancellable()
    cancellable.cancel()
    outcomes = []
    portal.request(
        fake_portal.client(),
        "org.freedesktop.portal.Background",
        "RequestBackground",
        lambda options: GLib.Variant("(sa{sv})", ("", options)),
        {},
        cancellable,
        outcomes.append,
    )

    wait_until(lambda: outcomes)
    assert outcomes[0].matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED)
    assert fake_portal.calls == []


@pytest.mark.parametrize(
    ("failure", "registered"),
    [
        (None, True),
        (("org.freedesktop.portal.Error.Failed", "already associated"), True),
        (("org.freedesktop.DBus.Error.UnknownMethod", "No such method"), True),
        (("org.freedesktop.portal.Error.Failed", "App info not found"), False),
    ],
    ids=["named", "named-already", "no-registry", "no-desktop-file"],
)
def test_registering_says_whether_the_portal_knows_quoth(
    fake_portal, failure, registered
):
    if failure:
        fake_portal.failures["Register"] = failure
    outcomes = []
    portal.register(fake_portal.client(), "dev.quoth.Quoth", None, outcomes.append)

    wait_until(lambda: outcomes)
    assert (outcomes[0] is None) is registered
    assert fake_portal.calls_to("Register")[0].params == ("dev.quoth.Quoth", {})


def test_connect_opens_a_connection_nothing_else_shares(private_bus, monkeypatch):
    # GTK calls the portal on the shared connection, which would name it first.
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", private_bus)
    opened = []
    for _ in range(2):
        portal.connect(
            None,
            lambda _source, result, *_: opened.append(
                Gio.DBusConnection.new_for_address_finish(result)
            ),
        )
    wait_until(lambda: len(opened) == 2)

    first, second = opened
    assert first.get_unique_name() != second.get_unique_name()
    for connection in opened:
        connection.close_sync(None)
