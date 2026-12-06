# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Tests for `crash_reports`.

Reports stay off unless asked for, and carry only exceptions when on.
"""

import getpass
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from quoth import __version__, crash_reports, log, paths


@pytest.fixture(autouse=True)
def _fresh_run(monkeypatch):
    monkeypatch.setattr(crash_reports, "_reported", set())
    monkeypatch.setattr(crash_reports, "_context_warned", False)
    crash_reports._user_directory.cache_clear()


def test_context_tag_distinguishes_requested_device_from_observed_offload(monkeypatch):
    monkeypatch.setattr(crash_reports, "_device", "NPU")
    monkeypatch.setattr(crash_reports, "_openvino_active", None)
    monkeypatch.setattr(crash_reports, "_tags", lambda: {})

    def tags():
        crash_reports._reported.clear()
        return crash_reports._prepare(
            {"exception": {"values": [{"type": "RuntimeError"}]}}, {}
        )["tags"]

    assert tags() == {"device": "NPU"}
    crash_reports.note_context(False)
    assert tags() == {"device": "NPU", "openvino_active": "false"}
    crash_reports.note_context(True)
    assert tags() == {"device": "NPU", "openvino_active": "true"}
    crash_reports.note_context(None)
    assert tags() == {"device": "NPU"}


@pytest.mark.parametrize(
    ("release", "environment"),
    [
        (f"quoth@{__version__}", "production"),
        (f"quoth@{__version__}+g{'a' * 40}", "candidate"),
        (f"quoth@{__version__}+g{'b' * 40}", "development"),
    ],
)
def test_build_identity_accepts_release_formats(
    release, environment, tmp_path, monkeypatch
):
    identity = tmp_path / "build-identity.json"
    identity.write_text(json.dumps({"release": release, "environment": environment}))
    monkeypatch.setattr(crash_reports, "_IDENTITY_PATH", identity)
    crash_reports._identity.cache_clear()

    assert crash_reports._identity() == (release, environment)


def test_build_identity_is_exact_and_read_once(tmp_path, monkeypatch):
    identity = tmp_path / "build-identity.json"
    candidate = {
        "release": f"quoth@{__version__}+g{'a' * 40}",
        "environment": "candidate",
    }
    identity.write_text(json.dumps(candidate))
    monkeypatch.setattr(crash_reports, "_IDENTITY_PATH", identity)
    crash_reports._identity.cache_clear()

    assert crash_reports._identity() == tuple(candidate.values())
    identity.write_text("not json")
    assert crash_reports._identity() == tuple(candidate.values())


def test_absent_build_identity_uses_development_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(crash_reports, "_IDENTITY_PATH", tmp_path / "missing.json")
    crash_reports._identity.cache_clear()

    assert crash_reports._identity() == (
        f"quoth@{__version__}+dev",
        "development",
    )


@pytest.mark.parametrize(
    "contents",
    [
        "not json",
        json.dumps({"release": f"quoth@{__version__}", "environment": "candidate"}),
        json.dumps(
            {
                "release": f"quoth@{__version__}",
                "environment": "production",
                "extra": True,
            }
        ),
    ],
)
def test_malformed_build_identity_falls_back(contents, tmp_path, monkeypatch):
    identity = tmp_path / "build-identity.json"
    identity.write_text(contents)
    monkeypatch.setattr(crash_reports, "_IDENTITY_PATH", identity)
    crash_reports._identity.cache_clear()

    assert crash_reports._identity() == (
        f"quoth@{__version__}+dev",
        "development",
    )


def test_colocated_vendor_path_is_added_once(tmp_path, monkeypatch):
    vendor = tmp_path / "_vendor"
    vendor.mkdir()
    monkeypatch.setattr(crash_reports, "_VENDOR_DIR", vendor)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    crash_reports._add_vendor_path.cache_clear()

    crash_reports._add_vendor_path()
    crash_reports._add_vendor_path()

    assert sys.path.count(str(vendor)) == 1


def test_sdk_lifecycle_and_privacy(tmp_path):
    env = os.environ.copy()
    # The package sits under HOME, as in a source checkout, so stack frames carry the
    # home path that must not reach a report.
    env["HOME"] = str(Path(crash_reports.__file__).parents[1])
    env["XDG_STATE_HOME"] = str(tmp_path)
    env["SENTRY_SPOTLIGHT"] = "http://127.0.0.1:65535/stream"
    result = subprocess.run(
        [sys.executable, Path(__file__).parent / "fixtures" / "crash_privacy_probe.py"],
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
    )

    assert result.returncode == 0, result.stderr


def test_a_startup_without_consent_never_loads_the_sdk(tmp_path):
    # The import alone costs about 160 ms of startup, so it waits for consent.
    script = """
