# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Edit local vocabulary on a private Settings subpage."""

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gtk

from quoth import brand
from quoth.config import Config
from quoth.dictionary import (
    MAX_ENTRIES,
    MAX_FIELD_LENGTH,
    evaluate_dictionary,
    validate_dictionary,
)

_PRIVATE_HINTS = Gtk.InputHints.PRIVATE | Gtk.InputHints.NO_SPELLCHECK
_CHANGED = "Dictionary changed. Review your edit."
_LOCKED = "Your settings administrator has locked this dictionary."


def _field(title: str) -> Adw.EntryRow:
    row = Adw.EntryRow(title=title, input_hints=_PRIVATE_HINTS)
    row.get_delegate().set_max_length(MAX_FIELD_LENGTH)
    return row


class DictionaryPage(Adw.NavigationPage):
    def __init__(self, config: Config, window: Adw.PreferencesWindow):
        toolbar = Adw.ToolbarView()
        super().__init__(title="Custom dictionary", child=toolbar)
        toolbar.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage()
        toolbar.set_content(page)
        self._config = config
        self._window = window
        self._restore_search = window.get_search_enabled()
        self._editing: tuple[str, str] | None = None
        self._rows = []
        self._undo: Adw.Toast | None = None

        self._translation = Adw.Banner(
            title="Dictionary hints and replacements pause while Translate to English is on."
        )
        toolbar.add_top_bar(self._translation)
        self._lock = Adw.Banner(title=_LOCKED)
        toolbar.add_top_bar(self._lock)
        self._review = Adw.Banner(button_label="Review list…")
        self._review.connect("button-clicked", self._confirm_repair)
        toolbar.add_top_bar(self._review)

        self._form = Adw.PreferencesGroup(
            description="Add names and words Quoth often misses. A short list helps "
            "it focus on the spellings you need. Terms stay on this device."
        )
        page.add(self._form)
        self._spelling = _field("New term")
        self._alias = _field("Heard as (optional)")
        for field in (self._spelling, self._alias):
            self._form.add(field)
            field.connect("changed", self._draft_changed)
            field.connect("entry-activated", self._submit)

        self._message = Gtk.Label(wrap=True, xalign=0, use_markup=False)
        self._form.add(self._message)
        self._save = Gtk.Button(label="Add")
        self._save.add_css_class("suggested-action")
        self._save.connect("clicked", self._submit)
        self._cancel = Gtk.Button(label="Cancel", visible=False)
        self._cancel.connect("clicked", lambda _button: self._reset_form())
        self._form.add(brand.action_row([self._cancel, self._save]))

        self._saved = Adw.PreferencesGroup(title="Saved terms")
        page.add(self._saved)
        self._clear = Gtk.Button(label="Clear all")
        self._clear.add_css_class("flat")
        self._clear.connect("clicked", self._confirm_clear)
        self._saved.set_header_suffix(self._clear)

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)
        self.connect("shown", lambda _page: self._spelling.grab_focus())

        self._changed = config.connect_changed(self._on_setting)
        self._writable = config.settings.connect(
            "writable-changed::custom-dictionary", lambda *_: self._refresh_controls()
        )
        self._read()
        self._translation.set_revealed(config.translate)
        window.set_search_enabled(False)
        brand.pointer_cursors(self)

    def close(self):
        if self._undo is not None:
            self._undo.dismiss()
        self._config.settings.disconnect(self._changed)
        self._config.settings.disconnect(self._writable)
        self._window.set_search_enabled(self._restore_search)
        self._window = None

    def _on_key(self, _keys, keyval, _code, _state) -> bool:
        if keyval == Gdk.KEY_Escape and self._editing is not None:
            self._reset_form()
            return True
        return False

    def _on_setting(self, name: str):
        if name == "translate":
            self._translation.set_revealed(self._config.translate)
        elif name == "custom_dictionary":
            self._read()
            if self._editing or self._spelling.get_text() or self._alias.get_text():
                self._tell(_CHANGED)

    def _read(self):
        self._raw = self._config.custom_dictionary
        evaluation = evaluate_dictionary(self._raw)
        self._pairs = [(e.preferred, e.heard_as) for e in evaluation.entries]
        self._rejected = evaluation.rejected
        self._review.set_title(f"Unusable entries: {self._rejected}")
        self._review.set_revealed(bool(self._rejected))
        for row in self._rows:
            self._saved.remove(row)
        self._rows.clear()
        for pair in self._pairs:
            row = self._term_row(pair)
            self._saved.add(row)
            self._rows.append(row)
            brand.pointer_cursors(row)
        self._saved.set_visible(bool(self._raw))
        self._refresh_controls()

    def _term_row(self, pair):
        spelling, alias = pair
        row = Adw.ActionRow(use_markup=False, use_underline=False, activatable=True)
        row.set_title(spelling)
        if alias:
            row.set_subtitle(f"Heard as: {alias}")
        row.connect("activated", lambda _row: self._edit(pair))
        for verb, icon, action in (
            ("Edit", "document-edit-symbolic", self._edit),
            ("Remove", "user-trash-symbolic", self._remove),
        ):
            button = Gtk.Button(
                icon_name=icon, tooltip_text=verb, valign=Gtk.Align.CENTER
            )
            button.add_css_class("flat")
            button.update_property(
                [Gtk.AccessibleProperty.LABEL], [f"{verb} {spelling}"]
            )
            button.connect("clicked", lambda _b, act=action: act(pair))
            row.add_suffix(button)
        return row

    def _refresh_controls(self):
        writable = self._config.is_writable("custom_dictionary")
        editable = writable and not self._rejected
        self._lock.set_revealed(not writable)
        self._review.set_sensitive(writable)
        self._clear.set_sensitive(writable)
        self._form.set_sensitive(editable)
        for row in self._rows:
            row.set_sensitive(editable)
        full = len(self._pairs) >= MAX_ENTRIES and self._editing is None
        self._save.set_sensitive(bool(self._spelling.get_text().strip()) and not full)
        if full:
            self._tell(f"All {MAX_ENTRIES} entries are in use.")

    def _tell(self, message: str, *, announce: bool = False):
        self._message.set_text(message)
        self._message.set_visible(bool(message))
        if announce:
            self.announce(message, Gtk.AccessibleAnnouncementPriority.MEDIUM)

    def _draft_changed(self, _field):
        self._tell("")
        self._refresh_controls()

    def _edit(self, pair):
        self._editing = pair
        self._spelling.set_title("Preferred spelling")
        self._spelling.set_text(pair[0])
        self._alias.set_text(pair[1])
        self._save.set_label("Save")
        self._cancel.set_visible(True)
        self._refresh_controls()
        self._spelling.grab_focus()

    def _reset_form(self):
        self._editing = None
        self._spelling.set_title("New term")
        self._spelling.set_text("")
        self._alias.set_text("")
        self._save.set_label("Add")
        self._cancel.set_visible(False)
        self._tell("")
        self._refresh_controls()
        self._spelling.grab_focus()

    def _write(self, pairs, *, expected) -> bool:
        if self._window is None or not self._config.is_writable("custom_dictionary"):
            return False
        if self._config.custom_dictionary != expected:
            self._tell(_CHANGED, announce=True)
            return False
        try:
            entries = validate_dictionary(pairs)
        except ValueError as error:
            # The domain reports the rule without quoting the private field.
            self._tell(str(error), announce=True)
            return False
        normalized = [(e.preferred, e.heard_as) for e in entries]
        self._config.custom_dictionary = normalized
        if self._config.custom_dictionary != normalized:
            self._tell("Couldn't save the dictionary. Try again.", announce=True)
            return False
        return True

    def _submit(self, _widget):
        if self._rejected:
            return
        pair = (self._spelling.get_text(), self._alias.get_text())
        pairs = self._pairs.copy()
        if self._editing is None:
            pairs.append(pair)
            message = "Term added"
        elif self._editing in pairs:
            pairs[pairs.index(self._editing)] = pair
            message = "Term saved"
        else:
            self._tell(
                "This entry changed. Cancel to review the saved terms.", announce=True
            )
            return
        if self._write(pairs, expected=self._raw):
            self._reset_form()
            self.announce(message, Gtk.AccessibleAnnouncementPriority.MEDIUM)

    def _remove(self, pair):
        if self._rejected or pair not in self._pairs:
            return
        pairs = self._pairs.copy()
        index = pairs.index(pair)
        pairs.pop(index)
        if not self._write(pairs, expected=self._raw):
            return
        if self._editing == pair:
            self._reset_form()
        if self._undo is not None:
            self._undo.dismiss()
        toast = Adw.Toast(title="Term removed", button_label="Undo", use_markup=False)

        def undo(_toast):
            if not self._rejected:
                restored = self._pairs.copy()
                restored.insert(index, pair)
                self._write(restored, expected=self._raw)

        toast.connect("button-clicked", undo)
        toast.connect("dismissed", self._forget_undo)
        self._undo = toast
        self._window.add_toast(toast)
        if Adw.get_minor_version() < 6:
            self.announce(toast.get_title(), Gtk.AccessibleAnnouncementPriority.MEDIUM)

    def _forget_undo(self, toast):
        if toast is self._undo:
            self._undo = None

    def _confirm_clear(self, _button):
        self._confirm(
            "Clear the dictionary?",
            "Remove all saved entries from this device?",
            "Clear",
            [],
        )

    def _confirm_repair(self, _banner):
        self._confirm(
            "Remove unusable entries?",
            f"Remove {self._rejected} unusable entries and keep {len(self._pairs)} valid entries.",
            "Remove",
            self._pairs,
        )

    def _confirm(self, title, body, verb, pairs):
        expected = self._raw

        def confirmed():
            if self._write(pairs, expected=expected):
                self._reset_form()

        brand.confirm(self._window, title, body, verb, confirmed, use_markup=False)
