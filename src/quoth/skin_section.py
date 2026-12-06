# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Settings > General > Appearance: the application skin picker."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import gi
from loguru import logger

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gtk  # noqa: E402

from quoth import brand, paths  # noqa: E402
from quoth.atomic_write import diagnostic  # noqa: E402
from quoth.shelf_picker import ShelfPicker, id_label, mark_active  # noqa: E402

if TYPE_CHECKING:
    from quoth.skin import Skin


_CUSTOM_SKIN = "custom"
# Unreadable shelf skins already warned about, with their error: rows are rebuilt on
# every render, so the same failure warns once.
_warned_skins: set[tuple[str, str]] = set()
_RIBBON_SIZE = 40
_RIBBON_BANDS = (14, 10, 10, 6)
_RIBBON_RADIUS = 6
_AUTOMATIC_BANDS_HELP = "Patterned bands show system colors or tints of the text color"
_CUSTOM_BANDS_HELP = "Palette preview unavailable for this custom skin"


def _skin_label(skin_id: str) -> str:
    """Return the fallback picker label for a skin id, such as 'Catppuccin'.

    A [meta] name, when the file carries one, wins over this in the picker's rows.
    """
    if skin_id == "default":
        return "Default"
    if skin_id == _CUSTOM_SKIN:
        return "Custom"
    return id_label(skin_id, "Unnamed skin")


def _ribbon_bands(
    skin: Skin | None, *, dark: bool, high_contrast: bool
) -> tuple[str | None, ...]:
    """Return the window, view, card and accent colours; None draws a patterned band."""
    if skin is None or high_contrast:
        return (None,) * len(_RIBBON_BANDS)
    palette = skin.dark if dark else skin.light
    return palette.window, palette.view, palette.card, palette.accent


def _palette_ribbon(skin: Skin | None, manager: Adw.StyleManager) -> Gtk.DrawingArea:
    """Return a skin's palette as bands, patterned where the system colour shows.

    With no skin to draw, as for the Custom row, every band is patterned.
    """
    bands = _ribbon_bands(
        skin,
        dark=manager.get_dark(),
        high_contrast=manager.get_high_contrast(),
    )
    ribbon = Gtk.DrawingArea(
        accessible_role=Gtk.AccessibleRole.PRESENTATION,
        can_target=False,
        focusable=False,
        valign=Gtk.Align.CENTER,
    )
    ribbon.set_content_width(_RIBBON_SIZE)
    ribbon.set_content_height(_RIBBON_SIZE)
    ribbon._quoth_palette_bands = bands

    def draw(area, context, width, height) -> None:
        radius = min(_RIBBON_RADIUS, width / 2, height / 2)
        context.new_sub_path()
        context.arc(width - radius, radius, radius, -math.pi / 2, 0)
        context.arc(width - radius, height - radius, radius, 0, math.pi / 2)
        context.arc(radius, height - radius, radius, math.pi / 2, math.pi)
        context.arc(radius, radius, radius, math.pi, 3 * math.pi / 2)
        context.close_path()
        outline = context.copy_path()
        context.save()
        context.clip()

        foreground = area.get_color()
        y = 0.0
        for value, units in zip(bands, _RIBBON_BANDS, strict=True):
            band_height = height * units / _RIBBON_SIZE
            if value is not None:
                colour = Gdk.RGBA()
                colour.parse(value)
                context.set_source_rgba(
                    colour.red, colour.green, colour.blue, colour.alpha
                )
                context.rectangle(0, y, width, band_height)
                context.fill()
            else:
                context.set_source_rgba(
                    foreground.red, foreground.green, foreground.blue, 0.08
                )
                context.rectangle(0, y, width, band_height)
                context.fill()
                context.save()
                context.rectangle(0, y, width, band_height)
                context.clip()
                context.set_source_rgba(
                    foreground.red, foreground.green, foreground.blue, 0.28
                )
                context.set_line_width(1)
                for x in range(-height, width + height, 6):
                    context.move_to(x, y + band_height)
                    context.line_to(x + band_height, y)
                context.stroke()
                context.restore()
            y += band_height

        context.restore()
        context.set_source_rgba(foreground.red, foreground.green, foreground.blue, 0.18)
        context.set_line_width(1)
        context.append_path(outline)
        context.stroke()

    ribbon.set_draw_func(draw)
    return ribbon


@dataclass
class SkinBridge:
    """App-side skin operations the settings view consumes.

    `SkinRuntime` owns skin.toml and the monitor watching it, so the view never touches
    the file. `presets` is a snapshot, since package data cannot change at runtime.
    """

    presets: list[str]  # bundled preset ids, in picker order
    # The 'user:<stem>' ids of the user skins directory, re-read on every render.
    shelf: Callable[[], list[str]]
    # The applied skin id: "default" when there is no file, None for the user's own.
    current: Callable[[], str | None]
    skin_of: Callable[[str], Skin]  # any picker id parsed, for drawing it
    load_error: Callable[[], str | None]  # last active-file load failure, if any
    # Copy a preset or user skin over skin.toml, or remove it for Default.
    apply: Callable[[str], None]
    import_file: Callable[[Path], str]  # copy one local TOML file to the user shelf


