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
    preferred_terms,
    prepare_term_list,
    validate_dictionary,
)

_PRIVATE_HINTS = Gtk.InputHints.PRIVATE | Gtk.InputHints.NO_SPELLCHECK
_CHANGED = "Dictionary changed. Review your edit."
_LOCKED = "Your settings administrator has locked this dictionary."


def _hint_estimate(terms: tuple[str, ...]) -> tuple[float, set[str]]:
    """Estimate which whole terms fit in 48 tokens at four UTF-8 bytes per token."""
    budget = 192
    used = 0
    skipped = set()
    for term in terms:
        size = len(term.encode("utf-8")) + (2 if used else 1)
        if used + size <= budget:
            used += size
        else:
            skipped.add(term)
    return used / budget, skipped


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
        self._row_actions: dict[tuple[str, str], dict[str, Gtk.Widget]] = {}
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
            title="Add term",
            description="Add names and words Quoth often misses. A short list helps "
            "it focus on the spellings you need. Terms stay on this device.",
        )
        page.add(self._form)
        self._list_button = Gtk.Button(label="Add a list…")
        self._list_button.add_css_class("flat")
        self._list_button.connect("clicked", lambda _b: self._show_list(True))
        self._form.set_header_suffix(self._list_button)
        self._spelling = _field("New term")
        self._alias = _field("Heard as (optional)")
        for field in (self._spelling, self._alias):
            self._form.add(field)
            field.connect("changed", self._draft_changed)
            field.connect("entry-activated", self._submit)

        self._message = Gtk.Label(
            visible=False, wrap=True, xalign=0, use_markup=False, margin_top=8
        )
        self._message.add_css_class("caption")
        self._form.add(self._message)
        self._save = Gtk.Button(label="Add")
        self._save.add_css_class("suggested-action")
        self._save.connect("clicked", self._submit)
        self._cancel = Gtk.Button(label="Cancel", visible=False)
        self._cancel.connect("clicked", lambda _button: self._reset_form())
        form_actions = brand.action_row([self._cancel, self._save])
        form_actions.set_margin_end(0)
        self._form.add(form_actions)

        self._list_group = self._build_list()
        page.add(self._list_group)

        self._space = Adw.PreferencesGroup(visible=False)
        page.add(self._space)
        self._meter = Gtk.ProgressBar(show_text=True)
        self._meter.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Estimated hint space"]
        )
        self._space.add(self._meter)

        self._saved = Adw.PreferencesGroup(title="Saved terms")
        page.add(self._saved)
        self._clear = Gtk.Button(label="Clear all")
        self._clear.add_css_class("flat")
        self._clear.add_css_class("dim-label")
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
        self.connect("map", brand.pointer_cursors)

    def _build_list(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title="Add a list",
            description="Paste one spelling per line.",
            visible=False,
        )
        self._list = Gtk.TextView(
            accepts_tab=False,
            input_hints=_PRIVATE_HINTS,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            top_margin=8,
            bottom_margin=8,
            left_margin=12,
            right_margin=12,
        )
        self._list.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Spellings, one per line"]
        )
        scroll = Gtk.ScrolledWindow(
            child=self._list, min_content_height=120, overflow=Gtk.Overflow.HIDDEN
        )
        scroll.add_css_class("card")
        scroll.add_css_class("quoth-text-card")
        group.add(scroll)
        self._preview = Gtk.Label(
            xalign=0, wrap=True, use_markup=False, visible=False, margin_top=8
        )
        self._preview.add_css_class("caption")
        self._preview.add_css_class("dim-label")
        group.add(self._preview)
        self._list.get_buffer().connect("changed", lambda _buf: self._preview_list())
        self._add_terms = Gtk.Button(
            label="Add terms", tooltip_text="Add terms (Ctrl+Enter)"
        )
        self._add_terms.add_css_class("suggested-action")
        self._add_terms.connect("clicked", lambda _button: self._submit_list())
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda _b: self._show_list(False, clear=True))
        list_actions = brand.action_row([cancel, self._add_terms])
        list_actions.set_margin_end(0)
        group.add(list_actions)
        return group

    def _show_list(self, visible: bool, *, clear: bool = False):
        self._list_group.set_visible(visible)
        self._form.set_visible(not visible)
        self._tell("")
        if visible:
            self._preview_list()
            self._list.grab_focus()
        else:
            if clear:
                self._list.get_buffer().set_text("")
            self._spelling.grab_focus_without_selecting()

    def _preview_list(self):
        buf = self._list.get_buffer()
        text = buf.get_text(*buf.get_bounds(), False)
        if not text.strip():
            self._preview.set_text("")
            self._preview.set_visible(False)
            self._preview.remove_css_class("error")
            self._preview.add_css_class("dim-label")
            self._add_terms.set_sensitive(False)
            return ()
        try:
            added, repeated = prepare_term_list(self._entries, text)
        except ValueError as error:
            self._preview.remove_css_class("dim-label")
            self._preview.add_css_class("error")
            self._preview.set_text(str(error))
            self._preview.set_visible(True)
            added = ()
        else:
            self._preview.remove_css_class("error")
            self._preview.add_css_class("dim-label")
            count = len(added)
            if count and repeated:
                head = "1 new term" if count == 1 else f"{count} new terms"
                label = f"{head}, {repeated} already saved or repeated"
            elif count:
                label = "1 new term" if count == 1 else f"{count} new terms"
            else:
                label = (
                    "Already saved or repeated"
                    if repeated == 1
                    else f"All {repeated} already saved or repeated"
                )
            self._preview.set_text(label)
            self._preview.set_visible(True)
        self._add_terms.set_sensitive(bool(added))
        return added

    def _submit_list(self):
        if self._rejected or not (added := self._preview_list()):
            return
        pairs = self._pairs + [(e.preferred, e.heard_as) for e in added]
        if self._write(pairs, expected=self._raw):
            count = len(added)
            title = "1 term added" if count == 1 else f"{count} terms added"
            self._show_list(False, clear=True)
            if self._window is not None:
                self._window.add_toast(Adw.Toast(title=title, use_markup=False))
            self.announce(title, Gtk.AccessibleAnnouncementPriority.MEDIUM)

    def close(self):
        if self._undo is not None:
            self._undo.dismiss()
        self._config.settings.disconnect(self._changed)
        self._config.settings.disconnect(self._writable)
        self._window.set_search_enabled(self._restore_search)
        self._window = None

    def _on_key(self, _keys, keyval, _code, state) -> bool:
        if self._list_group.get_visible():
            if keyval == Gdk.KEY_Escape:
                self._show_list(False, clear=True)
                return True
            if (
                keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter)
                and state & Gdk.ModifierType.CONTROL_MASK
            ):
                self._submit_list()
                return True
        if keyval == Gdk.KEY_Escape and self._editing is not None:
            self._reset_form()
            return True
        return False

    def _on_setting(self, name: str):
        if name == "translate":
            self._translation.set_revealed(self._config.translate)
        elif name == "custom_dictionary":
            self._tell("")
            self._read()
            if (
                self._editing
                or self._spelling.get_text()
                or self._alias.get_text()
                or self._list_group.get_visible()
            ):
                self._tell(_CHANGED)

    def _read(self):
        self._raw = self._config.custom_dictionary
        evaluation = evaluate_dictionary(self._raw)
        self._entries = evaluation.entries
        self._pairs = [(e.preferred, e.heard_as) for e in self._entries]
        fraction, skipped = _hint_estimate(preferred_terms(self._entries))
        self._meter.set_fraction(fraction)
        self._meter.set_text(f"Estimated hint space: {fraction:.0%} used")
        self._space.set_description(
            "Almost full. Earlier terms take priority as recognition hints."
            if fraction >= 0.8
            else ""
        )
        self._space.set_visible(
            bool(self._pairs) and (fraction >= 0.6 or bool(skipped))
        )
        if self._list_group.get_visible():
            self._preview_list()
        self._rejected = evaluation.rejected
        self._review.set_title(f"Unusable entries: {self._rejected}")
        self._review.set_revealed(bool(self._rejected))
        focus_key = self._focused_row_action()
        for row in self._rows:
            self._saved.remove(row)
        self._rows.clear()
        self._row_actions.clear()
        for pair in self._pairs:
            row, actions = self._term_row(pair, beyond=pair[0] in skipped)
            self._saved.add(row)
            self._rows.append(row)
            self._row_actions[pair] = actions
            brand.pointer_cursors(row)
        self._saved.set_visible(bool(self._raw))
        self._refresh_controls()
        if focus_key is not None:
            pair, index, role = focus_key
            target = self._row_actions.get(pair, {}).get(role)
            if target is None and self._pairs:
                fallback = self._pairs[min(index, len(self._pairs) - 1)]
                target = self._row_actions.get(fallback, {}).get(role)
            if target is not None and target.is_sensitive():
                target.grab_focus()
            elif not self._pairs and self._form.is_sensitive():
                self._spelling.grab_focus_without_selecting()

    def _focused_row_action(self) -> tuple[tuple[str, str], int, str] | None:
        focused = self._window.get_focus() if self._window is not None else None
        if focused is None:
            return None
        for index, (pair, actions) in enumerate(self._row_actions.items()):
            for role, widget in actions.items():
                if focused is widget or focused.is_ancestor(widget):
                    return pair, index, role
        return None

    def _term_row(self, pair, *, beyond: bool):
        spelling, alias = pair
        row = Adw.ActionRow(use_markup=False, use_underline=False, activatable=True)
        row.set_title(spelling)
        detail = [f"Heard as: {alias}"] if alias else []
        if beyond:
            detail.append(
                "Alias only (estimated)" if alias else "Beyond hint limit (estimated)"
            )
        row.set_subtitle("\n".join(detail))
        row.connect("activated", lambda _row: self._edit(pair))
        actions: dict[str, Gtk.Widget] = {}
        target_name = f"{spelling} (heard as {alias})" if alias else spelling
        for verb, icon, action in (
            ("Edit", "document-edit-symbolic", self._edit),
            ("Remove", "user-trash-symbolic", self._remove),
        ):
            button = Gtk.Button(
                icon_name=icon, tooltip_text=verb, valign=Gtk.Align.CENTER
            )
            button.add_css_class("flat")
            if verb == "Remove":
                button.add_css_class("dim-label")
            button.update_property(
                [Gtk.AccessibleProperty.LABEL], [f"{verb} {target_name}"]
            )
            button.connect("clicked", lambda _b, act=action: act(pair))
            row.add_suffix(button)
            actions[verb] = button
        actions["row"] = row
        return row, actions

    def _refresh_controls(self):
        writable = self._config.is_writable("custom_dictionary")
        if (not writable or self._rejected) and self._undo is not None:
            self._undo.dismiss()
        editable = writable and not self._rejected
        self._lock.set_revealed(not writable)
        self._review.set_sensitive(writable)
        self._clear.set_sensitive(writable)
        self._form.set_sensitive(editable)
        self._list_group.set_sensitive(editable)
        for row in self._rows:
            row.set_sensitive(editable)
        self._refresh_save()

    def _refresh_save(self):
        full = len(self._pairs) >= MAX_ENTRIES and self._editing is None
        self._save.set_sensitive(bool(self._spelling.get_text().strip()) and not full)
        self._list_button.set_visible(self._editing is None)
        self._list_button.set_sensitive(not full)
        if full:
            self._tell(f"All {MAX_ENTRIES} entries are in use.", error=False)

    def _tell(self, message: str, *, announce: bool = False, error: bool = True):
        self._message.set_text(message)
        self._message.set_visible(bool(message))
        if error:
            self._message.remove_css_class("dim-label")
            self._message.add_css_class("error")
        else:
            self._message.remove_css_class("error")
            self._message.add_css_class("dim-label")
        if announce:
            self.announce(message, Gtk.AccessibleAnnouncementPriority.MEDIUM)

    def _draft_changed(self, _field):
        self._tell("")
        self._refresh_save()

    def _edit(self, pair):
        if self._list_group.get_visible():
            self._show_list(False)
        self._editing = pair
        self._form.set_title("Edit term")
        self._spelling.set_title("Preferred spelling")
        self._spelling.set_text(pair[0])
        self._alias.set_text(pair[1])
        self._tell("")
        self._save.set_label("Save")
        self._cancel.set_visible(True)
        self._refresh_controls()
        self._spelling.grab_focus_without_selecting()

    def _reset_form(self):
        self._editing = None
        self._form.set_title("Add term")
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
            exit_edit=True,
        )

    def _confirm_repair(self, _banner):
        self._confirm(
            "Remove unusable entries?",
            f"Remove {self._rejected} unusable entries and keep {len(self._pairs)} valid entries.",
            "Remove",
            self._pairs,
        )

    def _confirm(self, title, body, verb, pairs, *, exit_edit: bool = False):
        expected = self._raw

        def confirmed():
            if self._write(pairs, expected=expected):
                if self._undo is not None:
                    self._undo.dismiss()
                if exit_edit and self._editing is not None:
                    self._editing = None
                    self._form.set_title("Add term")
                    self._spelling.set_title("New term")
                    self._save.set_label("Add")
                    self._cancel.set_visible(False)
                    self._tell("")
                    self._refresh_controls()

        brand.confirm(self._window, title, body, verb, confirmed, use_markup=False)
