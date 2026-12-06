# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""The hardware-benchmark dialog: a staged view over the calibration run.

Clicking "Run" in the Hardware acceleration settings opens this modal, which walks
Prepare -> Measure -> Result. It is a view only: the engine is
`RecordingController.calibrate`, reached through the injected `start` and `cancel`
callbacks; the composition root owns the run and pushes the download, progress and
result back through `fetching()`, `advance()` and `finish()`. The speeds, the verdict
and each model's result line come from `calibration`.
"""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GObject, Gtk
from loguru import logger

from quoth import brand, calibration
from quoth.animation import DotField
from quoth.calibration import CellResult, Report, StartFn
from quoth.download_format import format_download_progress
from quoth.downloader import DownloadProgress
from quoth.models import AVAILABLE_MODELS, model_label, needs_openvino_encoder

_OUTER_GUTTER = 24


class BenchmarkDialog(Adw.Dialog):
    """The staged benchmark modal, shown with `.present(parent_window)`.

    It is driven by `start(models, devices, on_fetch, on_progress, on_done) -> bool`,
    which begins a run over the cells it displays (False if the engine is busy), and
    `cancel()`; the app pushes results back through `fetching`, `advance` and `finish`.
    `models` are the downloaded models the run measures, and must be non-empty: the
    caller (`app._open_benchmark`) guards the "no model installed" case. The result
    lists every catalogue model.
    """

    def __init__(
        self,
        models: list[str],
        devices: list[str],
        *,
        start: StartFn,
        cancel: Callable[[], None],
        motion_enabled: bool = True,
    ):
        super().__init__(title="Hardware benchmark")
        self._motion_enabled = motion_enabled
        self.set_follows_content_size(True)
        self.set_size_request(360, 360)
        self._start = start
        self._cancel = cancel
        self._models = models
        self._devices = devices
        self._cells = calibration.cell_order(models, devices)
        self._skipped = False
        self._cell_status: dict[tuple[str, str], Gtk.Label] = {}
        self._done_count = 0
        self._cancelled = False
        self._closed = False
        self._result_announced = False
        self._action_rows: list[Gtk.Box] = []

        self._stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self._stack.set_hhomogeneous(False)
        self._stack.set_vhomogeneous(False)
        # Each stage's actions, under the scroller so they stay in view however tall
        # the stage grows; they follow the stage stack.
        self._actions = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self._actions.set_vhomogeneous(False)
        for side in ("bottom", "start", "end"):
            getattr(self._actions, f"set_margin_{side}")(_OUTER_GUTTER)
        self._transition_ms = self._stack.get_transition_duration()
        if not self._motion_enabled:
            self._stack.set_transition_duration(0)
        self._stack.add_named(self._build_prepare(), "prepare")
        self._stack.add_named(self._build_measure(), "measure")
        self._stack.add_named(self._build_result(), "result")
        for prop in ("visible-child-name", "transition-duration"):
            self._stack.bind_property(
                prop, self._actions, prop, GObject.BindingFlags.SYNC_CREATE
            )
        # One dot field above the stages: idle before the run, flickering during
        # it, the winner's wave on the result; it stays while the text changes.
        self._field = DotField(motion_enabled=self._motion_enabled)
        self._content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        self._content.set_size_request(brand.STATUS_WIDTH, -1)
        self._content.append(self._field)
        self._content.append(self._stack)

        clamp = Adw.Clamp(maximum_size=brand.STATUS_WIDTH, child=self._content)
        for side in ("top", "bottom", "start", "end"):
            getattr(clamp, f"set_margin_{side}")(_OUTER_GUTTER)
        self._scroller = Gtk.ScrolledWindow(vexpand=True)
        self._scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._scroller.set_propagate_natural_height(True)
        self._scroller.set_child(clamp)

        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        toolbar.set_content(self._scroller)
        toolbar.add_bottom_bar(self._actions)
        self.set_child(toolbar)
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 480sp"))
        narrow.add_setter(self._content, "width-request", GObject.Value(int, -1))
        vertical = GObject.Value(Gtk.Orientation.__gtype__, Gtk.Orientation.VERTICAL)
        for actions in self._action_rows:
            narrow.add_setter(actions, "orientation", vertical)
        self.add_breakpoint(narrow)
        brand.pointer_cursors(toolbar)
        self.connect("closed", self._on_closed)

    def set_motion_enabled(self, enabled: bool) -> None:
        if enabled == self._motion_enabled:
            return
        self._motion_enabled = enabled
        self._stack.set_transition_duration(self._transition_ms if enabled else 0)
        self._field.set_motion_enabled(enabled)

    # --- stage 1: prepare ---

    def _build_prepare(self) -> Gtk.Widget:
        page = brand.status_column(
            None,
            "Find the fastest setup for your hardware",
            "Quoth benchmarks your downloaded models on available hardware. Automatic mode "
            "uses the fastest measured device for each model. Larger models can take longer."
            + calibration.preparation_note(self._devices),
        )
        page.set_valign(Gtk.Align.START)
        for side in ("top", "bottom", "start", "end"):
            getattr(page, f"set_margin_{side}")(0)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        box.set_margin_top(12)

        note = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        info = Gtk.Image.new_from_icon_name("dialog-information-symbolic")
        info.add_css_class("dim-label")
        info.set_valign(Gtk.Align.START)
        self._note = Gtk.Label(
            label=(
                "Close GPU- or NPU-heavy apps for more consistent results. "
                "You can run the benchmark anyway."
            )
        )
        self._note.set_wrap(True)
        self._note.set_xalign(0)
        self._note.set_hexpand(True)
        self._note.set_max_width_chars(44)
        self._note.add_css_class("dim-label")
        self._note.add_css_class("caption")
        note.append(info)
        note.append(self._note)
        box.append(note)

        cancel = Gtk.Button(label="Cancel")
        cancel.add_css_class("pill")
        cancel.connect("clicked", lambda *_: self.close())
        run = Gtk.Button(label="Run benchmark")
        run.add_css_class("pill")
        run.add_css_class("suggested-action")
        run.connect("clicked", lambda *_: self._on_run())
        self._action_row("prepare", cancel, run)

        page.append(box)
        return page

    # --- stage 2: measure ---

    def _build_measure(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)

        self._current = Gtk.Label(xalign=0)
        self._current.set_wrap(True)
        self._current.add_css_class("heading")
        self._bar = Gtk.ProgressBar()
        self._bar.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Benchmark progress"]
        )
        helper = Gtk.Label(label="Measuring how fast each device runs.", xalign=0)
        helper.set_wrap(True)
        helper.add_css_class("dim-label")
        helper.add_css_class("caption")

        self._cell_list = Gtk.ListBox()
        self._cell_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self._cell_list.add_css_class("boxed-list")
        for model, device in self._cells:
            row = Adw.ActionRow(title=f"{model_label(model)} on {device}")
            status = Gtk.Label(label="Waiting")
            # Wrap only when the row is too narrow, not to the shortest width.
            status.set_wrap(True)
            status.set_natural_wrap_mode(Gtk.NaturalWrapMode.NONE)
            status.add_css_class("dim-label")
            row.add_suffix(status)
            self._cell_status[(model, device)] = status
            self._cell_list.append(row)
        self._stop = Gtk.Button(label="Cancel", halign=Gtk.Align.CENTER)
        self._stop.add_css_class("pill")
        self._stop.connect("clicked", lambda *_: self._on_cancel())

        for w in (self._current, self._bar, helper, self._cell_list):
            box.append(w)
        self._action_row("measure", self._stop)
        return box

    # --- stage 3: result ---

    def _build_result(self) -> Gtk.Widget:
        page = brand.status_column(None, "Benchmark results", None)
        self._result_heading = page.get_first_child()
        page.set_valign(Gtk.Align.START)
        for side in ("top", "bottom", "start", "end"):
            getattr(page, f"set_margin_{side}")(0)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

        self._verdict = Gtk.Label()
        self._verdict.set_wrap(True)
        self._verdict.set_justify(Gtk.Justification.CENTER)
        box.append(self._verdict)

        self._result_list = Gtk.ListBox()
        self._result_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self._result_list.add_css_class("boxed-list")
        box.append(self._result_list)

        rerun = Gtk.Button(label="Re-run")
        rerun.add_css_class("pill")
        rerun.connect("clicked", lambda *_: self._on_run())
        self._done = Gtk.Button(label="Done")
        self._done.add_css_class("pill")
        self._done.add_css_class("suggested-action")
        self._done.connect("clicked", lambda *_: self.close())
        self._action_row("result", rerun, self._done)

        page.append(box)
        return page

    def _action_row(self, stage: str, *buttons: Gtk.Button) -> None:
        row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=10,
            halign=Gtk.Align.CENTER,
        )
        for button in buttons:
            row.append(button)
        self._action_rows.append(row)
        self._actions.add_named(row, stage)

    def _set_current(self, text: str) -> None:
        self._current.set_label(text)
        self._bar.update_property([Gtk.AccessibleProperty.DESCRIPTION], [text])

    # --- flow ---

    def _on_run(self) -> None:
        """Begin the run from the prepare stage, or repeat it from the result stage.

        A False from `start` means the engine is busy; the prepare note says why.
        """
        # Reset first: `start` reports before it returns when it joins a download.
        self._cancelled = False
        self._result_announced = False
        self._done_count = 0
        self._skipped = False
        for status in self._cell_status.values():
            status.set_label("Waiting")
        self._bar.set_fraction(0.0)
        self._show_next(0)
        if not self._start(
            self._models, self._devices, self.fetching, self.advance, self.finish
        ):
            logger.debug("Benchmark run refused")
            self._note.set_label(
                "Quoth is busy. Wait for the current operation to finish, then try again."
            )
            self._field.set_idle()
            self.set_title("Hardware benchmark")
            self._stack.set_visible_child_name("prepare")
            return
        self._stop.set_sensitive(True)
        self.set_title("Measuring your hardware")
        self._field.set_busy()
        self._stack.set_visible_child_name("measure")

    def _on_cancel(self) -> None:
        # A cell in flight cannot be interrupted; the run stops when it ends.
        logger.debug(
            "Benchmark cancel requested after {}/{} cells",
            self._done_count,
            len(self._cells),
        )
        self._cancelled = True
        self._stop.set_sensitive(False)
        self._set_current("Stopping after this measurement…")
        self._cancel()

    def fetching(self, model: str, progress: DownloadProgress) -> None:
        """Show `model`'s NPU encoder downloading; a fraction of 1.0 ends them all."""
        if self._closed or self._cancelled:
            return
        # Nothing is measured while files download.
        for status in self._cell_status.values():
            status.set_label("Waiting")
        if progress.fraction >= 1.0:
            self._bar.set_fraction(0.0)
            self._show_next(0)
            return
        for cell in self._cells:
            if cell[0] == model and needs_openvino_encoder(cell[1], model):
                self._cell_status[cell].set_label("Downloading")
        self._bar.set_fraction(progress.fraction)
        self._set_current(format_download_progress(progress))

    def _show_next(self, done: int) -> None:
        cell = self._cells[done]
        self._cell_status[cell].set_label("Measuring…")
        self._set_current(
            f"{calibration.measuring_label(*cell)} ({done + 1} of {len(self._cells)})"
        )

    def advance(
        self, done: int, total: int, model: str, device: str, result: CellResult
    ) -> None:
        """Mark a finished cell with its speed, advance the bar and show the next cell.

        The app pushes this once per cell; an attempted cell without a timing reads "No
        result", and a skipped one says its download failed.
        """
        if self._closed:
            return
        self._done_count = done
        self._bar.set_fraction(done / total)
        status = self._cell_status.get((model, device))
        if status is not None:
            if result.skipped:
                status.set_label(calibration.SKIPPED_LABEL)
                self._skipped = True
            elif result.compiled and result.ms is not None:
                status.set_label(calibration.speed_label(result.ms))
            else:
                status.set_label("No result")
        if done < total and not self._cancelled:
            self._show_next(done)

    def finish(self, report: Report | None) -> None:
        """Render the verdict and a row per catalogue model when the run ends.

        A `report` of None means the whole run raised, shown as an explicit failure.
        """
        if self._closed:
            return
        won = calibration.winners(report) if report is not None else {}
        if won:
            self._field.set_hardware(next(iter(won.values()))[0])
        else:
            self._field.set_idle()
        total = len(self._cells)
        measured = self._done_count if self._cancelled else total
        if self._cancelled:
            for cell in self._cells[self._done_count :]:
                self._cell_status[cell].set_label(calibration.NOT_MEASURED)
        if report is None:
            heading = "Benchmark failed"
            verdict = (
                "The benchmark couldn't finish. You can try again or close this window."
            )
        else:
            heading = "Benchmark results"
            verdict = calibration.verdict(won, measured=measured, total=total)
            if self._skipped:
                verdict += " " + calibration.MISSING_NOTE
        self._result_heading.set_label(heading)
        self._verdict.set_label(verdict)
        self._result_list.remove_all()
        if report is not None:
            for info in AVAILABLE_MODELS:
                self._result_list.append(self._result_row(info.name, won, measured))
        brand.pointer_cursors(self._result_list)
        self._done.set_label("Close" if report is None else "Done")
        self.set_title("Benchmark failed" if report is None else "Benchmark complete")
        self._stack.set_visible_child_name("result")
        if not self._result_announced:
            self._verdict.announce(verdict, Gtk.AccessibleAnnouncementPriority.MEDIUM)
            self._result_announced = True

    def _result_row(
        self, model: str, won: dict[str, tuple[str, float]], measured: int
    ) -> Gtk.Widget:
        """Build one model's result row from the first `measured` cells of the run.

        A model that is not downloaded stays in the list, dimmed, so the result never
        reads as if it failed. The row stays sensitive, as keyboard focus and screen
        readers skip insensitive rows and would miss the hint.
        """
        row = Adw.ActionRow(
            title=model_label(model),
            subtitle=calibration.model_result(
                model, won, self._models, self._devices, measured
            ),
        )
        if model in won:
            star = Gtk.Image.new_from_icon_name("starred-symbolic")
            star.add_css_class("accent")
            row.add_prefix(star)
            speed = Gtk.Label(label=calibration.speed_label(won[model][1]))
            speed.set_wrap(True)
            speed.add_css_class("dim-label")
            speed.add_css_class("numeric")
            row.add_suffix(speed)
        elif model not in self._models:
            row.add_css_class("dim-label")
        return row

    def _on_closed(self, *_args) -> None:
        """Stop the sweep when the dialog closes mid-run.

        A live run holds the engine and blocks recording, so it must not outlive the
        dialog.
        """
        if self._closed:
            return
        self._closed = True
        if self._stack.get_visible_child_name() == "measure" and not self._cancelled:
            logger.debug("Benchmark dialog closed mid-run; cancelling")
            self._cancelled = True
            self._cancel()
