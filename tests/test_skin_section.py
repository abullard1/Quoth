# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Tests for `skin_section`: the Settings app-skin chooser and picker."""

from dataclasses import replace
from unittest.mock import Mock, patch

import pytest

from quoth.skin import DEFAULT_SKIN, SkinMeta, load_skin
from quoth.skin_section import (
    _CUSTOM_SKIN,
    SkinBridge,
    SkinSection,
    _palette_ribbon,
    _ribbon_bands,
    _skin_label,
)
from tests.support import accessible_mismatch, descendants, wait_until


def _skin(name="", author="", description=""):
    return replace(
        DEFAULT_SKIN,
        meta=SkinMeta(name or None, author or None, description or None),
    )


def test_labels():
    assert _skin_label("default") == "Default"
    assert _skin_label(_CUSTOM_SKIN) == "Custom"


@pytest.mark.usefixtures("display")
class TestSkinSectionRuntime:
    @pytest.fixture(autouse=True)
    def _close_built(self):
        self._built = []
        yield
        # Popped, since pytest keeps each test instance until exit, where finalising
        # a widget fails.
        while self._built:
            section, window = self._built.pop()
            section.close()
            window.destroy()

    def _build(
        self,
        current="default",
        shelf_ids=None,
        skin_of=None,
        load_error=None,
        presets=(),
        toast=None,
    ):
        from gi.repository import Adw

        Adw.init()
        window = Adw.PreferencesWindow()
        page = Adw.PreferencesPage()
        window.add(page)
        ids = list(shelf_ids or [])
        bridge = SkinBridge(
            presets=list(presets),
            shelf=lambda: ids,
            current=lambda: current,
            skin_of=skin_of or (lambda _skin_id: _skin()),
            load_error=load_error or (lambda: None),
            apply=Mock(),
            import_file=Mock(),
        )
        section = SkinSection(bridge, toast=toast or Mock())
        section.build(page, window)
        self._built.append((section, window))
        return section, bridge, window

    def test_error_and_high_contrast_share_existing_group_description(
        self, monkeypatch
    ):
        from gi.repository import Adw

        high_contrast = [True]
        monkeypatch.setattr(
            Adw.StyleManager,
            "get_high_contrast",
            lambda manager: high_contrast[0],
        )
        errors = ["Couldn't load the skin. Keeping the current appearance."]
        section, _bridge, _window = self._build(load_error=lambda: errors[0])
        description = section._group.get_description()
        assert errors[0] in description
        assert "System colors are shown" in description

        high_contrast[0] = False
        errors[0] = None
        Adw.StyleManager.get_default().notify("high-contrast")
        assert section._group.get_description() == ""

    def test_a_rows_tooltip_adds_why_bands_are_patterned(self):
        section, _bridge, _window = self._build(
            shelf_ids=["user:shared"],
            skin_of=lambda skin_id: (
                _skin(description="Description")
                if skin_id == "user:shared"
                else _skin()
            ),
        )
        assert section._picker.rows["user:shared"].get_tooltip_text() == (
            "Description\nPatterned bands show system colors or tints of the text color"
        )

    def test_default_leads_the_presets_and_a_choice_renders_from_the_file(self):
        section, bridge, _window = self._build(
            current="nord", presets=["dracula", "nord"]
        )
        assert list(section._picker.rows) == ["default", "dracula", "nord"]
        assert section._picker.expander.get_subtitle() == "Nord"

        bridge.apply.side_effect = lambda skin_id: setattr(
            bridge, "current", lambda: skin_id
        )
        section._picker.rows["dracula"].activate()

        assert section._picker.expander.get_subtitle() == "Dracula"

    def test_palette_ribbons_use_active_scheme_and_stay_neutral_in_high_contrast(
        self, tmp_path
    ):
        from gi.repository import Gtk

        from quoth.skin import Skin

        light = replace(
            DEFAULT_SKIN.light,
            window="#111111",
            view="#222222",
            card="#333333",
            accent="#444444",
        )
        dark = replace(
            DEFAULT_SKIN.dark,
            window="#aaaaaa",
            view="#bbbbbb",
            card="#cccccc",
            accent="#dddddd",
        )
        skin = Skin(light=light, dark=dark)
        omitted = tmp_path / "omitted.toml"
        explicit = tmp_path / "explicit.toml"
        omitted.write_text("kind = 'skin'\n")
        explicit.write_text(
            f"kind = 'skin'\n[dark]\nwindow = '{DEFAULT_SKIN.dark.window}'\n"
            f"view = '{DEFAULT_SKIN.dark.view}'\n"
        )
        omitted_skin = load_skin(omitted)
        explicit_skin = load_skin(explicit)
        manager = Mock()
        manager.get_dark.return_value = False
        manager.get_high_contrast.return_value = False

        with patch.object(
            Gtk.DrawingArea, "add_tick_callback", autospec=True
        ) as add_tick:
            ribbon = _palette_ribbon(skin, manager)

        assert ribbon.get_content_width() == 40
        assert ribbon.get_content_height() == 40
        assert ribbon.get_accessible_role() == Gtk.AccessibleRole.PRESENTATION
        add_tick.assert_not_called()
        assert ribbon._quoth_palette_bands == (
            "#111111",
            "#222222",
            "#333333",
            "#444444",
        )
        assert _ribbon_bands(skin, dark=True, high_contrast=False) == (
            "#aaaaaa",
            "#bbbbbb",
            "#cccccc",
            "#dddddd",
        )
        assert omitted_skin == explicit_skin == DEFAULT_SKIN
        assert _ribbon_bands(
            omitted_skin, dark=True, high_contrast=False
        ) == _ribbon_bands(explicit_skin, dark=True, high_contrast=False)
        assert _ribbon_bands(omitted_skin, dark=True, high_contrast=False) == (
            DEFAULT_SKIN.dark.window,
            DEFAULT_SKIN.dark.view,
            DEFAULT_SKIN.dark.card,
            DEFAULT_SKIN.dark.accent,
        )
        assert _ribbon_bands(omitted_skin, dark=False, high_contrast=False) == (
            DEFAULT_SKIN.light.window,
            DEFAULT_SKIN.light.view,
            DEFAULT_SKIN.light.card,
            DEFAULT_SKIN.light.accent,
        )
        assert _ribbon_bands(skin, dark=False, high_contrast=True) == (
            None,
            None,
            None,
            None,
        )

    def test_ribbon_stays_square_in_a_tall_row(self):
        from gi.repository import Adw, Gtk

        ribbon = _palette_ribbon(DEFAULT_SKIN, Adw.StyleManager.get_default())
        row = Adw.ActionRow(title="Skin", subtitle="A taller subtitle")
        row.set_size_request(-1, 100)
        row.add_prefix(ribbon)
        rows = Gtk.ListBox()
        rows.append(row)
        window = Adw.Window(content=rows)
        try:
            window.present()
            wait_until(lambda: ribbon.get_width() > 0)
            assert row.get_height() > 60
            assert (ribbon.get_width(), ribbon.get_height()) == (40, 40)
        finally:
            window.destroy()

    def test_ribbon_preserves_the_callers_clip(self):
        import cairo
        from gi.repository import Adw, Gtk

        with patch.object(Gtk.DrawingArea, "set_draw_func") as set_draw:
            ribbon = _palette_ribbon(DEFAULT_SKIN, Adw.StyleManager.get_default())
        draw = set_draw.call_args.args[0]
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 40, 40)
        context = cairo.Context(surface)
        context.rectangle(0, 0, 15, 15)
        context.clip()
        expected = context.clip_extents()

        draw(ribbon, context, 40, 40)

        assert context.clip_extents() == expected
        # The ribbon's own clip rounds the corners, so the corner shows a leak.
        assert context.in_clip(0.5, 0.5)

    def test_ribbon_paints_set_roles_and_patterns_automatic_ones(self):
        import cairo
        from gi.repository import Gtk

        from quoth.skin import Skin

        manager = Mock()
        manager.get_dark.return_value = False
        manager.get_high_contrast.return_value = False
        light = replace(DEFAULT_SKIN.light, window="#ff0000", accent="#00ff00")
        skin = Skin(light=light)
        with patch.object(Gtk.DrawingArea, "set_draw_func") as set_draw:
            ribbon = _palette_ribbon(skin, manager)
        draw = set_draw.call_args.args[0]
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 40, 40)

        draw(ribbon, cairo.Context(surface), 40, 40)

        data, stride = surface.get_data(), surface.get_stride()

        def bgra(x, y):
            return tuple(data[y * stride + x * 4 : y * stride + x * 4 + 4])

        assert bgra(20, 7) == (0x00, 0x00, 0xFF, 0xFF)  # window, #ff0000
        assert bgra(20, 37) == (0x00, 0xFF, 0x00, 0xFF)  # accent, #00ff00
        # The automatic view band below the window band is hatched, not flat.
        assert len({bgra(x, 19) for x in range(8, 32)}) > 1

    def test_automatic_roles_use_the_pattern(self):
        from gi.repository import Gtk

        skin = replace(_skin(), dark=DEFAULT_SKIN.light)
        section, _bridge, _window = self._build(
            shelf_ids=["user:plain"],
            skin_of=lambda skin_id: skin if skin_id == "user:plain" else _skin(),
        )
        ribbons = [
            widget
            for widget in descendants(section._picker.rows["user:plain"])
            if isinstance(widget, Gtk.DrawingArea)
            and hasattr(widget, "_quoth_palette_bands")
        ]
        assert len(ribbons) == 1
        assert ribbons[0]._quoth_palette_bands[:3] == (None, None, None)

    def test_an_unreadable_shelf_skin_is_skipped(self, caplog):
        def skin_of(skin_id):
            if skin_id == "user:broken":
                raise ValueError("The skin file is not valid TOML")
            return _skin()

        caplog.set_level("WARNING")
        section, _bridge, _window = self._build(
            shelf_ids=["user:broken", "user:rose"], skin_of=skin_of
        )
        assert list(section._picker.rows) == ["default", "user:rose"]
        # Rows are rebuilt on every render; the same failure warns once.
        section._render_skin_rows()
        [warning] = caplog.messages
        assert "user:broken" in warning
        assert "not valid TOML" in warning

    def test_a_cut_preview_failure_still_shows_the_home_as_a_tilde(
        self, long_home, caplog
    ):
        def skin_of(skin_id):
            if skin_id == "user:gone":
                raise FileNotFoundError(
                    2,
                    "No such file or directory",
                    str(long_home / ".config/quoth/gone.toml"),
                )
            return _skin()

        self._build(shelf_ids=["user:gone"], skin_of=skin_of)
        [warning] = [m for m in caplog.messages if "Could not preview" in m]
        assert "~/.config" in warning
        assert "maximilian" not in warning

    def test_scheme_change_rebuilds_ribbons(self, monkeypatch):
        from gi.repository import Adw, Gtk

        dark = [False]
        monkeypatch.setattr(Adw.StyleManager, "get_dark", lambda _manager: dark[0])
        monkeypatch.setattr(
            Adw.StyleManager, "get_high_contrast", lambda _manager: False
        )
        section, _bridge, _window = self._build(shelf_ids=["user:rose"])
        old_row = section._picker.rows["user:rose"]

        def ribbon_bands(row):
            [bands] = [
                widget._quoth_palette_bands
                for widget in descendants(row)
                if isinstance(widget, Gtk.DrawingArea)
                and hasattr(widget, "_quoth_palette_bands")
            ]
            return bands

        assert ribbon_bands(old_row) == (
            DEFAULT_SKIN.light.window,
            DEFAULT_SKIN.light.view,
            DEFAULT_SKIN.light.card,
            DEFAULT_SKIN.light.accent,
        )
        dark[0] = True
        Adw.StyleManager.get_default().notify("dark")
        assert section._picker.rows["user:rose"] is not old_row
        assert ribbon_bands(section._picker.rows["user:rose"]) == (
            DEFAULT_SKIN.dark.window,
            DEFAULT_SKIN.dark.view,
            DEFAULT_SKIN.dark.card,
            DEFAULT_SKIN.dark.accent,
        )

    def test_custom_row_explains_unavailable_palette(self):
        section, _bridge, _window = self._build(current=None)
        row = section._picker.rows[_CUSTOM_SKIN]
        assert row.get_tooltip_text() == (
            "Palette preview unavailable for this custom skin"
        )

    @pytest.mark.parametrize("current", [None, "user:missing"])
    def test_unmatched_active_content_is_custom(self, current):
        section, _bridge, _window = self._build(current=current)
        assert list(section._picker.rows) == ["default", _CUSTOM_SKIN]
        assert section._picker.expander.get_subtitle() == "Custom"
        assert not section._picker.rows[_CUSTOM_SKIN].get_activatable()

    def test_import_names_skins(self, chooser):
        from gi.repository import Gtk

        section, _bridge, _window = self._build()
        button = section._picker._import_button
        button.emit("clicked")

        label = Gtk.AccessibleProperty.LABEL
        assert accessible_mismatch(button, label, "Import skin") is None
        [opened] = chooser.opened
        assert opened.properties["filters"].get_item(0).get_name() == (
            "App skins (*.toml)"
        )

    def test_close_disconnects_appearance_signals(self):
        from gi.repository import Adw

        errors = [None]
        section, _bridge, _window = self._build(load_error=lambda: errors[0])
        rows = dict(section._picker.rows)

        section.close()
        errors[0] = "Couldn't load the skin. Keeping the current appearance."
        Adw.StyleManager.get_default().notify("dark")
        Adw.StyleManager.get_default().notify("high-contrast")

        assert section._group.get_description() == ""
        assert section._picker.rows == rows


def test_settings_skin_is_independent_of_overlay_capability(
    display, find_widget, monkeypatch
):
    from gi.repository import Adw

    from quoth.config import Config
    from quoth.models import ModelManager
    from quoth.settings import ModelSwitcher
    from quoth.settings_window import SettingsWindow

    monkeypatch.setattr(
        "quoth.settings_window.presentation.overlay_available", lambda: False
    )
    bridge = SkinBridge(
        presets=[],
        shelf=lambda: [],
        current=lambda: "default",
        skin_of=lambda _skin_id: _skin(),
        load_error=lambda: None,
        apply=Mock(),
        import_file=Mock(),
    )
    dialog = SettingsWindow(
        Config(),
        ModelManager(),
        ModelSwitcher(None, None, None, reconcile=lambda: None, notify=lambda _: None),
        skin_bridge=bridge,
        reconcile_engine=lambda: None,
        enumerate_microphones=lambda: [],
    )
    try:
        assert find_widget(dialog, Adw.ExpanderRow, "App skin") is not None
        assert dialog._overlay_section is None
        assert dialog._skin_section is not None
    finally:
        dialog._on_settings_close()
        dialog.destroy()
