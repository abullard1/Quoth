# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""The Settings picker shared by overlay themes and app skins.

An expander row lists the bundled presets, then the user's shelf beneath a divider that
exists only while a shelf row does. Import copies a chosen local TOML file onto the
shelf without applying it; choosing a row copies it over the active file, after a
confirmation when that file is the user's own. A section supplies the noun, its bridge
and each row's visual; the two file formats stay separate.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Protocol

import gi
from loguru import logger

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from quoth import brand  # noqa: E402
from quoth.atomic_write import diagnostic  # noqa: E402

_LABEL_MAX = 60


def id_label(item_id: str, unnamed: str) -> str:
    """Return the label a picker id's filename gives, such as 'Catppuccin Mocha'."""
    words = item_id.removeprefix("user:").replace("-", " ").title()
    cleaned = "".join(ch if ch.isprintable() else " " for ch in words).strip()
    return cleaned[:_LABEL_MAX].rstrip() or unnamed


def mark_active(row: Adw.ActionRow) -> None:
    """Give the active row its check, and its name the state a list box would drop."""
    check = Gtk.Image(
        icon_name="object-select-symbolic",
        accessible_role=Gtk.AccessibleRole.PRESENTATION,
    )
    check.add_css_class("dim-label")
    row.add_suffix(check)
    # A list box overwrites its rows' selected state, so the name carries it.
    row.reset_relation(Gtk.AccessibleRelation.LABELLED_BY)
    row.update_property([Gtk.AccessibleProperty.LABEL], [f"{row.get_title()} Active"])


class ShelfBridge(Protocol):
    """The app-side operations a picker needs, as both kinds' bridges carry them."""

    shelf: Callable[[], list[str]]  # the 'user:<stem>' ids, re-read on every render
    current: Callable[[], str | None]  # the applied id, None for the user's own file
    apply: Callable[[str], None]  # copy a preset or shelf file over the active file
    import_file: Callable[[Path], str]  # copy one local TOML file to the shelf


