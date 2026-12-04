# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""A desktop portal on a test's private bus, answered by hand."""

from __future__ import annotations

from dataclasses import dataclass

from gi.repository import Gio, GLib

from tests.support.gtk import settle, wait_until

NAME = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
SHORTCUTS = "org.freedesktop.portal.GlobalShortcuts"
BACKGROUND = "org.freedesktop.portal.Background"
REGISTRY = "org.freedesktop.host.portal.Registry"
_REQUEST = "org.freedesktop.portal.Request"
_SESSION = "org.freedesktop.portal.Session"

_NODE = Gio.DBusNodeInfo.new_for_xml(f"""
<node>
  <interface name="org.freedesktop.DBus.Properties">
    <method name="Get">
      <arg type="s" direction="in"/><arg type="s" direction="in"/>
      <arg type="v" direction="out"/>
    </method>
  </interface>
  <interface name="{SHORTCUTS}">
    <method name="CreateSession">
      <arg type="a{{sv}}" direction="in"/><arg type="o" direction="out"/>
    </method>
    <method name="BindShortcuts">
      <arg type="o" direction="in"/><arg type="a(sa{{sv}})" direction="in"/>
      <arg type="s" direction="in"/><arg type="a{{sv}}" direction="in"/>
      <arg type="o" direction="out"/>
    </method>
    <method name="ConfigureShortcuts">
      <arg type="o" direction="in"/><arg type="s" direction="in"/>
      <arg type="a{{sv}}" direction="in"/>
    </method>
  </interface>
  <interface name="{BACKGROUND}">
    <method name="RequestBackground">
      <arg type="s" direction="in"/><arg type="a{{sv}}" direction="in"/>
      <arg type="o" direction="out"/>
    </method>
  </interface>
  <interface name="{REGISTRY}">
    <method name="Register">
      <arg type="s" direction="in"/><arg type="a{{sv}}" direction="in"/>
    </method>
  </interface>
  <interface name="{_REQUEST}"><method name="Close"/></interface>
  <interface name="{_SESSION}">
    <method name="Close"/>
    <signal name="Closed"><arg type="a{{sv}}"/></signal>
  </interface>
</node>
""")


def _interface(name: str) -> Gio.DBusInterfaceInfo:
    return _NODE.lookup_interface(name)


@dataclass
class Call:
    """One method call the portal received, with its sender and the request it made."""

    sender: str
    interface: str
    method: str
    params: tuple
    invocation: Gio.DBusMethodInvocation
    request: str | None = None

    @property
    def options(self) -> dict:
        """The call's trailing `a{sv}`, where portal methods put their options."""
        return self.params[-1]


def connect(address: str) -> Gio.DBusConnection:
    """Open a message bus connection to `address`."""
    return Gio.DBusConnection.new_for_address_sync(
        address,
        Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
        | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
        None,
        None,
    )


