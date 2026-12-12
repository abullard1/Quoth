# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Tests for `shelf_picker`: the preset and shelf picker that themes and skins share.

The pure helpers run anywhere; `TestShelfPickerRuntime` builds real widgets and needs a
display.
"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quoth.atomic_write import diagnostic
from quoth.shelf_picker import ShelfPicker, id_label
from tests.support import accessible_mismatch, descendants, settle, wait_until


def _meta(name=None, author=None):
    return SimpleNamespace(name=name, author=author)


def test_a_filename_label_is_titled_printable_and_bounded():
    assert id_label("catppuccin-mocha", "Unnamed") == "Catppuccin Mocha"
    assert id_label("user:soft-blue", "Unnamed") == "Soft Blue"
    item_id = "user:shared\n‮" + "x" * 100

    label = id_label(item_id, "Unnamed")

    assert len(label) <= 60
    assert all(character.isprintable() for character in label)
    assert "‮" not in label
    assert "\n" not in diagnostic(item_id)
    assert len(diagnostic(item_id)) <= 63


@pytest.mark.usefixtures("display")
class TestShelfPickerRuntime:
    @pytest.fixture(autouse=True)
    def _close_built(self):
        self._built = []
        yield
        # Popped, since pytest keeps each test instance until exit, where finalising
        # a widget fails.
        while self._built:
            picker, window = self._built.pop()
            picker.close()
            window.destroy()

    def _build(self, *, presets=("default",), shelf=(), current="default", read=None):
        from gi.repository import Adw

        Adw.init()
        window = Adw.PreferencesWindow()
        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup()
        page.add(group)
        window.add(page)
        bridge = SimpleNamespace(
            shelf=lambda: list(shelf),
            current=lambda: current,
            apply=Mock(),
            import_file=Mock(),
        )
        toast = Mock()
        picker = ShelfPicker(
            "theme",
            bridge,
            replace=("Replace your theme?", "Applying {label} replaces the file."),
            presets=list(presets),
            read=read or (lambda _item_id: SimpleNamespace(meta=_meta())),
            label=lambda item_id: id_label(item_id, "Unnamed theme"),
            decorate=lambda _row, _item_id, _item: None,
            refresh=lambda: picker.fill(bridge.current()),
            toast=toast,
        )
        group.add(picker.build(window, title="Overlay theme", tooltip="Themes"))
        picker.fill(current)
        self._built.append((picker, window))
        return picker, bridge, window, toast

    def test_rows_name_the_active_choice_and_keep_a_decorative_check(self):
        # The page is in a window, where a list box overwrites a row's selected
        # state, so the active row's name says it.
        from gi.repository import Gtk

        picker, bridge, window, _toast = self._build(presets=("default", "nord"))
        label = Gtk.AccessibleProperty.LABEL

        def named_active(item_id):
            row = picker.rows[item_id]
            if not Gtk.test_accessible_has_property(row, label):
                return False
            assert row.get_root() is window
            assert accessible_mismatch(row, label, f"{row.get_title()} Active") is None
            # The row's template labels it by its title, which outranks the label.
            assert accessible_mismatch(row, Gtk.AccessibleRelation.LABELLED_BY) is None
            return True

        assert named_active("default")
        assert not named_active("nord")
        picker.fill("nord")
        assert not named_active("default")
        assert named_active("nord")
        picker.fill("default")

        checks = [
            widget
            for widget in descendants(picker.rows["default"])
            if isinstance(widget, Gtk.Image)
            and widget.get_icon_name() == "object-select-symbolic"
        ]
        assert len(checks) == 1
        assert checks[0].get_accessible_role() == Gtk.AccessibleRole.PRESENTATION
        assert picker.rows["default"].get_focusable()

        window.present()
        picker.expander.set_expanded(True)
        settle()
        assert picker.rows["default"].grab_focus()
        assert window.get_focus() is picker.rows["default"]
        picker.rows["default"].activate()
        picker.rows["nord"].activate()
        bridge.apply.assert_called_once_with("nord")

    @pytest.mark.parametrize("name", ["<b>Not markup</b>", "A & B <x>"])
    def test_shelf_rows_follow_a_divider_and_render_their_text_as_text(self, name: str):
        def read(item_id):
            if item_id == "user:shared":
                return SimpleNamespace(meta=_meta(name, "<i>Sam</i>"))
            return SimpleNamespace(meta=_meta())

        picker, bridge, _window, _toast = self._build(
            presets=("default", "nord"), read=read
        )
        assert picker._shelf_divider is None

        bridge.shelf = lambda: ["user:shared"]
        picker.fill("default")

        rows = list(picker.rows.values())
        assert list(picker.rows) == ["default", "nord", "user:shared"]
        assert picker._shelf_divider.get_next_sibling() is rows[-1]
        assert rows[1].get_next_sibling() is picker._shelf_divider
        assert rows[-1].get_title() == name
        assert rows[-1].get_subtitle() == "by <i>Sam</i>"
        assert not rows[-1].get_use_markup()

    def test_an_unreadable_file_has_no_row(self):
        picker, _bridge, _window, _toast = self._build(
            shelf=["user:broken"],
            read=lambda item_id: (
                None if item_id == "user:broken" else SimpleNamespace(meta=_meta())
            ),
        )
        assert list(picker.rows) == ["default"]
        assert picker._shelf_divider is None

    def test_the_import_button_opens_one_disabled_chooser(self, chooser):
        from gi.repository import Gio, Gtk

        picker, _bridge, window, _toast = self._build()
        button = picker._import_button

        button.emit("clicked")
        button.emit("clicked")

        # A button's label names it through a relation that hides any label property.
        assert not Gtk.test_accessible_has_relation(
            button, Gtk.AccessibleRelation.LABELLED_BY
        )
        assert (
            accessible_mismatch(button, Gtk.AccessibleProperty.LABEL, "Import theme")
            is None
        )
        assert button.get_label() == "Import…"
        assert button.get_tooltip_text() == (
            "Adds a .toml theme to this list without applying it"
        )
        assert not button.get_sensitive()
        [opened] = chooser.opened
        assert opened.parent is window
        assert opened.properties["title"] == "Import theme"
        assert isinstance(opened.cancellable, Gio.Cancellable)
        assert opened.properties["filters"].get_n_items() == 1
        toml = opened.properties["filters"].get_item(0)
        assert toml.get_name() == "Overlay themes (*.toml)"
        assert opened.default_filter is toml
        assert _filter_matches(toml, "shared.toml")
        assert not _filter_matches(toml, "shared.json")

    # An open picker already shows the new row when it is added; a closed one shows
    # it only once it expands.
    @pytest.mark.parametrize("expanded", [False, True])
    def test_successful_import_reveals_and_focuses_the_new_row(
        self, chooser, tmp_path, expanded
    ):
        from gi.repository import Gio

        shelf = []

        def import_file(_path):
            shelf.append("user:shared")
            return "user:shared"

        picker, bridge, window, toast = self._build()
        bridge.shelf = lambda: shelf
        bridge.import_file.side_effect = import_file
        window.present()
        picker.expander.set_expanded(expanded)
        wait_until(lambda: picker.rows["default"].get_mapped() == expanded)
        picker._import_button.emit("clicked")

        chooser.answer(Gio.File.new_for_path(str(tmp_path / "shared.toml")))
        row = picker.rows["user:shared"]
        wait_until(lambda: window.get_focus() is row)

        assert picker.expander.get_expanded()
        bridge.import_file.assert_called_once_with(tmp_path / "shared.toml")
        toast.assert_called_once_with("Theme imported. Select it to apply.")
        assert picker._import_button.get_sensitive()
        bridge.apply.assert_not_called()
        row.activate()
        bridge.apply.assert_called_once_with("user:shared")

    @pytest.mark.parametrize(
        ("domain", "code"),
        [
            ("dialog", "CANCELLED"),
            ("dialog", "DISMISSED"),
            ("gio", "CANCELLED"),
        ],
    )
    def test_cancel_and_dismiss_are_silent(self, chooser, domain, code):
        from gi.repository import Gio, GLib, Gtk

        error_domain = (
            Gtk.DialogError.quark() if domain == "dialog" else Gio.io_error_quark()
        )
        error_code = (
            getattr(Gtk.DialogError, code)
            if domain == "dialog"
            else getattr(Gio.IOErrorEnum, code)
        )
        picker, bridge, _window, toast = self._build()
        rows = dict(picker.rows)
        picker._import_button.emit("clicked")

        dialog = chooser.answer(
            GLib.Error.new_literal(error_domain, "cancelled", error_code)
        )

        assert dialog.finished
        bridge.import_file.assert_not_called()
        toast.assert_not_called()
        assert picker.rows == rows
        assert not picker.expander.get_expanded()
        assert picker._import_button.get_sensitive()
        picker._import_button.emit("clicked")
        assert len(chooser.opened) == 2

    def test_a_chooser_failure_is_reported(self, chooser):
        from gi.repository import GLib, Gtk

        picker, bridge, _window, toast = self._build()
        picker._import_button.emit("clicked")

        chooser.answer(
            GLib.Error.new_literal(
                Gtk.DialogError.quark(), "failed", Gtk.DialogError.FAILED
            )
        )

        bridge.import_file.assert_not_called()
        toast.assert_called_once_with("Couldn't open the theme file")
        picker._import_button.emit("clicked")
        assert len(chooser.opened) == 2

    def test_invalid_import_is_reported_without_rerender(
        self, chooser, tmp_path, caplog
    ):
        from gi.repository import Gio

        error = ValueError("That is not a Quoth theme")
        picker, bridge, _window, toast = self._build()
        bridge.import_file.side_effect = error
        rows = dict(picker.rows)
        picker._import_button.emit("clicked")

        chooser.answer(Gio.File.new_for_path(str(tmp_path / "shared.toml")))

        bridge.import_file.assert_called_once()
        toast.assert_called_once_with(str(error))
        assert picker.rows == rows
        assert "shared.toml" in caplog.messages[-1]
        assert caplog.messages[-1].endswith(": That is not a Quoth theme")

    def test_a_failed_write_rerenders_the_actual_shelf_without_guessing_focus(
        self, chooser, tmp_path, caplog
    ):
        from gi.repository import Gio

        picker, bridge, window, toast = self._build()
        bridge.import_file.side_effect = OSError("disk full")
        bridge.shelf = lambda: ["user:shared"]  # the copy landed after all
        window.present()
        picker._import_button.emit("clicked")

        caplog.set_level("WARNING")
        caplog.clear()
        chooser.answer(Gio.File.new_for_path(str(tmp_path / "shared.toml")))
        row = picker.rows["user:shared"]
        wait_until(row.get_mapped)
        settle()  # a focus queued on the row's map would have run

        assert [(r.levelname, r.exc_info) for r in caplog.records] == [("ERROR", None)]
        assert "disk full" in caplog.messages[0]
        bridge.import_file.assert_called_once()
        assert picker.expander.get_expanded()
        assert window.get_focus() is not row
        toast.assert_called_once_with(
            "Couldn't confirm the import. Check the theme list."
        )

    def test_a_nonlocal_file_is_rejected(self, chooser, caplog):
        from gi.repository import Gio

        picker, bridge, _window, toast = self._build()
        picker._import_button.emit("clicked")

        # A remote location's URI names the account and the host.
        chooser.answer(Gio.File.new_for_uri("sftp://bob@host.lan/theme.toml"))

        bridge.import_file.assert_not_called()
        toast.assert_called_once_with("Choose a local theme file")
        assert caplog.messages[-1] == (
            "Rejected theme import: a sftp location has no local path"
        )
        picker._import_button.emit("clicked")
        assert len(chooser.opened) == 2

    def test_a_late_answer_after_close_has_no_side_effects(self, chooser, tmp_path):
        from gi.repository import Gio

        picker, bridge, _window, toast = self._build()
        rows = dict(picker.rows)
        picker._import_button.emit("clicked")

        picker.close()
        dialog = chooser.answer(Gio.File.new_for_path(str(tmp_path / "shared.toml")))

        assert chooser.opened[0].cancellable.is_cancelled()
        assert dialog.finished
        bridge.import_file.assert_not_called()
        assert not picker._import_button.get_sensitive()
        assert picker.rows == rows
        toast.assert_not_called()
        picker._import_button.emit("clicked")
        assert len(chooser.opened) == 1

    # A shelf file can change after identification, so an id without a row is the
    # user's own file too.
    @pytest.mark.parametrize("current", [None, "user:missing"])
    def test_the_users_own_file_is_replaced_only_on_confirmation(self, current):
        from gi.repository import Gtk

        picker, bridge, window, toast = self._build(current=current)
        window.present()
        rows = dict(picker.rows)
        picker.rows["default"].activate()
        wait_until(lambda: window.get_visible_dialog() is not None)
        dialog = window.get_visible_dialog()
        wait_until(dialog.get_mapped)
        buttons = [w for w in descendants(dialog) if isinstance(w, Gtk.Button)]
        assert [button.get_label() for button in buttons] == ["Cancel", "Replace"]
        assert [button.get_cursor().get_name() for button in buttons] == [
            "pointer",
            "pointer",
        ]
        assert dialog.get_heading() == "Replace your theme?"
        assert dialog.get_body() == "Applying Default replaces the file."

        dialog.emit("response", "cancel")
        bridge.apply.assert_not_called()
        dialog.emit("response", "replace")

        bridge.apply.assert_called_once_with("default")
        toast.assert_not_called()
        assert picker.rows["default"] is not rows["default"]  # re-read
        dialog.force_close()

    def test_a_confirmation_does_nothing_after_close(self):
        picker, bridge, window, _toast = self._build(current=None)
        window.present()
        picker.rows["default"].activate()
        wait_until(lambda: window.get_visible_dialog() is not None)
        dialog = window.get_visible_dialog()

        picker.close()
        dialog.emit("response", "replace")

        bridge.apply.assert_not_called()
        dialog.force_close()

    @pytest.mark.parametrize(
        ("error", "level", "message"),
        [
            (
                ValueError("That is not a Quoth theme"),
                "WARNING",
                "That is not a Quoth theme",
            ),
            (
                OSError("directory sync failed"),
                "ERROR",
                "Couldn't confirm the change. Check the selected theme.",
            ),
        ],
    )
    def test_a_failed_apply_is_reported_and_shows_the_file(
        self, caplog, error, level, message
    ):
        picker, bridge, _window, toast = self._build(presets=("default", "nord"))
        bridge.apply.side_effect = error
        nord = picker.rows["nord"]

        caplog.set_level("WARNING")
        caplog.clear()
        nord.activate()

        assert [(r.levelname, r.exc_info) for r in caplog.records] == [(level, None)]
        assert str(error) in caplog.messages[0]
        toast.assert_called_once_with(message)
        assert picker.rows["nord"] is not nord  # re-read from disk

    def test_a_shelf_id_is_applied_unchanged(self):
        item_id = "user:shared\n‮" + "x" * 100
        picker, bridge, _window, _toast = self._build(shelf=[item_id])

        picker.rows[item_id].activate()

        bridge.apply.assert_called_once_with(item_id)


def _filter_matches(file_filter, name):
    from gi.repository import Gio

    info = Gio.FileInfo()
    info.set_display_name(name)
    info.set_name(name)
    return file_filter.match(info)
