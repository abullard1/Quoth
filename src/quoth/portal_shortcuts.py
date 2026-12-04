# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""The app-owned GlobalShortcuts portal session, the hotkey where Quoth can't read keys.

Over the portal's D-Bus interface, Quoth asks the desktop for one shortcut
(`SHORTCUT_ID`) whose press and release arrive as session signals. Each asynchronous
request is tagged with a generation, so a reply that arrives after a close or restart
is discarded. The session has a connection of its own, which a native Quoth names to
the portal before any other call. A portal that restarts takes the session with it, so
a new one is made and the shortcut bound again, which the desktop does without a dialog.
"""

import os
from collections.abc import Callable

import gi
from loguru import logger

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from quoth import APP_ID, environment, portal  # noqa: E402
from quoth.scheduler import guarded  # noqa: E402

_SHORTCUTS_IFACE = "org.freedesktop.portal.GlobalShortcuts"
_PROPERTIES_IFACE = "org.freedesktop.DBus.Properties"
_SERVICE_UNKNOWN = "org.freedesktop.DBus.Error.ServiceUnknown"
_PORTAL_TIMEOUT_MS = 5_000

SHORTCUT_ID = "toggle-dictation"
SHORTCUT_DESCRIPTION = "Start or stop dictation"


class PortalShortcuts:
    """One GlobalShortcuts portal session and its shortcut signals.

    `on_pressed` and `on_released` report the shortcut's press and release. `on_lost`
    reports a shortcut the desktop removed or rebound, or a session the desktop closed
    (`close()` reports nothing); a held press gets no release after it.
    """

    def __init__(
        self,
        on_pressed: Callable[[], None],
        on_released: Callable[[], None],
        on_lost: Callable[[], None],
        *,
        connect: Callable = portal.connect,
        connect_finish: Callable = Gio.DBusConnection.new_for_address_finish,
    ):
        self._on_pressed = on_pressed
        self._on_released = on_released
        self._on_lost = on_lost
        self._connect = connect
        self._connect_finish = connect_finish

        self._status = "checking"
        self._binding = ""
        self._version = 0
        self._started = False
        self._closed = False
        self._restore = False
        self._requesting = False
        self._bind_after_create = False
        self._bind_attempted = False
        self._has_binding = False
        self._pressed = False
        self._generation = 0
        self._cancellable = Gio.Cancellable()
        self._bus: Gio.DBusConnection | None = None
        self._portal_watch = 0
        self._portal_seen = False
        self._session: str | None = None
        self._subscriptions: list[int] = []
        self._subscribers: dict[int, Callable[[], None]] = {}
        self._next_subscriber = 1

    @property
    def status(self) -> str:
        """The session state as a string the setup views match on.

        "checking", "requesting" (a portal dialog may be open), "unavailable" (no
        GlobalShortcuts portal, or one that cannot register a shortcut), "error",
        "unbound", "denied" (the user declined), "needs-key" (bound, but the desktop
        names no key), "ready" or "closed".
        """
        return self._status

    @property
    def binding(self) -> str:
        """The desktop's description of the bound key; empty when it names none."""
        return self._binding

    @property
    def version(self) -> int:
        """The portal's GlobalShortcuts version, 0 until probed.

        Version 2 and later can reconfigure an existing binding.
        """
        return self._version

    def subscribe(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Call `callback` after each state change; return an idempotent unsubscribe."""
        subscriber = self._next_subscriber
        self._next_subscriber += 1
        self._subscribers[subscriber] = callback

        def unsubscribe() -> None:
            self._subscribers.pop(subscriber, None)

        return unsubscribe

    def start(self, *, restore: bool = False) -> None:
        """Probe the portal and create a session, binding the shortcut when `restore`.

        Pass `restore` only for a shortcut that was enabled before. Runs once, and never
        after `close`.
        """
        if self._started or self._closed:
            return
        self._started = True
        self._restore = restore
        self._bind_after_create = restore
        self._begin_probe()

    def _begin_probe(self) -> None:
        generation = self._generation
        if self._bus is not None:
            self._name_self(generation)
            return
        try:
            self._connect(
                self._cancellable,
                lambda _source, result, *_: self._bus_ready(generation, result),
            )
        except GLib.Error as error:
            self._fail("connect to the session bus", error)

    def configure(self) -> bool:
        """Start one explicit bind or reconfiguration request; return whether it began.

        False means no portal UI was opened. In particular, a version 1 portal cannot
        reconfigure an existing binding, so callers can direct the user to the desktop
        shortcut settings instead.
        """
        if self._closed or self._requesting:
            return False
        if self._session is None:
            if self._status not in {"closed", "error"}:
                return False
            return self._restart_for_configure()
        if not self._has_binding and self._bind_attempted:
            return self._restart_for_configure()
        if self._has_binding and self._version < 2:
            return False

        self._requesting = True
        self._set_state(status="requesting")
        generation = self._generation
        if self._has_binding:
            self._bus.call(
                portal.NAME,
                portal.PATH,
                _SHORTCUTS_IFACE,
                "ConfigureShortcuts",
                GLib.Variant("(osa{sv})", (self._session, "", {})),
                None,
                Gio.DBusCallFlags.NONE,
                -1,
                self._cancellable,
                lambda _bus, result, *_: self._configured(generation, result),
            )
        else:
            self._bind(generation)
        return True

    def _restart_for_configure(self) -> bool:
        self._restart(bind=True, status="requesting", close=True)
        return True

    def _restart(self, *, bind: bool, status: str, close: bool) -> None:
        """Drop the session and its pending requests, then make a new one.

        `close` asks the portal to end the old session, which a portal that went away
        has ended already.
        """
        self._generation += 1
        self._cancellable.cancel()
        self._cancellable = Gio.Cancellable()
        self._requesting = status == "requesting"
        self._bind_after_create = bind
        self._bind_attempted = False
        self._release_session(close=close)
        self._has_binding = False
        self._set_state(status=status, binding="")
        self._begin_probe()

    def close(self) -> None:
        """End the session for good; subscribers are dropped first and hear no more."""
        if self._closed:
            return
        self._closed = True
        self._generation += 1
        self._requesting = False
        self._bind_after_create = False
        self._bind_attempted = False
        self._pressed = False
        self._cancellable.cancel()
        self._release_session(close=True)
        if self._portal_watch:
            Gio.bus_unwatch_name(self._portal_watch)
            self._portal_watch = 0
        self._has_binding = False
        self._subscribers.clear()
        self._set_state(status="closed", binding="")

    def _bus_ready(self, generation: int, result: Gio.AsyncResult) -> None:
        try:
            bus = self._connect_finish(result)
        except GLib.Error as error:
            if not self._stale(generation, error):
                self._fail("connect to the session bus", error)
            return
        if self._stale(generation):
            return
        self._bus = bus
        self._portal_watch = Gio.bus_watch_name_on_connection(
            bus,
            portal.NAME,
            Gio.BusNameWatcherFlags.NONE,
            self._portal_appeared,
            self._portal_vanished,
        )
        self._name_self(generation)

    def _name_self(self, generation: int) -> None:
        # The Flatpak's sandbox names it to the portal; a native Quoth names itself,
        # first on its connection whenever a portal starts.
        if environment.in_flatpak():
            self._probe(generation)
        else:
            portal.register(
                self._bus,
                APP_ID,
                self._cancellable,
                lambda error: self._registered(generation, error),
            )

    def _registered(self, generation: int, error: GLib.Error | None) -> None:
        if self._stale(generation, error):
            return
        if error is None:
            self._probe(generation)
        else:
            self._unavailable("register Quoth with the desktop portal", error)

    def _probe(self, generation: int) -> None:
        self._bus.call(
            portal.NAME,
            portal.PATH,
            _PROPERTIES_IFACE,
            "Get",
            GLib.Variant("(ss)", (_SHORTCUTS_IFACE, "version")),
            GLib.VariantType.new("(v)"),
            Gio.DBusCallFlags.NONE,
            _PORTAL_TIMEOUT_MS,
            self._cancellable,
            lambda source, result, *_: self._probe_ready(generation, source, result),
        )

    def _probe_ready(
        self, generation: int, bus: Gio.DBusConnection, result: Gio.AsyncResult
    ) -> None:
        try:
            (version,) = bus.call_finish(result).unpack()
        except GLib.Error as error:
            if self._stale(generation, error):
                return
            if self._portal_missing(error):
                self._unavailable("probe the GlobalShortcuts portal", error)
            else:
                self._fail("probe the GlobalShortcuts portal", error)
            return
        if self._stale(generation):
            return
        # Plasma 5 registers a shortcut only from a session option that Quoth does not
        # send, so its bind opens System Settings with nothing in it to set.
        if not version or os.environ.get("KDE_SESSION_VERSION") == "5":
            logger.debug(
                "GlobalShortcuts portal version {} cannot register a shortcut", version
            )
            self._unavailable()
            return

        self._set_state(version=int(version))
        portal.request(
            bus,
            _SHORTCUTS_IFACE,
            "CreateSession",
            lambda options: GLib.Variant("(a{sv})", (options,)),
            {"session_handle_token": GLib.Variant("s", portal.token())},
            self._cancellable,
            lambda outcome: self._session_created(generation, outcome),
        )

    def _session_created(self, generation: int, outcome: dict | GLib.Error) -> None:
        if isinstance(outcome, dict) and "session_handle" not in outcome:
            outcome = portal.failure(
                "CreateSession returned no session handle", Gio.IOErrorEnum.INVALID_DATA
            )
        if isinstance(outcome, GLib.Error):
            if not self._stale(generation, outcome):
                self._fail("create a GlobalShortcuts session", outcome)
            return
        session = outcome["session_handle"]
        if self._stale(generation):
            portal.close_session(self._bus, session)
            return

        self._session = session
        self._bind_attempted = False
        self._subscriptions = [
            portal.subscribe(self._bus, _SHORTCUTS_IFACE, name, portal.PATH, handler)
            for name, handler in (
                ("Activated", self._activated),
                ("Deactivated", self._deactivated),
                ("ShortcutsChanged", self._shortcuts_changed),
            )
        ]
        self._subscriptions.append(
            portal.watch_session(
                self._bus, session, lambda: self._session_closed(session)
            )
        )
        if self._bind_after_create:
            self._bind_after_create = False
            self._requesting = True
            self._bind(generation)
        else:
            self._requesting = False
            self._set_state(status="unbound", binding="")

    def _bind(self, generation: int) -> None:
        self._bind_attempted = True
        session = self._session
        shortcut = (
            SHORTCUT_ID,
            {
                "description": GLib.Variant("s", SHORTCUT_DESCRIPTION),
                "preferred_trigger": GLib.Variant("s", ""),
            },
        )
        portal.request(
            self._bus,
            _SHORTCUTS_IFACE,
            "BindShortcuts",
            lambda options: GLib.Variant(
                "(oa(sa{sv})sa{sv})", (session, [shortcut], "", options)
            ),
            {},
            self._cancellable,
            lambda outcome: self._bound(generation, outcome),
        )

    def _bound(self, generation: int, outcome: dict | GLib.Error) -> None:
        if isinstance(outcome, dict) and "shortcuts" not in outcome:
            outcome = portal.failure(
                "BindShortcuts returned no shortcuts", Gio.IOErrorEnum.INVALID_DATA
            )
        if isinstance(outcome, GLib.Error):
            if self._stale(generation, outcome):
                return
            self._requesting = False
            if self._cancelled(outcome):
                logger.debug("GlobalShortcuts binding request declined")
                self._set_state(status="denied", binding="")
            else:
                self._fail("bind the GlobalShortcuts shortcut", outcome)
            return
        if self._stale(generation):
            return
        self._requesting = False
        assignments = outcome["shortcuts"]
        if self._find_assignment(assignments) is None:
            # A successful reply without our shortcut: GNOME leaves out one the user
            # gave no key. The desktop still holds it, so it is configured there.
            self._has_binding = True
            self._set_state(status="needs-key", binding="")
        else:
            self._apply_assignments(assignments)

    def _configured(self, generation: int, result: Gio.AsyncResult) -> None:
        try:
            self._bus.call_finish(result)
        except GLib.Error as error:
            if not self._stale(generation, error):
                self._fail("configure the GlobalShortcuts shortcut", error)
            return
        if not self._stale(generation):
            self._requesting = False
            self._set_state(status=self._bound_status())

    def _activated(self, session, shortcut_id, _timestamp, _options) -> None:
        if (
            not self._closed
            and session == self._session
            and shortcut_id == SHORTCUT_ID
            and self._has_binding
            and not self._pressed
        ):
            self._pressed = True
            # A delivered press proves a key, even one the desktop does not name.
            if self._status == "needs-key":
                self._set_state(status="ready")
            logger.debug("Portal shortcut down")
            self._on_pressed()

    def _deactivated(self, session, shortcut_id, _timestamp, _options) -> None:
        if (
            not self._closed
            and session == self._session
            and shortcut_id == SHORTCUT_ID
            and self._pressed
        ):
            self._pressed = False
            logger.debug("Portal shortcut up")
            self._on_released()

    def _shortcuts_changed(self, session, assignments) -> None:
        if not self._closed and session == self._session:
            self._apply_assignments(assignments)

    def _session_closed(self, session: str) -> None:
        if self._closed or session != self._session:
            return
        self._generation += 1
        self._requesting = False
        self._bind_after_create = False
        self._bind_attempted = False
        self._cancellable.cancel()
        self._release_session(close=False)
        self._has_binding = False
        logger.warning("GlobalShortcuts session closed unexpectedly")
        self._set_state(status="closed", binding="")
        self._report_lost()

    def _portal_appeared(self, _bus, _name, _owner) -> None:
        self._portal_seen = True
        # A portal that starts after Quoth looked for one, as at login, may serve it.
        if self._status == "unavailable" and not self._closed:
            self._restart(bind=self._restore, status="checking", close=False)

    def _portal_vanished(self, _bus, _name) -> None:
        # An unowned name at the start only means the portal is not activated yet.
        if not self._portal_seen or self._closed or self._status == "unavailable":
            return
        logger.info("The desktop portal stopped; setting up the shortcut again")
        pressed = self._pressed
        self._restart(bind=self._restore, status="checking", close=False)
        if pressed:
            self._report_lost()

    def _apply_assignments(self, assignments) -> None:
        assignment = self._find_assignment(assignments)
        had_binding = self._has_binding
        self._has_binding = assignment is not None
        if assignment is None:
            self._set_state(status="unbound", binding="")
            if had_binding:
                self._report_lost()
        else:
            # An empty trigger names no key: KDE's for a shortcut the user gave none,
            # Hyprland's for every shortcut.
            binding = assignment[1].get("trigger_description", "")
            changed = had_binding and bool(self._binding) and binding != self._binding
            self._set_state(status="ready" if binding else "needs-key", binding=binding)
            if changed:
                self._report_lost()

    def _bound_status(self) -> str:
        if not self._has_binding:
            return "unbound"
        return "ready" if self._binding else "needs-key"

    @staticmethod
    def _find_assignment(assignments):
        """Return the `(id, properties)` pair for our shortcut, or None."""
        return next(
            (
                assignment
                for assignment in assignments or ()
                if assignment[0] == SHORTCUT_ID
            ),
            None,
        )

    def _release_session(self, *, close: bool) -> None:
        for subscription in self._subscriptions:
            self._bus.signal_unsubscribe(subscription)
        self._subscriptions.clear()
        session = self._session
        self._session = None
        if close and session is not None:
            portal.close_session(self._bus, session)

    def _report_lost(self) -> None:
        self._pressed = False
        self._on_lost()

    def _unavailable(self, action: str = "", error: GLib.Error | None = None) -> None:
        """Leave the hotkey to the toggle command; log the `action` `error` ended."""
        self._requesting = False
        self._bind_after_create = False
        if error is not None and self._portal_missing(error):
            logger.debug("No GlobalShortcuts portal: could not {}", action)
        elif error is not None:
            logger.warning("Failed to {}: {}", action, error.message)
        self._set_state(status="unavailable")

    def _fail(self, action: str, error: GLib.Error) -> None:
        if self._cancelled(error) and self._closed:
            return
        self._requesting = False
        self._bind_after_create = False
        logger.warning("Failed to {}: {}", action, error.message)
        self._set_state(status="error")

    def _stale(self, generation: int, error: GLib.Error | None = None) -> bool:
        stale = self._closed or generation != self._generation
        if stale and error is not None and not self._cancelled(error):
            logger.debug("Discarded stale GlobalShortcuts callback: {}", error.message)
        return stale

    @staticmethod
    def _cancelled(error: GLib.Error) -> bool:
        return error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED)

    @staticmethod
    def _portal_missing(error: GLib.Error) -> bool:
        remote = Gio.DBusError.get_remote_error(error)
        return remote == _SERVICE_UNKNOWN or portal.lacks(error, _SHORTCUTS_IFACE)

    def _set_state(
        self,
        *,
        status: str | None = None,
        binding: str | None = None,
        version: int | None = None,
    ) -> None:
        changed = False
        was = self._status
        for name, value in (
            ("_status", status),
            ("_binding", binding),
            ("_version", version),
        ):
            if value is not None and getattr(self, name) != value:
                setattr(self, name, value)
                changed = True
        # A restart binds again only a shortcut the desktop held or still holds.
        if status in {"ready", "needs-key"}:
            self._restore = True
        elif status in {"unbound", "denied"}:
            self._restore = False
        if changed:
            logger.debug(
                "GlobalShortcuts: status={} binding='{}' version={}",
                self._status,
                self._binding,
                self._version,
            )
            # A deliberate close at shutdown is not a lost shortcut.
            if was == "ready" and self._status != "ready" and not self._closed:
                logger.info(
                    "GlobalShortcuts shortcut no longer ready: {}", self._status
                )
            for callback in list(self._subscribers.values()):
                # A failing view must not stop the session from being created.
                guarded(callback)()