class SkinSection:
    """The application skin picker on the General page."""

    def __init__(self, bridge: SkinBridge, *, toast: Callable[[str], None]):
        self._bridge = bridge
        self._picker = ShelfPicker(
            "skin",
            bridge,
            replace=(
                "Replace your app skin?",
                "Your skin.toml has changes that aren't in a saved skin. "
                "Applying {label} replaces the whole file.",
            ),
            presets=["default", *bridge.presets],
            read=self._read_skin,
            label=_skin_label,
            decorate=self._decorate_skin_row,
            refresh=self._render_skin_rows,
            toast=toast,
        )
        self._group: Adw.PreferencesGroup | None = None
        self._style_manager: Adw.StyleManager | None = None
        self._style_handlers: list[int] = []

    def build(self, page: Adw.PreferencesPage, window: Adw.PreferencesWindow) -> None:
        """Add the Appearance group and its skin picker to `page`.

        Clicking a row applies that skin through the bridge. `window` parents the
        confirm and import dialogs.
        """
        group = Adw.PreferencesGroup(title="Appearance")
        self._group = group
        page.add(group)
        self._style_manager = Adw.StyleManager.get_default()
        self._style_handlers = [
            self._style_manager.connect(signal, self._on_appearance_changed)
            for signal in ("notify::dark", "notify::high-contrast")
        ]
        self._update_group_description()

        group.add(
            self._picker.build(
                window,
                title="App skin",
                tooltip="Changes the colors of Quoth's own windows, in light and dark",
            )
        )
        self._render_skin_rows()

    def close(self) -> None:
        """Release the window: cancel a pending import and stop following the style."""
        self._picker.close()
        if self._style_manager is not None:
            for handler in self._style_handlers:
                self._style_manager.disconnect(handler)
        self._style_handlers.clear()
        self._style_manager = None

    def _on_appearance_changed(self, *_args) -> None:
        self._update_group_description()
        self.refresh_skin()

    def _update_group_description(self, *_args) -> None:
        self._set_group_description(self._bridge.load_error())

    def _set_group_description(self, error: str | None) -> None:
        if self._group is None:
            return
        messages = []
        if error:
            messages.append(error)
        if self._style_manager is not None and self._style_manager.get_high_contrast():
            messages.append(
                "High contrast is on. System colors are shown while your selected skin is remembered."
            )
        self._group.set_description("\n".join(messages))

    def refresh_skin(self) -> None:
        """Re-render after skin.toml changes, from an apply or a hand edit.

        `_on_appearance_changed` also calls it when dark mode or high contrast changes.
        """
        if self._style_manager is not None:
            self._render_skin_rows()

    def _render_skin_rows(self) -> None:
        """Rebuild every skin row and the expander subtitle from the file on disk.

        `current` is read once, so every row and the subtitle agree.
        """
        current = self._bridge.current()
        self._set_group_description(self._bridge.load_error())
        active = self._picker.fill(current)
        expander = self._picker.expander
        if active is not None:
            expander.set_subtitle(self._picker.rows[active].get_title())
        else:
            row = Adw.ActionRow(title="Custom", subtitle="Your current skin.toml")
            row.set_use_markup(False)
            row.add_prefix(_palette_ribbon(None, self._style_manager))
            row.set_tooltip_text(_CUSTOM_BANDS_HELP)
            mark_active(row)
            self._picker.add_shelf_row(_CUSTOM_SKIN, row)
            expander.set_subtitle("Custom")
        brand.pointer_cursors(expander)

    def _read_skin(self, skin_id: str) -> Skin | None:
        try:
            return self._bridge.skin_of(skin_id)
        except (ValueError, OSError) as exc:
            failure = (skin_id, str(exc))
            warn = failure not in _warned_skins
            _warned_skins.add(failure)
            (logger.warning if warn else logger.debug)(
                "Could not preview skin {} ({}: {})",
                diagnostic(skin_id),
                type(exc).__name__,
                diagnostic(paths.tilde(str(exc))),
            )
            return None

    def _decorate_skin_row(self, row: Adw.ActionRow, _skin_id: str, skin: Skin) -> None:
        ribbon = _palette_ribbon(skin, self._style_manager)
        row.add_prefix(ribbon)
        help_text = (
            _AUTOMATIC_BANDS_HELP
            if any(value is None for value in ribbon._quoth_palette_bands)
            else None
        )
        tooltip = [skin.meta.description, help_text]
        if text := "\n".join(part for part in tooltip if part):
            row.set_tooltip_text(text)