import sys
from quoth import crash_reports
crash_reports.set_enabled(False)
crash_reports.report_native_crash()
assert "sentry_sdk" not in sys.modules
"""
    env = os.environ.copy()
    env["XDG_STATE_HOME"] = str(tmp_path)
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
    )

    assert result.returncode == 0, result.stderr


def test_native_crash_stays_local_without_consent(tmp_path, monkeypatch):
    previous = tmp_path / "crash.prev.log"
    previous.write_text("Fatal Python error: Segmentation fault\n")
    monkeypatch.setattr(log, "previous_crash_log", previous)
    monkeypatch.setattr(crash_reports, "_enabled", False)

    crash_reports.report_native_crash()

    assert previous.exists()


def test_a_repeating_failure_is_reported_once_per_run(monkeypatch):
    monkeypatch.setattr(crash_reports, "_tags", lambda: {})

    def event(line):
        frame = {"filename": "quoth/overlay.py", "function": "_draw", "lineno": line}
        values = [{"type": "RuntimeError", "stacktrace": {"frames": [frame]}}]
        return {"exception": {"values": values}}

    assert crash_reports._prepare(event(146), {}) is not None
    assert crash_reports._prepare(event(146), {}) is None
    assert crash_reports._prepare(event(152), {}) is not None


def test_a_broken_sdk_leaves_reporting_off_and_the_app_running(monkeypatch, caplog):
    import sentry_sdk

    def broken_init(**_options):
        raise TypeError("unknown option")

    monkeypatch.setattr(crash_reports, "_enabled", False)
    monkeypatch.setattr(sentry_sdk, "init", broken_init)
    caplog.set_level("ERROR")

    crash_reports.set_enabled(True)

    assert crash_reports._enabled is False
    assert [r.levelname for r in caplog.records] == ["ERROR"]


def test_an_unreadable_native_stack_stays_local(tmp_path, monkeypatch):
    previous = tmp_path / "crash.prev.log"
    previous.mkdir()
    monkeypatch.setattr(log, "previous_crash_log", previous)
    monkeypatch.setattr(crash_reports, "_enabled", True)

    crash_reports.report_native_crash()

    assert previous.exists()


def test_a_path_outside_home_never_names_the_user(monkeypatch):
    # A checkout or venv on another drive, in a directory named for the user or with
    # the name as a word in it.
    monkeypatch.setattr(getpass, "getuser", lambda: "alice")
    frames = [
        "/run/media/alice/src/alice/quoth/app.py",
        "/mnt/alice-projects/quoth/app.py",
        "/home/alice.work/app.py",
        "/opt/malice/x.py",
        "/opt/alice2/alice_x/x.py",
    ]

    assert crash_reports._scrub({"frames": frames, "function": "alice"}) == {
        "frames": [
            "/run/media/<user>/src/<user>/quoth/app.py",
            "/mnt/<user>-projects/quoth/app.py",
            "/home/<user>.work/app.py",
            "/opt/malice/x.py",
            "/opt/alice2/alice_x/x.py",
        ],
        "function": "alice",
    }


@pytest.fixture
def report_crash(crash_dir, monkeypatch):
    """Report a previous native crash and return the event and hint queued for it."""
    import sentry_sdk

    sent = []
    monkeypatch.setattr(
        sentry_sdk, "capture_event", lambda event, hint: sent.append((event, hint))
    )
    monkeypatch.setattr(crash_reports, "_enabled", True)
    monkeypatch.setattr(crash_reports, "_device", None)
    monkeypatch.setattr(crash_reports, "_openvino_active", None)

    def report(stack="Fatal Python error: Aborted\n"):
        log.previous_crash_log.write_text(stack)
        crash_reports.report_native_crash()
        (queued,) = sent
        return queued

    return report


def test_a_non_ascii_name_is_hidden_in_a_native_crash(monkeypatch, report_crash):
    # faulthandler writes non-ASCII as escapes, as in this dump.
    monkeypatch.setenv("HOME", "/home/józef")
    monkeypatch.setattr(paths, "_HOME", paths._home_pattern())
    monkeypatch.setattr(getpass, "getuser", lambda: "józef")
    log.previous_crash_context.write_text(
        json.dumps({**crash_reports._context(), "package": "/home/józef/Übung/quoth"})
    )
    event, hint = report_crash(
        "Fatal Python error: Segmentation fault\n\n"
        "Current thread 0x0001 (most recent call first):\n"
        '  File "/mnt/j\\xf3zef/x.py", line 1 in load\n'
        '  File "/home/j\\xf3zef/\\xdcbung/quoth/app.py", line 2 in run\n'
    )

    frames = event["exception"]["values"][0]["stacktrace"]["frames"]
    assert [(frame["abs_path"], frame.get("module")) for frame in frames] == [
        ("~/\\xdcbung/quoth/app.py", "quoth.app"),
        ("/mnt/<user>/x.py", None),
    ]
    assert "zef" not in hint["attachments"][0].bytes.decode()


def test_each_report_leaves_a_local_trace_without_its_contents(monkeypatch, caplog):
    monkeypatch.setattr(crash_reports, "_tags", lambda: {})
    caplog.set_level("DEBUG")

    def event():
        return {"exception": {"values": [{"type": "RuntimeError", "value": "private"}]}}

    crash_reports._prepare(event(), {})
    crash_reports._prepare(event(), {})
    crash_reports._prepare({"message": "private"}, {})
    crash_reports._options()["transport"].on_dropped_event(None, "network")

    assert [r.getMessage() for r in caplog.records] == [
        "Error report queued",
        "Error report dropped: a repeat this run",
        "Error report dropped: not an exception",
        "Error report not sent (network)",
    ]
    assert {r.levelname for r in caplog.records} == {"DEBUG"}


def test_only_quoths_frames_are_app_code_wherever_it_runs(monkeypatch):
    from sentry_sdk.client import _get_options
    from sentry_sdk.utils import set_in_app_in_frames

    # Started from the home folder, which also holds a uv-managed Python.
    monkeypatch.chdir(Path.home())
    options = _get_options(**crash_reports._options())
    stdlib = f"{Path.home()}/.local/share/uv/python/cpython-3.12/lib/python3.12/json.py"
    frames = [
        {"module": "quoth.whisper", "abs_path": "/app/lib/site-packages/quoth/a.py"},
        {"module": "urllib.request", "abs_path": "/usr/lib/dist-packages/urllib.py"},
        {"module": "json", "abs_path": stdlib},
    ]
    set_in_app_in_frames(
        frames,
        options["in_app_exclude"],
        options["in_app_include"],
        options["project_root"],
    )

    assert [frame.get("in_app") for frame in frames] == [True, False, None]


# A 3.14 dump from a package in dist-packages: the crashing thread need not come first,
# threads are named, and the C stack follows (3.12 has neither).
_DUMP = """Fatal Python error: Segmentation fault