class ShelfPicker[T]:
    """One kind's expander row of presets and shelf rows, with its Import button.

    `read` returns an id's parsed file, or None when it cannot be read; `decorate` adds
    a row's visual and tooltip; `refresh` re-renders the rows from disk, which calls
    `fill` again.
    """

    def __init__(
        self,
        noun: str,
        bridge: ShelfBridge,
        *,
        replace: tuple[str, str],
        presets: list[str],
        read: Callable[[str], T | None],
        label: Callable[[str], str],
        decorate: Callable[[Adw.ActionRow, str, T], None],
        refresh: Callable[[], None],
        toast: Callable[[str], None],
    ):
        self._noun = noun
        self._bridge = bridge
        self._replace = replace  # the confirmation's heading and its body's template
        self._presets = presets
        self._read = read
        self._label = label
        self._decorate = decorate
        self._refresh = refresh
        self._toast = toast
        self._window: Adw.PreferencesWindow | None = None
        self.expander: Adw.ExpanderRow | None = None
        self.rows: dict[str, Adw.ActionRow] = {}
        self._shelf_divider: Gtk.ListBoxRow | None = None
        self._import_button: Gtk.Button | None = None
        self._import_cancellable: Gio.Cancellable | None = None

    def build(
        self, window: Adw.PreferencesWindow, *, title: str, tooltip: str
    ) -> Adw.ExpanderRow:
        """Return the expander row, empty until `fill`; `window` parents the dialogs."""
        self._window = window
        self.expander = Adw.ExpanderRow(title=title, tooltip_text=tooltip)
        # Named by its title: an expander row has no name of its own, and GTK
        # would otherwise take its tooltip.
        self.expander.update_property([Gtk.AccessibleProperty.LABEL], [title])
        # The subtitle can carry a file's own [meta] name.
        self.expander.set_use_markup(False)
        self._import_button = Gtk.Button(label="Import…", valign=Gtk.Align.CENTER)
        self._import_button.set_tooltip_text(
            f"Adds a .toml {self._noun} to this list without applying it"
        )
        # The label child names the button through a relation that outranks the
        # label property, so a screen reader would hear only "Import…".
        self._import_button.reset_relation(Gtk.AccessibleRelation.LABELLED_BY)
        self._import_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [f"Import {self._noun}"]
        )
        self._import_button.connect("clicked", self._on_import_clicked)
        self.expander.add_suffix(self._import_button)
        return self.expander

    def close(self) -> None:
        """Release the window and cancel a pending import."""
        if self._import_cancellable is not None:
            self._import_cancellable.cancel()
            self._import_cancellable = None
        self._window = None

    def fill(self, on_disk: str | None) -> str | None:
        """Rebuild the preset and shelf rows, marking `on_disk` active.

        Returns the active row's id, or None when the active file is the user's own.

        The shelf is re-listed on every fill, so new files appear on the next render
        without a directory monitor. Rebuilding emits no `activated`, so it may run
        from a row's own handler.
        """
        for row in self.rows.values():
            self.expander.remove(row)
        self.rows.clear()
        if self._shelf_divider is not None:
            self.expander.remove(self._shelf_divider)
            self._shelf_divider = None
        for item_id in self._presets:
            if row := self._row(item_id, on_disk):
                self.expander.add_row(row)
                self.rows[item_id] = row
        for item_id in self._bridge.shelf():
            if row := self._row(item_id, on_disk):
                self.add_shelf_row(item_id, row)
        return self._active(on_disk)

    def _active(self, on_disk: str | None) -> str | None:
        # A shelf file can change after identification, so only a surviving row
        # identifies the active file; anything else is the user's own.
        return on_disk if on_disk in self.rows else None

    def add_shelf_row(self, item_id: str, row: Adw.ActionRow) -> None:
        if self._shelf_divider is None:
            self._shelf_divider = self._divider_row()
            self.expander.add_row(self._shelf_divider)
        self.expander.add_row(row)
        self.rows[item_id] = row

    def _divider_row(self) -> Gtk.ListBoxRow:
        """Build the caption row separating shipped presets from the user's shelf.

        A plain row, not an ActionRow, so it reads as a heading rather than a peer row.
        """
        label = Gtk.Label(label=f"Your {self._noun}s", xalign=0)
        label.add_css_class("caption-heading")
        label.add_css_class("dim-label")
        label.set_margin_top(14)
        label.set_margin_bottom(4)
        label.set_margin_start(12)
        row = Gtk.ListBoxRow()
        row.set_child(label)
        row.set_activatable(False)
        row.set_selectable(False)
        row.set_focusable(False)
        return row

    def _row(self, item_id: str, on_disk: str | None) -> Adw.ActionRow | None:
        """Build one row, or return None when its file cannot be read.

        The active row gets the marker and is not activatable, so a stray click cannot
        rewrite the active file with what it already holds.
        """
        item = self._read(item_id)
        if item is None:
            return None
        # The [meta] name over the filename's label, and the credit. The loader caps and
        # sanitises them and markup stays off, so a shared file cannot spoof or restyle
        # the picker.
        row = Adw.ActionRow(title=item.meta.name or self._label(item_id))
        row.set_use_markup(False)
        if item.meta.author:
            row.set_subtitle(f"by {item.meta.author}")
        self._decorate(row, item_id, item)
        if item_id == on_disk:
            mark_active(row)
        else:
            row.set_activatable(True)
            row.connect("activated", lambda _row, picked=item_id: self._select(picked))
        return row

    def _select(self, item_id: str) -> None:
        on_disk = self._active(self._bridge.current())
        # The copy replaces the user's own file whole, so only then does choosing ask.
        if on_disk is None:
            self._confirm_replace(item_id)
        elif item_id != on_disk:
            self._apply(item_id)

    def _confirm_replace(self, item_id: str) -> None:
        """Ask before copying `item_id` over the user's own file, which it replaces."""
        window = self._window
        if window is None:
            return

        def replace() -> None:
            if self._window is window:
                self._apply(item_id)

        heading, body = self._replace
        brand.confirm(
            window, heading, body.format(label=self._label(item_id)), "Replace", replace
        )

    def _apply(self, item_id: str) -> None:
        try:
            self._bridge.apply(item_id)
        except ValueError as exc:
            logger.warning(
                "Could not apply {} {}: {}", self._noun, diagnostic(item_id), exc
            )
            self._toast(str(exc))
        except OSError as exc:
            logger.error(
                "Could not apply {} {}: {}", self._noun, diagnostic(item_id), exc
            )
            self._toast(
                f"Couldn't confirm the change. Check the selected {self._noun}."
            )
        self._refresh()  # to the truth on disk, applied or not

    def _on_import_clicked(self, button: Gtk.Button) -> None:
        if self._import_cancellable is not None or self._window is None:
            return
        button.set_sensitive(False)
        window = self._window
        cancellable = Gio.Cancellable()
        self._import_cancellable = cancellable
        toml = Gtk.FileFilter()
        # The expander's title names the kind, as in "App skins (*.toml)".
        toml.set_name(f"{self.expander.get_title()}s (*.toml)")
        toml.add_pattern("*.toml")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(toml)
        dialog = Gtk.FileDialog(title=f"Import {self._noun}", filters=filters)
        dialog.set_default_filter(toml)
        dialog.open(
            window,
            cancellable,
            lambda chooser, result: self._on_import_file_chosen(
                chooser, result, window, cancellable
            ),
        )

    def _on_import_file_chosen(
        self,
        dialog: Gtk.FileDialog,
        result,
        window: Adw.PreferencesWindow,
        cancellable: Gio.Cancellable,
    ) -> None:
        noun = self._noun
        error: GLib.Error | None = None
        try:
            file = dialog.open_finish(result)
        except GLib.Error as exc:
            file = None
            error = exc

        if self._window is not window or self._import_cancellable is not cancellable:
            return
        self._import_cancellable = None
        self._import_button.set_sensitive(True)

        if error is not None:
            if any(
                error.matches(domain, code)
                for domain, code in (
                    (Gtk.DialogError.quark(), Gtk.DialogError.CANCELLED),
                    (Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED),
                    (Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED),
                )
            ):
                return
            logger.error("Could not choose {} file: {}", noun, error)
            self._toast(f"Couldn't open the {noun} file")
            return

        path = file.get_path()
        if path is None:
            # The scheme alone: a remote URI names the account and the host.
            logger.warning(
                "Rejected {} import: a {} location has no local path",
                noun,
                file.get_uri_scheme(),
            )
            self._toast(f"Choose a local {noun} file")
            return
        try:
            item_id = self._bridge.import_file(Path(path))
        except ValueError as exc:
            logger.warning("Rejected {} import {}: {}", noun, path, exc)
            self._toast(str(exc))
            return
        except OSError as exc:
            logger.error("Could not import {} file {}: {}", noun, path, exc)
            self._refresh()
            self.expander.set_expanded(True)
            self._toast(f"Couldn't confirm the import. Check the {noun} list.")
            return

        self._refresh()
        if row := self.rows.get(item_id):
            self._focus_when_mapped(row, item_id, window)
        self.expander.set_expanded(True)
        self._toast(f"{noun.capitalize()} imported. Select it to apply.")

    def _focus_when_mapped(
        self, row: Adw.ActionRow, item_id: str, window: Adw.PreferencesWindow
    ) -> None:
        def focus_imported_row() -> bool:
            if (
                self._window is window
                and self.rows.get(item_id) is row
                and row.get_mapped()
            ):
                row.grab_focus()
            return False

        map_handler: int | None = None

        def focus_after_map(_row=None) -> None:
            nonlocal map_handler
            if map_handler is not None:
                row.disconnect(map_handler)
                map_handler = None
            GLib.idle_add(focus_imported_row)

        if row.get_mapped():
            focus_after_map()
        else:
            map_handler = row.connect("map", focus_after_map)
