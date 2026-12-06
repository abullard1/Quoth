# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Opt-in crash reports, sent to Sentry's EU region (Frankfurt).

Off by default. When the user turns them on, an uncaught exception (main loop, GTK
callback or thread) or an exception logged at ERROR becomes one Sentry event, once per
run for a failure that repeats at the same place. A native crash's faulthandler stack
(see `log.install_crash_hooks`) is sent at the next launch with reports on, or as they
are turned on, with the crashing thread's frames, the speech engine check it failed if
any, and that run's release and tags, or this run's if it saved none. Nothing else
leaves the machine: no sessions, breadcrumbs, local variables, hostname, other
exception values, log messages or home path, and never audio or text. This is the only
module that touches `sentry_sdk`.

The SDK is imported only once reports are on, since the import alone costs about 160 ms
of startup.
"""

from __future__ import annotations

import functools
import getpass
import json
import os
import platform
import re
import sys
from pathlib import Path

from loguru import logger

from quoth import __version__, log, paths
from quoth.environment import in_flatpak

# The EU project's public ingest key; account credentials never ship in the app.
DSN = "https://e045fd76a74ed8a3e52b0296b8e5dc73@o4512222832427008.ingest.de.sentry.io/4512222986043472"

# The consent wording, shared by onboarding and Settings so it reads the same.
SWITCH_TITLE = "Send error reports"
SWITCH_SUBTITLE = (
    "Send technical details about errors and crashes to Sentry (EU) to help fix Quoth"
)
SWITCH_HELP = "Reports never hold audio or dictated text"
NOTICE_TITLE = "Privacy notice"
NOTICE_SUBTITLE = "What reports contain and who receives them"
NOTICE_HELP = "Opens the privacy notice in the browser"

_PACKAGE_DIR = Path(__file__).resolve().parent
_VENDOR_DIR = _PACKAGE_DIR / "_vendor"
_IDENTITY_PATH = _PACKAGE_DIR / "lib" / "build-identity.json"
# One frame line of a faulthandler dump.
_NATIVE_FRAME = re.compile(r'^  File "(.+)", line (\d+) in (.+)$', re.M)
_enabled = False
_reported: set[tuple] = set()
_device: str | None = None
_openvino_active: bool | None = None
_context_warned = False


def set_enabled(enabled: bool) -> None:
    """Start or stop reporting after the stored opt-in preference is applied."""
    global _enabled
    if enabled == _enabled:
        return
    if not enabled:
        import sentry_sdk

        old_client = sentry_sdk.get_client()
        sentry_sdk.get_global_scope().set_client(None)
        _enabled = False
        old_client.close(timeout=0)
        logger.info("Crash reports off")
        return

    try:
        _add_vendor_path()
        import sentry_sdk

        sentry_sdk.init(**_options())
    except Exception:
        # Reporting is optional: a broken SDK must not stop the app from starting.
        logger.exception("Crash reports could not start; nothing is sent")
        return
    _enabled = True
    logger.info("Crash reports on")


def note_device(device: str) -> None:
    """Record the requested backend (CPU, GPU, NPU) for reports and native crashes."""
    global _device
    _device = device
    save_context()


def note_context(openvino_active: bool | None) -> None:
    """Record whether the NPU offload initialised (None clears it), as note_device."""
    global _openvino_active
    _openvino_active = openvino_active
    save_context()


def report_native_crash() -> None:
    """Queue the previous native stack, or preserve it without consent."""
    path = log.previous_crash_log
    if not _enabled or not path.exists():
        return
    import sentry_sdk
    from sentry_sdk.attachments import Attachment

    # Taken off disk before queueing, so a stack is never sent twice.
    try:
        stack = _scrub(path.read_text(errors="replace"))
        path.unlink()
    except OSError as e:
        logger.warning("Previous native crash stack kept locally ({})", e)
        return
    exception = {
        "type": "NativeCrash",
        "mechanism": {"type": "faulthandler", "handled": False},
    }
    context = _crashed_context()
    package = Path(paths.escaped(_scrub(context.pop("package"))))
    if frames := _native_frames(stack, package):
        exception["stacktrace"] = {"frames": frames}
    # The cause joins the grouping, since a crash on a thread Python doesn't run (a
    # ggml or driver worker) has no frames of its own: the check ggml failed, from the
    # line its abort hook writes before the dump, else the signal the dump names.
    head, _, dump = stack.partition("Fatal Python error: ")
    cause = dump.partition("\n")[0]
    if (first := head.partition("\n")[0]).startswith("ggml: "):
        cause = exception["value"] = first.removeprefix("ggml: ")[:200]
    event = {
        "exception": {"values": [exception]},
        "level": "fatal",
        "fingerprint": ["{{ default }}", cause],
        **context,
    }
    sentry_sdk.capture_event(
        event,
        hint={"attachments": [Attachment(bytes=stack.encode(), filename="crash.log")]},
    )
    logger.info("Queued the previous session's native crash report")


def _options() -> dict:
    from sentry_sdk.integrations.atexit import AtexitIntegration
    from sentry_sdk.integrations.dedupe import DedupeIntegration
    from sentry_sdk.integrations.excepthook import ExcepthookIntegration
    from sentry_sdk.integrations.loguru import LoguruIntegration
    from sentry_sdk.integrations.threading import ThreadingIntegration
    from sentry_sdk.transport import HttpTransport

    class Transport(HttpTransport):
        def on_dropped_event(self, reason: str) -> None:
            logger.debug("Error report not sent ({})", reason)

    release, environment = _identity()
    return {
        "dsn": DSN,
        "release": release,
        "environment": environment,
        # The other categories have no source among the integrations allowed below.
        "data_collection": {
            "user_info": False,
            "stack_frame_variables": False,
            "frame_context_lines": 0,
        },
        "server_name": "",
        "max_breadcrumbs": 0,
        "auto_session_tracking": False,
        "send_client_reports": False,
        "spotlight": False,
        # Quoth's frames are app code wherever it is installed, even under dist- or
        # site-packages, and no others: the SDK would otherwise count everything under
        # the folder Quoth started in, such as a home that holds a uv-managed Python.
        "in_app_include": ["quoth"],
        "project_root": str(_PACKAGE_DIR),
        "ignore_errors": [KeyboardInterrupt],
        # An allowlist prevents a future SDK default from collecting more data.
        "default_integrations": False,
        "integrations": [
            ExcepthookIntegration(),
            ThreadingIntegration(),
            DedupeIntegration(),
            AtexitIntegration(),
            LoguruIntegration(
                level=None,
                breadcrumb_level=None,
                event_level=40,
                # A callable keeps loguru from appending the traceback, values and all.
                event_format=lambda _record: "{message}",
            ),
        ],
        "before_send": _prepare,
        "transport": Transport,
    }


def _prepare(event: dict, hint: dict) -> dict | None:
    """Strip an event's private values, keeping its exception structure for triage.

    Return None to drop an event with no exception, or a repeat of a failure already
    reported this run.
    """
    values = event.get("exception", {}).get("values")
    if not values:
        logger.debug("Error report dropped: not an exception")
        return None
    # A failure that repeats (every draw, every audio buffer) is reported once per run.
    signature = _signature(values)
    if signature in _reported:
        logger.debug("Error report dropped: a repeat this run")
        return None
    _reported.add(signature)
    logger.debug("Error report queued")
    native = len(values) == 1 and values[0].get("type") == "NativeCrash"
    if not native:
        hint.pop("attachments", None)
    for exception in values:
        # A native crash's value is only the engine check it failed, never user text.
        if not native:
            exception.pop("value", None)
        for frame in exception.get("stacktrace", {}).get("frames", []):
            for key in ("vars", "pre_context", "context_line", "post_context"):
                frame.pop(key, None)
    for key in ("message", "logentry", "extra"):
        event.pop(key, None)
    contexts = event.get("contexts", {})
    contexts.pop("trace", None)
    if not contexts:
        event.pop("contexts", None)
    # A native crash carries the tags of the run that crashed, never this run's.
    if not native:
        event.setdefault("tags", {}).update(_run_tags())
    return _scrub(event)


def _run_tags() -> dict[str, str]:
    """Where this run is installed and which backend it uses."""
    tags = dict(_tags())
    if _device:
        tags["device"] = _device
    if _openvino_active is not None:
        tags["openvino_active"] = str(_openvino_active).lower()
    return tags


def save_context() -> None:
    """Keep this run's release and tags beside crash.log, for a native crash."""
    global _context_warned
    try:
        log.crash_context.write_text(json.dumps(_context()))
    except OSError as e:
        # Every device or context change saves again, so a full disk warns once.
        (logger.debug if _context_warned else logger.warning)(
            "Crash context not saved ({})", e
        )
        _context_warned = True