Thread 0x00007a100b4ff6c0 [evdev] (most recent call first):
  File "/usr/lib/python3/dist-packages/quoth/listener.py", line 322 in _read_loop

Current thread 0x000076a243c8e740 [quoth] (most recent call first):
  File "/usr/lib/python3/dist-packages/quoth/ui/view.py", line 9 in draw
  File "/usr/lib/python3/dist-packages/quoth/_vendor/sentry_sdk/a.py", line 1 in run
  File "~/src/quoth/.venv/lib/python3.12/site-packages/gi/b.py", line 2 in call
  File "/usr/lib/python3/dist-packages/quoth/whisper.py", line 250 in __init__

Current thread's C stack trace (most recent call first):
  Binary file "/usr/bin/python3.14", at _Py_DumpStack+0x30 [0x4b18b0]
"""


def test_a_native_crash_is_grouped_by_the_crashing_thread():
    package = Path("/usr/lib/python3/dist-packages/quoth")
    frames = crash_reports._native_frames(_DUMP, package)

    assert [(frame["function"], frame.get("module")) for frame in frames] == [
        ("__init__", "quoth.whisper"),
        ("call", None),
        ("run", None),
        ("draw", "quoth.ui.view"),
    ]
    assert crash_reports._native_frames("Fatal Python error: Aborted\n", package) == []


def _this_run():
    crash_reports.save_context()
    context = json.loads(log.crash_context.read_text())
    del context["package"]
    return context


@pytest.mark.parametrize(
    "saved",
    [None, "not json", "[]", json.dumps({"release": "quoth@0.1.0", "tags": []})],
)
def test_a_crash_without_a_usable_context_is_described_by_this_run(saved, report_crash):
    if saved is not None:
        log.previous_crash_context.write_text(saved)
    event, _ = report_crash()

    assert {
        key: event[key] for key in ("release", "environment", "tags")
    } == _this_run()


def test_a_crash_is_described_by_the_run_that_crashed(report_crash):
    crash_reports.note_device("NPU")
    crash_reports.note_context(True)
    log.crash_context.replace(log.previous_crash_context)
    crash_reports.note_device("CPU")
    package = os.path.dirname(crash_reports.__file__)
    event, _ = report_crash(
        "Fatal Python error: Aborted\n\n"
        "Current thread 0x1 [quoth] (most recent call first):\n"
        f'  File "{package}/whisper.py", line 1 in run\n'
    )

    (frame,) = event["exception"]["values"][0]["stacktrace"]["frames"]
    assert frame["module"] == "quoth.whisper"
    assert event["tags"] == {
        **_this_run()["tags"],
        "device": "NPU",
        "openvino_active": "true",
    }
    assert not log.previous_crash_context.exists()


@pytest.mark.parametrize(
    ("stack", "cause"),
    [
        ("Fatal Python error: Aborted\n", "Aborted"),
        (
            "ggml: ggml.c:12: GGML_ASSERT(x) failed\nFatal Python error: Aborted\n",
            "ggml.c:12: GGML_ASSERT(x) failed",
        ),
    ],
)
def test_a_native_crash_is_grouped_by_its_cause(stack, cause, report_crash):
    event, _ = report_crash(stack)
    assert event["fingerprint"] == ["{{ default }}", cause]


def test_a_context_that_cannot_be_saved_warns_once(monkeypatch, tmp_path, caplog):
    caplog.set_level("DEBUG")
    monkeypatch.setattr(log, "crash_context", tmp_path / "missing" / "crash.json")
    crash_reports.save_context()
    crash_reports.save_context()
    assert [r.levelname for r in caplog.records] == ["WARNING", "DEBUG"]