class FakePortal:
    """The portal's name and the interfaces Quoth calls, on a private bus.

    A Request-returning method replies with its Request at once, unless `failures`
    names a D-Bus error for it; its Response waits for `answer`. Register replies at
    once and ConfigureShortcuts waits for `reply`, both unless `failures` names an
    error. `version` is the GlobalShortcuts version the probe reads, and
    `version_error` a D-Bus error it gets instead.
    """

    def __init__(self, address: str, *, version: int = 2):
        self.address = address
        self.connection = connect(address)
        self.version = version
        self.version_error: tuple[str, str] | None = None
        self.failures: dict[str, tuple[str, str]] = {}
        self.calls: list[Call] = []
        self.closed: list[str] = []
        self.sessions: list[str] = []
        self._clients: list[Gio.DBusConnection] = []
        self._objects: dict[str, list[int]] = {}
        self._register(
            PATH, "org.freedesktop.DBus.Properties", BACKGROUND, SHORTCUTS, REGISTRY
        )
        self._name("RequestName", GLib.Variant("(su)", (NAME, 4)))

    def restart(self) -> None:
        """Give up the portal's name and take it again, as a portal that restarted."""
        self._name("ReleaseName", GLib.Variant("(s)", (NAME,)))
        self._name("RequestName", GLib.Variant("(su)", (NAME, 4)))

    def _name(self, method: str, params: GLib.Variant) -> None:
        self.connection.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            method,
            params,
            None,
            Gio.DBusCallFlags.NONE,
            -1,
            None,
        )

    def client(self) -> Gio.DBusConnection:
        """Open a connection for the code under test, closed along with the portal."""
        self._clients.append(connect(self.address))
        return self._clients[-1]

    def roundtrip(self, client: Gio.DBusConnection) -> None:
        """Settle `client`'s main loop and exchange a call with the portal.

        Calls `client` made are handled first, and signals the portal sent arrive.
        """
        settle()
        done = []
        # A call the portal answers itself, in order with the calls before it.
        client.call(
            NAME,
            PATH,
            "org.freedesktop.DBus.Properties",
            "Get",
            GLib.Variant("(ss)", (SHORTCUTS, "version")),
            None,
            Gio.DBusCallFlags.NONE,
            -1,
            None,
            lambda *_: done.append(True),
        )
        wait_until(lambda: done)

    def close(self) -> None:
        """Leave the bus, with every client, and finish their unanswered calls."""
        for connection in [*self._clients, self.connection]:
            connection.close_sync(None)
        # Those calls fail as the connections close; their callbacks must not run in
        # the next test.
        settle()

    def calls_to(self, method: str) -> list[Call]:
        """The calls `method` received, in order."""
        return [call for call in self.calls if call.method == method]

    def wait_for(self, method: str, count: int = 1) -> Call:
        """Wait until `method` has been called `count` times; return the last call."""
        wait_until(lambda: len(self.calls_to(method)) >= count)
        return self.calls_to(method)[-1]

    def answer(self, call: Call, code: int = 0, results: dict | None = None) -> None:
        """Send `call`'s Request its Response, and retire the Request."""
        self.connection.emit_signal(
            call.sender,
            call.request,
            _REQUEST,
            "Response",
            GLib.Variant("(ua{sv})", (code, results or {})),
        )
        self._unregister(call.request)

    def reply(self, call: Call, error: tuple[str, str] | None = None) -> None:
        """Finish a plain method call, with a D-Bus error name and message if given."""
        if error is None:
            call.invocation.return_value(None)
        else:
            call.invocation.return_dbus_error(*error)

    def open_session(self, call: Call) -> str:
        """Answer a CreateSession with a new session, and return its handle."""
        sender = call.sender.removeprefix(":").replace(".", "_")
        token = call.options["session_handle_token"]
        session = f"{PATH}/session/{sender}/{token}"
        self._register(session, _SESSION)
        self.sessions.append(session)
        self.answer(call, results={"session_handle": GLib.Variant("s", session)})
        return session

    def close_session(self, session: str, sender: str) -> None:
        """End `session` from the desktop's side, as a portal restart would."""
        self.connection.emit_signal(
            sender, session, _SESSION, "Closed", GLib.Variant("(a{sv})", ({},))
        )
        self._unregister(session)

    def emit(self, sender: str, member: str, params: GLib.Variant) -> None:
        """Send a GlobalShortcuts signal to `sender`, as the portal does."""
        self.connection.emit_signal(sender, PATH, SHORTCUTS, member, params)

    def _register(self, path: str, *interfaces: str) -> None:
        for interface in interfaces:
            self._objects.setdefault(path, []).append(
                self.connection.register_object(
                    path, _interface(interface), self._on_call, None, None
                )
            )

    def _unregister(self, path: str) -> None:
        for registration in self._objects.pop(path, []):
            self.connection.unregister_object(registration)

    def _on_call(self, _conn, sender, path, interface, method, params, invocation):
        if interface == "org.freedesktop.DBus.Properties":
            self.calls.append(
                Call(sender, interface, method, params.unpack(), invocation)
            )
            self._get(params.unpack(), invocation)
            return
        if method == "Close":
            self.closed.append(path)
            self._unregister(path)
            invocation.return_value(None)
            return
        call = Call(sender, interface, method, params.unpack(), invocation)
        self.calls.append(call)
        if method in self.failures:
            invocation.return_dbus_error(*self.failures[method])
        elif method == "Register":
            invocation.return_value(None)
        elif method != "ConfigureShortcuts":
            unique = sender.removeprefix(":").replace(".", "_")
            call.request = f"{PATH}/request/{unique}/{call.options['handle_token']}"
            self._register(call.request, _REQUEST)
            invocation.return_value(GLib.Variant("(o)", (call.request,)))

    def _get(self, params: tuple, invocation) -> None:
        interface, name = params
        if self.version_error is not None:
            invocation.return_dbus_error(*self.version_error)
        elif interface == SHORTCUTS and name == "version":
            invocation.return_value(
                GLib.Variant("(v)", (GLib.Variant("u", self.version),))
            )
        else:
            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.InvalidArgs",
                f"No such interface “{interface}”",
            )