def _context() -> dict:
    """Return the release, environment, tags and package path that describe this run."""
    release, environment = _identity()
    return {
        "release": release,
        "environment": environment,
        "tags": _run_tags(),
        # As imported, unresolved, which is how faulthandler names this run's files.
        "package": os.path.dirname(__file__),
    }


def _crashed_context() -> dict:
    """Read and delete the crashed run's context; this run's if none is usable."""
    context = _context()
    try:
        saved = json.loads(log.previous_crash_context.read_text())
        log.previous_crash_context.unlink()
    except (OSError, ValueError):
        return context
    # Quoth wrote the file, so checking it has this run's keys and types is enough.
    if isinstance(saved, dict) and all(
        isinstance(saved.get(key), type(value)) for key, value in context.items()
    ):
        return {key: saved[key] for key in context}
    return context


def _native_frames(stack: str, package: Path) -> list[dict]:
    """Return the crashing thread's frames from a faulthandler dump, oldest first.

    Frames make each native crash cause its own Sentry issue. Files in the crashed
    run's `package`, not its vendored SDK, get a `module`, which `in_app_include` marks
    as app code.
    """
    vendor = package / "_vendor"
    # Each thread is a block ending in a blank line, and only the crashing thread's
    # header starts "Current thread 0x".
    blocks = stack.split("\n\n")
    current = next((b for b in blocks if b.startswith("Current thread 0x")), "")
    frames = []
    for path, line, function in _NATIVE_FRAME.findall(current):
        frame = {"abs_path": path, "function": function, "lineno": int(line)}
        file = Path(path)
        if file.is_relative_to(package) and not file.is_relative_to(vendor):
            module = file.relative_to(package.parent).with_suffix("")
            frame["module"] = ".".join(module.parts)
        frames.append(frame)
    return frames[::-1]


