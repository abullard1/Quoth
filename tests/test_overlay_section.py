# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Tests for `overlay_section`.

The pure view helpers run anywhere; `TestOverlaySectionRuntime` builds real widgets and
needs a display.
"""

import dataclasses
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quoth.config import Config
from quoth.overlay_section import (
    _CUSTOM_THEME,
    OverlaySection,
    ThemeBridge,
    _theme_label,
    _tier_chip,
)
from quoth.theme import (
    DEFAULT_THEME,
    ThemeMeta,
    apply_theme_id,
    identify_theme,
    import_user_theme,
    list_presets,
    list_user_themes,
    theme_from_id,
)
from tests.support import accessible_mismatch, descendants, wait_until


class TestThemeLabel:
    """Preset names are file stems; the picker shows them as titles."""

    def test_custom_names_the_file_it_stands_for(self):
        assert _theme_label(_CUSTOM_THEME) == "Custom (theme.toml)"

    def test_custom_sentinel_cannot_collide_with_a_preset(self):
        # The picker indexes selection by name, so a real preset called "custom"
        # would make the sentinel ambiguous.
        assert _CUSTOM_THEME not in list_presets()

    def test_every_shipped_preset_gets_a_label(self):
        assert all(_theme_label(name) for name in list_presets())


class TestTierChip:
    """The maturity-chip contract: only defined tiers may badge a row."""

    def test_unknown_tier_is_rejected(self):
        with pytest.raises(ValueError, match="Unknown feature tier"):
            _tier_chip("beta")  # release-tag words are not feature tiers


def test_preview_cycle_stops_and_resets_when_live_theme_disables_motion(monkeypatch):
    disabled = dataclasses.replace(
        DEFAULT_THEME,
        animation=dataclasses.replace(DEFAULT_THEME.animation, enabled=False),
    )
    section = OverlaySection(
        SimpleNamespace(),
        SimpleNamespace(presets=[], live=lambda: disabled),
        toast=Mock(),
    )
    section._theme_preview = Mock()
    section._theme_orbs = [Mock()]
    section._preview_state = "transcribing"
    section._cycle_id = 17
    remove = Mock()
    monkeypatch.setattr("quoth.overlay_section.GLib.source_remove", remove)

    section.set_motion_enabled(True)

    section._theme_preview.set_motion_enabled.assert_called_once_with(False)
    remove.assert_called_once_with(17)
    assert section._cycle_id is None
    assert section._preview_state == "recording"
    section._theme_preview.set_state.assert_called_once_with("recording")
    section._theme_orbs[0].set_motion_enabled.assert_called_once_with(True)


@pytest.mark.usefixtures("display")
class TestOverlaySectionRuntime:
    """Pins GTK calls whose PyGObject wiring cannot be proved headlessly."""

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
        *,
        theme_ids=("default",),
        current="default",
        themes=None,
        error=None,
        motion_enabled=True,
        toast=None,
    ):
        from gi.repository import Adw

        Adw.init()
        window = Adw.PreferencesWindow()
        page = Adw.PreferencesPage()
        errors = [error]
        theme_map = themes or {theme_id: DEFAULT_THEME for theme_id in theme_ids}
        bridge = ThemeBridge(
            presets=list(theme_ids),
            shelf=lambda: [],
            current=lambda: current,
            theme_of=lambda theme_id: theme_map[theme_id],
            live=lambda: theme_map.get(current, DEFAULT_THEME),
            load_error=lambda: errors[0],
            apply=Mock(),
            import_file=Mock(),
        )
        section = OverlaySection(
            Config(),
            bridge,
            toast=toast or Mock(),
            motion_enabled=motion_enabled,
        )
        section.build(page, window)
        window.add(page)
        self._built.append((section, window))
        return section, bridge, window, errors

    def test_accessible_label_marshals(self):
        from gi.repository import Adw, Gtk

        Adw.init()
        row = Adw.ActionRow()
        row.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Orb overlay (Experimental)"]
        )

    @pytest.mark.parametrize("tier", ["preview", "experimental"])
    def test_tier_chip_constructs(self, tier):
        chip = _tier_chip(tier)
        assert chip.get_label() == tier.capitalize()
        assert chip.has_css_class("quoth-tier") and chip.has_css_class(tier)

    def test_native_meter_tracks_real_levels_and_exposes_its_name(self):
        from gi.repository import Gtk

        section, _bridge, _window, _errors = self._build()
        assert Gtk.test_accessible_has_role(section._meter, Gtk.AccessibleRole.METER)
        assert Gtk.test_accessible_has_property(
            section._meter, Gtk.AccessibleProperty.LABEL
        )
        section.push_level(0.42)
        assert section._meter.get_value() == pytest.approx(0.42)

    def test_load_error_uses_overlay_group_description(self):
        section, _bridge, _window, errors = self._build(
            error="Couldn't load the theme. Keeping the current appearance."
        )
        assert section._preview_group.get_description() == errors[0]
        errors[0] = None
        section.refresh_theme()
        assert section._preview_group.get_description() == ""

    @pytest.mark.parametrize(
        "error", [ValueError("Invalid theme"), FileNotFoundError()]
    )
    @pytest.mark.parametrize("current", ["default", "user:changing"])
    def test_stale_shelf_row_is_omitted_without_a_default_preview(self, error, current):
        section, bridge, _window, _errors = self._build(current=current)
        bridge.shelf = lambda: ["user:changing"]
        bridge.theme_of = lambda _theme_id: DEFAULT_THEME
        section._render_theme_rows()
        assert "user:changing" in section._orb_cache

        def read_theme(theme_id):
            if theme_id == "user:changing":
                raise error
            return DEFAULT_THEME

        bridge.theme_of = read_theme
        section._render_theme_rows()

        assert list(section._picker.rows) == ["default"]
        assert list(section._orb_cache) == ["default"]
        assert len(section._theme_orbs) == 1
        assert section._picker.expander.get_subtitle() == (
            "Default" if current == "default" else "Custom (theme.toml)"
        )
        if current == "user:changing":
            bridge.live = lambda: dataclasses.replace(
                DEFAULT_THEME, meta=ThemeMeta(name="My appearance")
            )
            section._render_theme_rows()
            assert section._picker.expander.get_subtitle() == (
                "My appearance (theme.toml)"
            )

        bridge.theme_of = lambda _theme_id: DEFAULT_THEME
        section._render_theme_rows()
        assert section._picker.rows["user:changing"].get_activatable() == (
            current != "user:changing"
        )

    def test_a_cut_preview_failure_still_shows_the_home_as_a_tilde(
        self, long_home, caplog
    ):
        section, bridge, _window, _errors = self._build()
        bridge.shelf = lambda: ["user:gone"]
        error = FileNotFoundError(
            2, "No such file or directory", str(long_home / ".config/quoth/gone.toml")
        )
        bridge.theme_of = Mock(side_effect=error)
        section._render_theme_rows()
        warning = next(m for m in caplog.messages if "Could not preview" in m)
        assert "~/.config" in warning
        assert "maximilian" not in warning

    def test_real_validation_errors_leave_active_theme_and_picker_usable(
        self, chooser, tmp_path
    ):
        from gi.repository import Gio

        toast = Mock()
        section, bridge, _window, _errors = self._build(toast=toast)
        source = tmp_path / "shared.toml"
        shelf = tmp_path / "themes"
        active = tmp_path / "theme.toml"
        before = b'[colors]\naccent = "#654321"\n'
        active.write_bytes(before)
        bridge.shelf = lambda: list_user_themes(shelf)
        bridge.theme_of = lambda theme_id: theme_from_id(theme_id, shelf)
        bridge.import_file = lambda path: import_user_theme(path, shelf)
        bridge.apply = lambda theme_id: apply_theme_id(theme_id, shelf, active)
        source.write_text('[colors]\naccent = "invalid"\n')
        section._picker._import_button.emit("clicked")
        chooser.answer(Gio.File.new_for_path(str(source)))

        message = toast.call_args.args[0]
        assert "accent" in message
        assert "imported" not in message
        assert not shelf.exists()
        assert active.read_bytes() == before
        assert section._picker._import_button.get_sensitive()

        source.write_text('[colors]\naccent = "#123456"\n')
        theme_id = bridge.import_file(source)
        section.refresh_theme()
        assert theme_id in section._picker.rows

        (shelf / "shared.toml").write_text("[colors]\naccent = false\n")
        section._picker.rows[theme_id].activate()

        assert "accent" in toast.call_args.args[0]
        assert active.read_bytes() == before
        assert theme_id not in section._picker.rows
        assert "default" in section._picker.rows

    def test_orb_cache_is_owned_by_row_identity_and_pruned(self):
        changed = dataclasses.replace(
            DEFAULT_THEME,
            palette=dataclasses.replace(
                DEFAULT_THEME.palette, accent=(0.1, 0.2, 0.3, 1.0)
            ),
        )
        themes = {"first": DEFAULT_THEME, "second": DEFAULT_THEME}
        section, _bridge, _window, _errors = self._build(
            theme_ids=("first", "second"),
            current="first",
            themes=themes,
        )
        first = section._orb_cache["first"]
        second = section._orb_cache["second"]
        assert first[1] is not second[1]

        section.refresh_theme()
        assert section._orb_cache["first"] is first
        assert section._orb_cache["second"] is second

        themes["first"] = changed
        section.refresh_theme()
        assert section._orb_cache["first"][1] is not first[1]

        section._theme_bridge.presets.remove("second")
        section.refresh_theme()
        assert set(section._orb_cache) == {"first"}

    def test_real_window_advances_only_expanded_visible_row_orbs(self, monkeypatch):
        from gi.repository import Gtk

        from quoth.orb import Orb

        advances = {}
        advance = Orb.advance

        def count_advance(orb, dt):
            advances[id(orb)] = advances.get(id(orb), 0) + 1
            return advance(orb, dt)

        def frames(count):
            # Enough frames for a ticking orb to advance, so a still one proves gating.
            clock = window.get_frame_clock()
            target = clock.get_frame_counter() + count
            wait_until(lambda: clock.get_frame_counter() >= target)

        monkeypatch.setattr(Orb, "advance", count_advance)
        theme_ids = tuple(f"theme-{index}" for index in range(20))
        section, _bridge, window, _errors = self._build(
            theme_ids=theme_ids, current=theme_ids[0]
        )
        advances.clear()  # constructing an orb warms its simulation
        window.set_default_size(430, 300)
        window.present()
        row_orb_ids = {id(cached[1]) for cached in section._orb_cache.values()}
        first = section._orb_cache[theme_ids[0]][1]
        second = section._orb_cache[theme_ids[1]][1]
        last = section._orb_cache[theme_ids[-1]][1]
        frames(10)
        assert not row_orb_ids.intersection(advances)

        section._picker.expander.set_expanded(True)
        scroller = section._picker.expander.get_parent()
        while not isinstance(scroller, Gtk.ScrolledWindow):
            scroller = scroller.get_parent()
        adjustment = scroller.get_vadjustment()
        wait_until(lambda: adjustment.get_upper() - adjustment.get_page_size() > 250)
        adjustment.set_value(250)
        wait_until(lambda: id(first) in advances and id(second) in advances)
        frames(15)
        assert id(last) not in advances
        assert first is not second
        assert abs(advances[id(first)] - advances[id(second)]) <= 1
        assert section._theme_orbs[0]._viewports
        assert all(
            isinstance(viewport, Gtk.Viewport)
            for viewport in section._theme_orbs[0]._viewports
        )

        # Only the rows' orbs: an orb ticking anywhere else would count here too.
        section._picker.expander.set_expanded(False)
        before = {orb: advances.get(orb, 0) for orb in row_orb_ids}
        frames(10)
        assert {orb: advances.get(orb, 0) for orb in row_orb_ids} == before

        section._picker.expander.set_expanded(True)
        wait_until(lambda: advances[id(first)] > before[id(first)])

    def test_the_orb_row_and_switch_are_named_by_the_visible_labels(self):
        # The row's own title is empty, and a relation to it hides any label.
        from gi.repository import Adw, Gtk

        def label(root, text):
            labels = (w for w in descendants(root) if isinstance(w, Gtk.Label))
            return next(w for w in labels if w.get_label() == text)

        section, _bridge, _window, _errors = self._build()
        switch = section._orb_switch
        row = switch.get_ancestor(Adw.ActionRow)
        title, chip = label(row, "Orb overlay"), label(row, "Experimental")
        subtitle = label(row, "Replaces the pill with your theme's orb")
        for widget in (row, switch):
            assert (
                accessible_mismatch(
                    widget, Gtk.AccessibleRelation.LABELLED_BY, title, chip
                )
                is None
            )
            assert (
                accessible_mismatch(
                    widget, Gtk.AccessibleRelation.DESCRIBED_BY, subtitle
                )
                is None
            )

    def test_the_orb_switch_writes_and_follows_the_overlay_style(self):
        from quoth.pill_view import OrbView, PillView

        section, _bridge, _window, _errors = self._build()
        config = Config()
        # Settings shows every change through the section's sync.
        handler = config.connect_changed(section.sync)
        try:
            section._orb_switch.set_active(True)
            assert config.overlay_style == "orb"
            assert isinstance(section._theme_preview, OrbView)
            Config().overlay_style = "pill"  # another writer
            assert not section._orb_switch.get_active()
            assert isinstance(section._theme_preview, PillView)
            assert config.overlay_style == "pill"
        finally:
            config.settings.disconnect(handler)

    def test_import_names_themes(self, chooser):
        from gi.repository import Gtk

        section, _bridge, _window, _errors = self._build()
        button = section._picker._import_button
        button.emit("clicked")

        label = Gtk.AccessibleProperty.LABEL
        assert accessible_mismatch(button, label, "Import theme") is None
        [opened] = chooser.opened
        assert opened.properties["filters"].get_item(0).get_name() == (
            "Overlay themes (*.toml)"
        )

    def test_confirmed_replace_overwrites_custom_content(self, tmp_path):
        shelf = tmp_path / "themes"
        active = tmp_path / "theme.toml"
        active.write_bytes(b'[colors]\naccent = "#654321"\n')
        section, bridge, window, _errors = self._build(
            theme_ids=("default", "nord"), current=None
        )
        bridge.current = lambda: identify_theme(active, shelf)
        bridge.apply = lambda theme_id: apply_theme_id(theme_id, shelf, active)
        window.present()
        section._picker.rows["nord"].activate()
        wait_until(lambda: window.get_visible_dialog() is not None)

        window.get_visible_dialog().emit("response", "replace")

        assert identify_theme(active, shelf) == "nord"
        assert section._picker.expander.get_subtitle() == "Nord"
