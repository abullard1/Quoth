#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Focused GTK text buffer for the installed dictation check."""

import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402


def activate(application: Gtk.Application, output: Path) -> None:
    window = Gtk.ApplicationWindow(application=application, title="Quoth GTK target")
    window.set_default_size(640, 480)
    view = Gtk.TextView()
    window.set_child(view)

    def save(buf: Gtk.TextBuffer) -> None:
        output.write_text(buf.get_text(*buf.get_bounds(), False))

    view.get_buffer().connect("changed", save)
    window.present()
    view.grab_focus()


if __name__ == "__main__":
    app = Gtk.Application(application_id="dev.quoth.QuothTestTarget")
    app.connect("activate", activate, Path(sys.argv[1]))
    sys.exit(app.run([sys.argv[0]]))
