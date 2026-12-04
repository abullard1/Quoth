# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Requests, sessions and signals of the desktop portal, over its D-Bus interface.

A portal method that may need the user answers through a Request object: the call
returns at once, and the answer arrives as that Request's Response signal. The portal
sends its signals to the one connection they concern, so subscriptions add no match
rule.
"""

import itertools
from collections.abc import Callable

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib, GObject  # noqa: E402

NAME = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
_REQUEST_IFACE = "org.freedesktop.portal.Request"
_SESSION_IFACE = "org.freedesktop.portal.Session"
_REGISTRY_IFACE = "org.freedesktop.host.portal.Registry"
_UNKNOWN_METHOD = "org.freedesktop.DBus.Error.UnknownMethod"
_UNKNOWN_INTERFACE = "org.freedesktop.DBus.Error.UnknownInterface"
_INVALID_ARGS = "org.freedesktop.DBus.Error.InvalidArgs"
# Response codes: 0 answered, 1 cancelled by the user, anything else failed.
_RESPONSE_CANCELLED = 1

_tokens = itertools.count(1)


def token() -> str:
    """Return a handle token unique in this process, for a Request or Session path."""
    return f"quoth{next(_tokens)}"


def failure(message: str, code: Gio.IOErrorEnum = Gio.IOErrorEnum.FAILED) -> GLib.Error:
    """Return the IO error that reports a portal exchange gone wrong."""
    return GLib.Error.new_literal(Gio.io_error_quark(), message, code)


def lacks(error: GLib.Error, interface: str) -> bool:
    """Whether `error` says the portal has no `interface`, or no method on it."""
    remote = Gio.DBusError.get_remote_error(error)
    return remote in {_UNKNOWN_INTERFACE, _UNKNOWN_METHOD} or (
        remote == _INVALID_ARGS
        and "No such interface" in error.message
        and interface in error.message
    )


def connect(cancellable: Gio.Cancellable, callback: Callable[..., None]) -> None:
    """Open a session bus connection that nothing else shares, for `callback`.

    The portal decides which app a connection belongs to at its first call, and GTK
    calls the portal on the shared connection as it starts, so a caller that names
    itself to the portal needs its own. `Gio.DBusConnection.new_for_address_finish`
    finishes it.
    """
    address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, cancellable)
    Gio.DBusConnection.new_for_address(
        address,
        Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
        | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
        None,
        cancellable,
        callback,
    )


def register(
    bus: Gio.DBusConnection,
    app_id: str,
    cancellable: Gio.Cancellable,
    done: Callable[[GLib.Error | None], None],
) -> None:
    """Name this unsandboxed process to the portal as `app_id`, then call `done`.

    Call it first on a connection of the caller's own (see `connect`), since the portal
    names a connection at its first call. `done` gets None when the portal knows the
    process as `app_id`: also when the caller named this connection before, and when an
    older portal has no registry and asks for no name. Otherwise it gets the error, as
    when the app's desktop file is not installed.
    """

    def returned(_bus: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
        try:
            bus.call_finish(result)
        except GLib.Error as error:
            done(None if _registered(error) else error)
        else:
            done(None)

    bus.call(
        NAME,
        PATH,
        _REGISTRY_IFACE,
        "Register",
        GLib.Variant("(sa{sv})", (app_id, {})),
        None,
        Gio.DBusCallFlags.NONE,
        -1,
        cancellable,
        returned,
    )


def _registered(error: GLib.Error) -> bool:
    return "already associated" in error.message or lacks(error, _REGISTRY_IFACE)


def subscribe(
    bus: Gio.DBusConnection,
    interface: str,
    member: str,
    path: str,
    handler: Callable[..., None],
) -> int:
    """Call `handler` with the arguments of each such portal signal; return its id."""
    return bus.signal_subscribe(
        NAME,
        interface,
        member,
        path,
        None,
        Gio.DBusSignalFlags.NO_MATCH_RULE,
        lambda *args: handler(*args[5].unpack()),
    )


def request(
    bus: Gio.DBusConnection,
    interface: str,
    method: str,
    args: Callable[[dict], GLib.Variant],
    options: dict[str, GLib.Variant],
    cancellable: Gio.Cancellable | None,
    done: Callable[[dict | GLib.Error], None],
) -> None:
    """Call a Request-returning portal method; `done` gets its results or an error.

    `args` builds the call's arguments from the options, which gain the handle token.
    A user who dismisses the request yields a `CANCELLED` IO error, and any other
    unsuccessful answer a `FAILED` one. Cancelling `cancellable` closes the request
    and calls `done` with `CANCELLED` from the main loop; `done` runs at most once.
    """
    handle = token()
    sender = bus.get_unique_name().removeprefix(":").replace(".", "_")
    path = f"{PATH}/request/{sender}/{handle}"
    pending = True
    cancelled_handler = 0

    def finish(outcome: dict | GLib.Error) -> None:
        nonlocal pending
        if not pending:
            return
        pending = False
        bus.signal_unsubscribe(subscription)
        if cancelled_handler:
            GObject.signal_handler_disconnect(cancellable, cancelled_handler)
        done(outcome)

    def cancelled() -> bool:
        # Cancelling hands over to `abandon`, which runs from the main loop later.
        return cancellable is not None and cancellable.is_cancelled()

    def on_response(code: int, results: dict) -> None:
        if cancelled():
            return
        if code == 0:
            finish(results)
        elif code == _RESPONSE_CANCELLED:
            finish(failure(f"{method} was dismissed", Gio.IOErrorEnum.CANCELLED))
        else:
            finish(failure(f"{method} ended with response {code}"))

    def on_returned(_bus: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
        try:
            bus.call_finish(result)
        except GLib.Error as error:
            if not cancelled():
                finish(error)

    def abandon() -> bool:
        if pending:
            _call(bus, path, _REQUEST_IFACE, "Close")
            finish(failure(f"{method} cancelled", Gio.IOErrorEnum.CANCELLED))
        return GLib.SOURCE_REMOVE

    def on_cancelled(_cancellable: Gio.Cancellable) -> None:
        # GDBus can wait, holding the connection's lock, for this signal to finish
        # emitting, so touching the connection from inside it can deadlock.
        GLib.idle_add(abandon)

    # Subscribed before the call, on the path the portal derives from the token, so an
    # immediate answer is never missed.
    subscription = subscribe(bus, _REQUEST_IFACE, "Response", path, on_response)
    if cancelled():
        GLib.idle_add(finish, failure(f"{method} cancelled", Gio.IOErrorEnum.CANCELLED))
        return
    if cancellable is not None:
        # The signal, not `Gio.Cancellable.connect`, whose handler cannot disconnect
        # itself while it runs.
        cancelled_handler = GObject.Object.connect(
            cancellable, "cancelled", on_cancelled
        )
    bus.call(
        NAME,
        PATH,
        interface,
        method,
        args({**options, "handle_token": GLib.Variant("s", handle)}),
        GLib.VariantType.new("(o)"),
        Gio.DBusCallFlags.NONE,
        -1,
        # Not the cancellable: the portal may have made the Request regardless, and
        # only Request.Close ends it.
        None,
        on_returned,
    )


def watch_session(
    bus: Gio.DBusConnection, session: str, on_closed: Callable[[], None]
) -> int:
    """Call `on_closed` when the portal ends `session`; return the subscription id."""
    return subscribe(bus, _SESSION_IFACE, "Closed", session, lambda *_: on_closed())


def close_session(bus: Gio.DBusConnection, session: str) -> None:
    """Ask the portal to end `session`, without waiting for the reply."""
    _call(bus, session, _SESSION_IFACE, "Close")


def _call(bus: Gio.DBusConnection, path: str, interface: str, method: str) -> None:
    # Closing never starts a portal: one that is not running holds nothing to close.
    bus.call(
        NAME, path, interface, method, None, None, Gio.DBusCallFlags.NO_AUTO_START, -1
    )
