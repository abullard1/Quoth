# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Settings > Dictation > Custom dictionary: local vocabulary editor."""

import re
from collections.abc import Callable
from dataclasses import dataclass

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
    MAX_LIST_LENGTH,
    DictionaryEntry,
    caseless_key,
    entries_to_pairs,
    evaluate_dictionary,
    preferred_terms,
    prepare_term_list,
    validate_dictionary,
)

_PRIVATE_HINTS = Gtk.InputHints.PRIVATE | Gtk.InputHints.NO_SPELLCHECK
_HINT_TOKEN_BUDGET = 48
_TOKEN_RUN = re.compile(r"[^\W\d_]+|\d+|[^\w\s]")
_CHANGED_NOTICE = "Dictionary changed. Review your edit."
_LOCKED_NOTICE = "Your settings administrator has locked this dictionary."
_FULL_NOTICE = f"All {MAX_ENTRIES} entries are in use."


def _estimate_hint_budget(terms: tuple[str, ...]) -> tuple[float, set[str]]:
    """Estimate prompt-budget use against Whisper's 48-token cap.

    Combines UTF-8 byte length with word/digit runs so short identifiers like
    `A1` are not underestimated without mirroring the native BPE tokenizer.
    """
    used = 0
    skipped: set[str] = set()
    for term in terms:
        sep_bytes = 2 if used else 1
        byte_tokens = (len(term.encode("utf-8")) + sep_bytes + 3) // 4
        run_tokens = len(_TOKEN_RUN.findall(term)) + (1 if used else 0)
        cost = max(byte_tokens, run_tokens, 1)
        if used + cost <= _HINT_TOKEN_BUDGET:
            used += cost
        else:
            skipped.add(caseless_key(term))
    return used / _HINT_TOKEN_BUDGET, skipped


def _set_caption(label: Gtk.Label, text: str, *, error: bool) -> None:
    """Update a plain-text caption label's copy, visibility and tone."""
    label.set_text(text)
    label.set_visible(bool(text))
    if error:
        label.remove_css_class("dim-label")
        label.add_css_class("error")
    else:
        label.remove_css_class("error")
        label.add_css_class("dim-label")


class _PrivateEntryRow(Adw.EntryRow):
    """Entry row that keeps private text off the desktop PRIMARY selection on focus.

    GTK selects an entry's contents on keyboard focus by default, which offers the
    text to PRIMARY. Entering without selecting keeps Tab and Shift+Tab safe.
    """

    def __init__(self, title: str) -> None:
        super().__init__(title=title, input_hints=_PRIVATE_HINTS)
        self.get_delegate().set_max_length(MAX_FIELD_LENGTH)

    def do_focus(self, direction: Gtk.DirectionType) -> bool:
        if not self.is_sensitive() or not self.get_mapped():
            return False
        root = self.get_root()
        focus = root.get_focus() if root is not None else None
        if focus is not None and focus.is_ancestor(self):
            return Adw.EntryRow.do_focus(self, direction)
        return self.grab_focus_without_selecting()


@dataclass(frozen=True)
class _RowControls:
    row: Adw.ActionRow
    edit: Gtk.Button
    remove: Gtk.Button


