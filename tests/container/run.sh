#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

# The whole test suite as CI runs it, for CI and `make test`'s container. Not on a
# desktop: its private D-Bus session would take over the desktop's accessibility bus.
set -euo pipefail

# The venv uses the system Python, whose `gi` is the one package linked in: system site
# packages would also load the system's pytest plugins against the venv's dependencies.
# The icons group lets the tray tests render the shipped icons.
uv venv --python /usr/bin/python3
uv sync --locked --group icons
gi_dir=$(/usr/bin/python3 -c 'import gi, os; print(os.path.dirname(gi.__file__))')
site=$(.venv/bin/python -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
ln -s "$gi_dir" "$site/gi"

# Every widget test runs on one virtual display, so coverage, enforced here rather than
# in addopts to keep single-file runs quick, sees every module.
export GDK_BACKEND=x11 GSK_RENDERER=cairo GTK_A11Y=test
exec dbus-run-session -- xvfb-run -a bash -e <<'SH'
uv run --locked python - <<'PY'
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, Gdk
if Gdk.Display.get_default() is None:
    raise SystemExit("GTK display unavailable; widget tests must run")
PY
uv run --locked pytest -ra --cov=quoth --cov-report=term-missing
SH