def _signature(values: list) -> tuple:
    """Return the exception types and the frames each one passed through."""
    parts = []
    for exception in values:
        parts.append(exception.get("type"))
        for frame in exception.get("stacktrace", {}).get("frames", []):
            parts.append(
                (frame.get("filename"), frame.get("function"), frame.get("lineno"))
            )
    return tuple(parts)


@functools.cache
def _add_vendor_path() -> None:
    """Expose the Debian package's colocated SDK without a custom loader."""
    if _VENDOR_DIR.is_dir() and str(_VENDOR_DIR) not in sys.path:
        sys.path.insert(0, str(_VENDOR_DIR))


@functools.cache
def _identity() -> tuple[str, str]:
    fallback = (f"quoth@{__version__}+dev", "development")
    if not _IDENTITY_PATH.exists():
        return fallback
    try:
        identity = json.loads(_IDENTITY_PATH.read_text())
        release = identity["release"]
        environment = identity["environment"]
        sha_release = re.fullmatch(
            rf"quoth@{re.escape(__version__)}\+g[0-9a-f]{{40}}", release
        )
        valid_release = (
            (environment == "production" and release == f"quoth@{__version__}")
            or (environment == "candidate" and sha_release is not None)
            or (
                environment == "development"
                and (release == fallback[0] or sha_release is not None)
            )
        )
        if set(identity) != {"release", "environment"} or not valid_release:
            raise ValueError("invalid build identity")
        return release, environment
    except (OSError, TypeError, ValueError, KeyError):
        logger.warning("Ignoring malformed build identity at {}", _IDENTITY_PATH)
        return fallback


@functools.cache
def _tags() -> dict[str, str]:
    try:
        distro = platform.freedesktop_os_release().get("PRETTY_NAME", "unknown")
    except OSError:
        distro = "unknown"
    return {
        "distro": distro,
        "desktop": os.environ.get("XDG_CURRENT_DESKTOP", "unknown"),
        "install": "flatpak" if in_flatpak() else "system",
    }


@functools.cache
def _user_directory() -> re.Pattern | None:
    """Match the user's name as a whole word, as in a checkout outside the home."""
    try:
        user = getpass.getuser()
    except (OSError, KeyError):
        return None
    if not user:
        return None
    names = "|".join(re.escape(name) for name in {user, paths.escaped(user)})
    return re.compile(rf"(?<!\w)(?:{names})(?!\w)")


def _scrub(value):
    """Replace the home directory with `~` and the user's name in a path, everywhere.

    A user named like a system directory (`lib`, `src`) also hides it in other paths.
    """
    if isinstance(value, str):
        user = _user_directory()
        value = paths.tilde(value)
        return user.sub("<user>", value) if user and "/" in value else value
    if isinstance(value, dict):
        return {key: _scrub(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    return value