class DictionaryPage(Adw.NavigationPage):
    """Subpage for viewing, adding, editing and bulk-importing dictionary entries."""

    def __init__(
        self,
        config: Config,
        window: Adw.PreferencesWindow,
        *,
        toast: Callable[[str], None],
    ) -> None:
        toolbar = Adw.ToolbarView()
        super().__init__(title="Custom dictionary", child=toolbar)
        toolbar.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage()
        toolbar.set_content(page)

        self._config = config
        self._window: Adw.PreferencesWindow | None = window
        self._toast = toast
        self._restore_search = window.get_search_enabled()
        self._raw_pairs: list[tuple[str, str]] = []
        self._entries: tuple[DictionaryEntry, ...] = ()
        self._rejected = 0
        self._editing: tuple[str, str] | None = None
        self._pending_add: tuple[str, str] | None = None
        self._rows: dict[tuple[str, str], _RowControls] = {}
        self._undo_toast: Adw.Toast | None = None
        self._writing = False

        self._translate_banner = Adw.Banner(
            title="Dictionary hints and replacements pause while Translate to English is on."
        )
        self._lock_banner = Adw.Banner(title=_LOCKED_NOTICE)
        self._repair_banner = Adw.Banner(button_label="Review list…")
        self._repair_banner.connect("button-clicked", self._confirm_repair)
        for banner in (self._translate_banner, self._lock_banner, self._repair_banner):
            toolbar.add_top_bar(banner)

        self._form_group = self._build_single_editor()
        self._list_group = self._build_list_editor()
        # Shared below both editors so save errors stay visible in list mode too.
        self._status_group = Adw.PreferencesGroup(visible=False)
        self._status_label = Gtk.Label(
            visible=False, wrap=True, xalign=0, use_markup=False
        )
        self._status_label.add_css_class("caption")
        self._status_group.add(self._status_label)

        self._hint_group = Adw.PreferencesGroup(visible=False)
        self._hint_meter = Gtk.ProgressBar(show_text=True)
        self._hint_meter.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Estimated hint space"]
        )
        self._hint_group.add(self._hint_meter)

        self._saved_group = Adw.PreferencesGroup(title="Saved terms")
        self._clear_button = Gtk.Button(label="Clear all")
        self._clear_button.add_css_class("flat")
        self._clear_button.add_css_class("dim-label")
        self._clear_button.connect("clicked", self._confirm_clear)
        self._saved_group.set_header_suffix(self._clear_button)

        for group in (
            self._form_group,
            self._list_group,
            self._status_group,
            self._hint_group,
            self._saved_group,
        ):
            page.add(group)

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key_pressed)
        self.add_controller(keys)
        self.connect(
            "shown", lambda _page: self._spelling_row.grab_focus_without_selecting()
        )

        self._changed_id = config.connect_changed(self._on_setting_changed)
        self._writable_id = config.settings.connect(
            "writable-changed::custom-dictionary", lambda *_: self._refresh_controls()
        )
        self._sync_from_config()
        self._translate_banner.set_revealed(config.translate)
        window.set_search_enabled(False)
        self.connect("map", brand.pointer_cursors)

    def _build_single_editor(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title="Add term",
            description=(
                "Add names and words Quoth often misses. A short list helps it focus "
                "on the spellings you need. Terms stay on this device."
            ),
        )
        self._list_button = Gtk.Button(label="Add a list…")
        self._list_button.add_css_class("flat")
        self._list_button.connect("clicked", lambda _b: self._show_list(True))
        group.set_header_suffix(self._list_button)

        self._spelling_row = _PrivateEntryRow("New term")
        self._alias_row = _PrivateEntryRow("Heard as (optional)")
        for field in (self._spelling_row, self._alias_row):
            group.add(field)
            field.connect("changed", self._on_draft_changed)
            field.connect("entry-activated", self._submit_form)

        self._save_button = Gtk.Button(label="Add")
        self._save_button.add_css_class("suggested-action")
        self._save_button.connect("clicked", self._submit_form)
        self._cancel_button = Gtk.Button(label="Cancel", visible=False)
        self._cancel_button.connect("clicked", lambda _b: self._exit_edit())
        actions = brand.action_row([self._cancel_button, self._save_button])
        actions.set_margin_end(0)
        group.add(actions)
        return group

    def _build_list_editor(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title="Add a list",
            description="Paste one spelling per line.",
            visible=False,
        )
        self._list_view = Gtk.TextView(
            accepts_tab=False,
            input_hints=_PRIVATE_HINTS,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            top_margin=8,
            bottom_margin=8,
            left_margin=12,
            right_margin=12,
        )
        self._list_view.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Spellings, one per line"]
        )
        scroll = Gtk.ScrolledWindow(
            child=self._list_view, min_content_height=120, overflow=Gtk.Overflow.HIDDEN
        )
        scroll.add_css_class("card")
        scroll.add_css_class("quoth-text-card")
        group.add(scroll)

        self._preview_label = Gtk.Label(
            xalign=0, wrap=True, use_markup=False, visible=False, margin_top=8
        )
        self._preview_label.add_css_class("caption")
        self._preview_label.add_css_class("dim-label")
        group.add(self._preview_label)
        self._list_view.get_buffer().connect("changed", lambda _b: self._refresh_list())

        self._add_terms_button = Gtk.Button(
            label="Add terms", tooltip_text="Add terms (Ctrl+Enter)"
        )
        self._add_terms_button.add_css_class("suggested-action")
        self._add_terms_button.connect("clicked", lambda _b: self._submit_list())
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda _b: self._show_list(False, clear=True))
        actions = brand.action_row([cancel, self._add_terms_button])
        actions.set_margin_end(0)
        group.add(actions)
        return group

    def close(self) -> None:
        """Release signals, dismiss any Undo toast and restore Settings search."""
        if self._undo_toast is not None:
            self._undo_toast.dismiss()
        self._config.settings.disconnect(self._changed_id)
        self._config.settings.disconnect(self._writable_id)
        if self._window is not None:
            self._window.set_search_enabled(self._restore_search)
            self._window = None

    def _on_key_pressed(self, _keys, keyval: int, _code: int, state) -> bool:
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
            self._exit_edit()
            return True
        return False

    def _on_setting_changed(self, name: str) -> None:
        if name == "translate":
            self._translate_banner.set_revealed(self._config.translate)
            return
        if name != "custom_dictionary":
            return
        self._set_status("")
        self._sync_from_config()
        if not self._writing and self._has_unsaved_draft():
            self._set_status(_CHANGED_NOTICE)

    def _has_unsaved_draft(self) -> bool:
        return (
            self._editing is not None
            or any(self._draft())
            or (
                self._list_group.get_visible()
                and self._list_view.get_buffer().get_char_count() > 0
            )
        )

    def _sync_from_config(self) -> None:
        """Read settings once, evaluate rows and repaint every derived widget."""
        focus_key = self._capture_row_focus()
        self._raw_pairs = self._config.custom_dictionary
        evaluation = evaluate_dictionary(self._raw_pairs)
        self._entries = evaluation.entries
        self._rejected = evaluation.rejected

        fraction, skipped = _estimate_hint_budget(preferred_terms(self._entries))
        self._hint_meter.set_fraction(fraction)
        self._hint_meter.set_text(f"Estimated hint space: {fraction:.0%} used")
        self._hint_group.set_description(
            "Almost full. Earlier terms take priority as recognition hints."
            if fraction >= 0.8
            else "Estimated from Whisper's prompt limit. Earlier terms take priority "
            "as recognition hints."
        )
        self._hint_group.set_visible(
            bool(self._entries) and (fraction >= 0.6 or bool(skipped))
        )

        if self._list_group.get_visible():
            self._refresh_list()
        self._repair_banner.set_title(f"Unusable entries: {self._rejected}")
        self._repair_banner.set_revealed(bool(self._rejected))
        self._render_rows(skipped)
        self._refresh_controls()
        self._restore_row_focus(focus_key)

    def _render_rows(self, skipped: set[str]) -> None:
        for controls in self._rows.values():
            self._saved_group.remove(controls.row)
        self._rows.clear()
        for pair in entries_to_pairs(self._entries):
            controls = self._build_term_row(
                pair, beyond=caseless_key(pair[0]) in skipped
            )
            self._saved_group.add(controls.row)
            self._rows[pair] = controls
            brand.pointer_cursors(controls.row)
        self._saved_group.set_visible(bool(self._raw_pairs))

    def _build_term_row(self, pair: tuple[str, str], *, beyond: bool) -> _RowControls:
        spelling, alias = pair
        row = Adw.ActionRow(use_markup=False, use_underline=False, activatable=True)
        row.set_title(spelling)
        detail = [f"Heard as: {alias}"] if alias else []
        if beyond:
            detail.append(
                "Alias only (estimated)" if alias else "Beyond hint limit (estimated)"
            )
        row.set_subtitle("\n".join(detail))
        row.connect("activated", lambda _row: self._request_edit(pair))

        target = f"{spelling} (heard as {alias})" if alias else spelling
        buttons: list[Gtk.Button] = []
        for verb, icon, handler in (
            ("Edit", "document-edit-symbolic", self._request_edit),
            ("Remove", "user-trash-symbolic", self._remove_entry),
        ):
            btn = Gtk.Button(icon_name=icon, tooltip_text=verb, valign=Gtk.Align.CENTER)
            btn.add_css_class("flat")
            if verb == "Remove":
                btn.add_css_class("dim-label")
            btn.update_property([Gtk.AccessibleProperty.LABEL], [f"{verb} {target}"])
            btn.connect("clicked", lambda _b, fn=handler: fn(pair))
            row.add_suffix(btn)
            buttons.append(btn)
        return _RowControls(row=row, edit=buttons[0], remove=buttons[1])

    def _capture_row_focus(self) -> tuple[tuple[str, str], int, str] | None:
        focused = self._window.get_focus() if self._window is not None else None
        if focused is None:
            return None
        for index, (pair, controls) in enumerate(self._rows.items()):
            for role in ("edit", "remove", "row"):
                widget = getattr(controls, role)
                if focused is widget or focused.is_ancestor(widget):
                    return pair, index, role
        return None

    def _restore_row_focus(
        self, focus_key: tuple[tuple[str, str], int, str] | None
    ) -> None:
        if focus_key is None:
            return
        pair, index, role = focus_key
        controls = self._rows.get(pair)
        if controls is None and self._rows:
            pairs = list(self._rows)
            controls = self._rows[pairs[min(index, len(pairs) - 1)]]
        if controls is not None:
            target = getattr(controls, role)
            if target.is_sensitive():
                target.grab_focus()
            return
        if self._list_group.get_visible() and self._list_group.is_sensitive():
            self._list_view.grab_focus()
        elif self._form_group.get_visible() and self._form_group.is_sensitive():
            self._spelling_row.grab_focus_without_selecting()

    def _refresh_controls(self) -> None:
        writable = self._config.is_writable("custom_dictionary")
        if (not writable or self._rejected) and self._undo_toast is not None:
            self._undo_toast.dismiss()
        editable = writable and not self._rejected
        self._lock_banner.set_revealed(not writable)
        self._repair_banner.set_sensitive(writable)
        self._clear_button.set_sensitive(writable)
        self._form_group.set_sensitive(editable)
        self._list_group.set_sensitive(editable)
        for controls in self._rows.values():
            controls.row.set_sensitive(editable)
        self._refresh_save_state()

    def _refresh_save_state(self) -> None:
        full = len(self._entries) >= MAX_ENTRIES and self._editing is None
        has_spelling = bool(self._spelling_row.get_text().strip())
        self._save_button.set_sensitive(has_spelling and not full)
        self._list_button.set_visible(self._editing is None)
        self._list_button.set_sensitive(not full)
        if full:
            if not self._status_label.get_visible():
                self._set_status(_FULL_NOTICE, error=False)
        elif self._status_label.get_text() == _FULL_NOTICE:
            self._set_status("")

    def _set_status(
        self, message: str, *, announce: bool = False, error: bool = True
    ) -> None:
        _set_caption(self._status_label, message, error=error)
        self._status_group.set_visible(bool(message))
        if announce and message:
            brand.announce(self, message)

    def _set_edit_target(
        self,
        target: tuple[str, str] | None,
        draft: tuple[str, str],
        *,
        focus: bool = True,
    ) -> None:
        """Switch the single-term form between Add and Edit with one consistent tail."""
        self._editing = target
        editing = target is not None
        self._form_group.set_title("Edit term" if editing else "Add term")
        self._spelling_row.set_title("Preferred spelling" if editing else "New term")
        self._save_button.set_label("Save" if editing else "Add")
        self._cancel_button.set_visible(editing)
        self._spelling_row.set_text(draft[0])
        self._alias_row.set_text(draft[1])
        self._set_status("")
        self._refresh_controls()
        if focus:
            self._spelling_row.grab_focus_without_selecting()

    def _draft(self) -> tuple[str, str]:
        return (self._spelling_row.get_text(), self._alias_row.get_text())

    def _on_draft_changed(self, _field) -> None:
        self._set_status("")
        self._refresh_save_state()

    def _show_list(self, visible: bool, *, clear: bool = False) -> None:
        self._list_group.set_visible(visible)
        self._form_group.set_visible(not visible)
        self._set_status("")
        if visible:
            self._refresh_list()
            self._list_view.grab_focus()
        else:
            if clear:
                self._list_view.get_buffer().set_text("")
            self._spelling_row.grab_focus_without_selecting()

    def _prepare_list_draft(
        self,
    ) -> tuple[tuple[DictionaryEntry, ...], int, str | None]:
        """Parse the bulk editor's current text without mutating any widget."""
        buf = self._list_view.get_buffer()
        if buf.get_char_count() > MAX_LIST_LENGTH:
            return (), 0, "List is too long"
        text = buf.get_text(*buf.get_bounds(), False)
        if not text.strip():
            return (), 0, None
        try:
            added, repeated = prepare_term_list(self._entries, text)
        except ValueError as error:
            return (), 0, str(error)
        return added, repeated, None

    def _refresh_list(self) -> None:
        added, repeated, error = self._prepare_list_draft()
        if error is not None:
            _set_caption(self._preview_label, error, error=True)
        elif not added and not repeated:
            _set_caption(self._preview_label, "", error=False)
        else:
            count = len(added)
            head = "1 new term" if count == 1 else f"{count} new terms"
            if count and repeated:
                label = f"{head}, {repeated} already saved or repeated"
            elif count:
                label = head
            elif repeated == 1:
                label = "Already saved or repeated"
            else:
                label = f"All {repeated} already saved or repeated"
            _set_caption(self._preview_label, label, error=False)
        self._add_terms_button.set_sensitive(bool(added))

    def _submit_list(self) -> None:
        if self._rejected:
            return
        added, _repeated, error = self._prepare_list_draft()
        if error is not None or not added:
            return
        pairs = entries_to_pairs(self._entries) + entries_to_pairs(added)
        if self._write_pairs(pairs, expected=self._raw_pairs):
            count = len(added)
            title = "1 term added" if count == 1 else f"{count} terms added"
            self._show_list(False, clear=True)
            self._toast(title)

    def _request_edit(self, pair: tuple[str, str]) -> None:
        if self._window is None:
            return
        if self._editing == pair:
            self._spelling_row.grab_focus_without_selecting()
            return
        if self._editing is not None and self._draft() != self._editing:
            brand.confirm(
                self._window,
                "Discard changes?",
                "Switching to another term discards your unsaved edit.",
                "Discard",
                lambda: self._open_edit(pair),
            )
            return
        self._open_edit(pair)

    def _open_edit(self, pair: tuple[str, str]) -> None:
        if (
            self._window is None
            or self._rejected
            or not self._config.is_writable("custom_dictionary")
        ):
            return
        if pair not in self._rows:
            self._set_status(_CHANGED_NOTICE, announce=True)
            return
        if self._list_group.get_visible():
            self._show_list(False)
        if self._editing is None:
            self._pending_add = self._draft()
        self._set_edit_target(pair, pair)

    def _exit_edit(self, *, focus: bool = True) -> None:
        draft = self._pending_add or ("", "")
        self._pending_add = None
        self._set_edit_target(None, draft, focus=focus)

    def _write_pairs(
        self, pairs: list[tuple[str, str]], *, expected: list[tuple[str, str]]
    ) -> bool:
        if self._window is None or not self._config.is_writable("custom_dictionary"):
            return False
        # Re-check immediately before setting: GSettings has no cross-process
        # compare-and-swap, so this narrows the window without claiming atomicity.
        if self._config.custom_dictionary != expected:
            self._set_status(_CHANGED_NOTICE, announce=True)
            return False
        try:
            entries = validate_dictionary(pairs)
        except ValueError as error:
            # Domain errors name the rule without quoting the private field.
            self._set_status(str(error), announce=True)
            return False
        normalized = entries_to_pairs(entries)
        self._writing = True
        try:
            self._config.custom_dictionary = normalized
        finally:
            self._writing = False
        if self._config.custom_dictionary != normalized:
            self._set_status("Couldn't save the dictionary. Try again.", announce=True)
            return False
        return True

    def _submit_form(self, _widget) -> None:
        if self._rejected:
            return
        pair = self._draft()
        pairs = entries_to_pairs(self._entries)
        if self._editing is None:
            pairs.append(pair)
            message = "Term added"
        elif self._editing in pairs:
            pairs[pairs.index(self._editing)] = pair
            message = "Term saved"
        else:
            self._set_status(
                "This entry changed. Cancel to review the saved terms.", announce=True
            )
            return
        if self._write_pairs(pairs, expected=self._raw_pairs):
            self._exit_edit()
            brand.announce(self, message)

    def _remove_entry(self, pair: tuple[str, str]) -> None:
        if self._window is None or self._rejected:
            return
        if self._editing == pair and self._draft() != pair:
            brand.confirm(
                self._window,
                "Discard changes?",
                "Removing this term discards your unsaved edit.",
                "Remove",
                lambda: self._perform_remove(pair),
            )
            return
        self._perform_remove(pair)

    def _perform_remove(self, pair: tuple[str, str]) -> None:
        pairs = entries_to_pairs(self._entries)
        if self._rejected or pair not in pairs:
            return
        index = pairs.index(pair)
        pairs.pop(index)
        if not self._write_pairs(pairs, expected=self._raw_pairs):
            return
        if self._editing == pair:
            self._exit_edit(focus=False)
        if self._undo_toast is not None:
            self._undo_toast.dismiss()

        toast = Adw.Toast(title="Term removed", button_label="Undo", use_markup=False)

        def undo(_toast) -> None:
            if not self._rejected:
                restored = entries_to_pairs(self._entries)
                restored.insert(index, pair)
                self._write_pairs(restored, expected=self._raw_pairs)

        def forget(dismissed: Adw.Toast) -> None:
            if dismissed is self._undo_toast:
                self._undo_toast = None

        toast.connect("button-clicked", undo)
        toast.connect("dismissed", forget)
        self._undo_toast = toast
        if self._window is not None:
            self._window.add_toast(toast)
        if (Adw.get_major_version(), Adw.get_minor_version()) < (1, 6):
            brand.announce(self, toast.get_title())

    def _confirm_clear(self, _button) -> None:
        self._confirm_write(
            "Clear the dictionary?",
            "Remove all saved entries from this device?",
            "Clear",
            [],
            exit_edit=True,
        )

    def _confirm_repair(self, _banner) -> None:
        self._confirm_write(
            "Remove unusable entries?",
            f"Unusable entries to remove: {self._rejected}. "
            f"Valid entries to keep: {len(self._entries)}.",
            "Remove",
            entries_to_pairs(self._entries),
        )

    def _confirm_write(
        self,
        title: str,
        body: str,
        verb: str,
        pairs: list[tuple[str, str]],
        *,
        exit_edit: bool = False,
    ) -> None:
        if self._window is None:
            return
        expected = self._raw_pairs

        def confirmed() -> None:
            if not self._write_pairs(pairs, expected=expected):
                return
            if self._undo_toast is not None:
                self._undo_toast.dismiss()
            if exit_edit and self._editing is not None:
                self._exit_edit(focus=False)

        brand.confirm(self._window, title, body, verb, confirmed)
