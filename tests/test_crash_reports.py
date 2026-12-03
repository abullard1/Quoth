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

from quoth import __version__, crash_reports, log


@pytest.fixture(autouse=True)
def _fresh_run(monkeypatch):
    monkeypatch.setattr(crash_reports, "_reported", set())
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


def test_an_installed_package_keeps_its_frames_in_app():
    from sentry_sdk.utils import set_in_app_in_frames

    options = crash_reports._options()
    frames = [
        {"module": "quoth.whisper", "abs_path": "/app/lib/site-packages/quoth/a.py"},
        {"module": "urllib.request", "abs_path": "/usr/lib/dist-packages/urllib.py"},
    ]
    set_in_app_in_frames(frames, None, options["in_app_include"])

    assert [frame["in_app"] for frame in frames] == [True, False]


# CPython 3.12 and 3.14 dumps from a package in dist-packages: the crashing thread need
# not come first, and 3.14 names threads and appends the C stack.
_DUMPS = [
    """Fatal Python error: Segmentation fault

Thread 0x00007a100b4ff6c0 (most recent call first):
  File "/usr/lib/python3/dist-packages/quoth/listener.py", line 322 in _read_loop

Current thread 0x00007e17aeffe6c0 (most recent call first):
  File "/usr/lib/python3/dist-packages/quoth/ui/view.py", line 9 in draw
  File "/usr/lib/python3/dist-packages/quoth/_vendor/sentry_sdk/a.py", line 1 in run
  File "~/src/quoth/.venv/lib/python3.12/site-packages/gi/b.py", line 2 in call
  File "/usr/lib/python3/dist-packages/quoth/whisper.py", line 250 in __init__
""",
    """Fatal Python error: Segmentation fault

Current thread 0x000076a243c8e740 [quoth] (most recent call first):
  File "/usr/lib/python3/dist-packages/quoth/ui/view.py", line 9 in draw
  File "/usr/lib/python3/dist-packages/quoth/_vendor/sentry_sdk/a.py", line 1 in run
  File "~/src/quoth/.venv/lib/python3.12/site-packages/gi/b.py", line 2 in call
  File "/usr/lib/python3/dist-packages/quoth/whisper.py", line 250 in __init__

Current thread's C stack trace (most recent call first):
  Binary file "/usr/bin/python3.14", at _Py_DumpStack+0x30 [0x4b18b0]
""",
]


@pytest.mark.parametrize("stack", _DUMPS)
def test_a_native_crash_is_grouped_by_the_crashing_thread(stack):
    package = Path("/usr/lib/python3/dist-packages/quoth")
    frames = crash_reports._native_frames(stack, package)

    assert [(frame["function"], frame.get("module")) for frame in frames] == [
        ("__init__", "quoth.whisper"),
        ("call", None),
        ("run", None),
        ("draw", "quoth.ui.view"),
    ]
    assert crash_reports._native_frames("Fatal Python error: Aborted\n", package) == []


_RUN = {"release": "quoth@0.1.0", "environment": "production", "package": "/q/quoth"}


@pytest.mark.parametrize(
    "saved",
    [
        "not json",
        json.dumps(["quoth@0.1.0"]),
        json.dumps(_RUN),
        json.dumps({**_RUN, "tags": ["NPU"]}),
        json.dumps({**_RUN, "tags": {"device": 1}}),
        json.dumps({**_RUN, "tags": {"device": "NPU\n"}}),
        json.dumps({**_RUN, "package": None, "tags": {}}),
    ],
)
def test_an_unusable_saved_context_is_dropped(saved, tmp_path, monkeypatch):
    path = tmp_path / "crash.prev.json"
    path.write_text(saved)
    monkeypatch.setattr(log, "previous_crash_context", path)

    assert crash_reports._saved_context() is None


def test_the_saved_context_reads_back_what_quoth_writes(tmp_path, monkeypatch):
    # One file stands in for both, so the context written is the one read back.
    monkeypatch.setattr(log, "crash_context", tmp_path / "crash.json")
    monkeypatch.setattr(log, "previous_crash_context", tmp_path / "crash.json")
    monkeypatch.setattr(crash_reports, "_device", "NPU")
    monkeypatch.setattr(crash_reports, "_openvino_active", None)
    crash_reports.note_context(True)
    written = json.loads(log.crash_context.read_text())

    assert written["tags"] == {
        **crash_reports._tags(),
        "device": "NPU",
        "openvino_active": "true",
    }
    assert written["package"] == os.path.dirname(crash_reports.__file__)
    assert crash_reports._saved_context() == written
    assert not log.previous_crash_context.exists()


def test_a_stack_without_saved_context_is_described_by_this_run(tmp_path, monkeypatch):
    import sentry_sdk

    sent = []
    monkeypatch.setattr(
        sentry_sdk, "capture_event", lambda event, hint: sent.append(event)
    )
    monkeypatch.setattr(crash_reports, "_enabled", True)
    monkeypatch.setattr(crash_reports, "_tags", lambda: {"install": "system"})
    monkeypatch.setattr(crash_reports, "_device", "CPU")
    monkeypatch.setattr(log, "previous_crash_log", tmp_path / "crash.prev.log")
    monkeypatch.setattr(log, "previous_crash_context", tmp_path / "crash.prev.json")
    log.previous_crash_log.write_text("Fatal Python error: Aborted\n")
    crash_reports.report_native_crash()

    (event,) = sent
    assert (event["release"], event["environment"]) == crash_reports._identity()
    assert event["tags"] == {"install": "system", "device": "CPU"}


def test_a_native_crash_never_takes_the_sending_runs_tags(monkeypatch):
    monkeypatch.setattr(crash_reports, "_tags", lambda: {"install": "system"})
    monkeypatch.setattr(crash_reports, "_device", "GPU")
    monkeypatch.setattr(crash_reports, "_openvino_active", True)
    native = {"exception": {"values": [{"type": "NativeCrash"}]}, "tags": {}}
    error = {"exception": {"values": [{"type": "RuntimeError"}]}}

    assert crash_reports._prepare(native, {})["tags"] == {}
    assert crash_reports._prepare(error, {})["tags"] == {
        "install": "system",
        "device": "GPU",
        "openvino_active": "true",
    }
