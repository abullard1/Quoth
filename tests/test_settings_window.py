# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Tests for `settings_window`.

Tests that build a real `SettingsWindow` take the `settings_window` fixture.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from quoth import __version__
from quoth.config import Config
from quoth.listener import ListenerState
from quoth.settings_window import UpdateBridge, _feedback_value
from tests.support import (
    FakePortalShortcuts,
    accessible_mismatch,
    button,
    clipboard_text,
    descendants,
    shown_texts,
    wait_until,
)


@pytest.fixture
def settings_window(display):
    """Build a real `SettingsWindow`; each one built is closed and destroyed after."""
    from quoth.models import ModelManager
    from quoth.settings import ModelSwitcher
    from quoth.settings_window import SettingsWindow

    windows = []

    def build(config=None, **kwargs):
        window = SettingsWindow(
            Config() if config is None else config,
            ModelManager(),
            ModelSwitcher(
                None, None, None, reconcile=lambda: None, notify=lambda _: None
            ),
            reconcile_engine=lambda: None,
            enumerate_microphones=lambda: [],
            **kwargs,
        )
        windows.append(window)
        return window

    yield build
    for window in windows:
        window._on_settings_close()
        window.destroy()


@pytest.mark.parametrize(("minor", "announced"), [(5, True), (6, False), (9, False)])
def test_toasts_announce_only_before_native_adwaita_support(minor, announced):
    from quoth.settings_window import SettingsWindow

    view = MagicMock()
    with (
        patch("quoth.settings_window.Adw.get_major_version", return_value=1),
        patch("quoth.settings_window.Adw.get_minor_version", return_value=minor),
        patch("quoth.settings_window.Adw.Toast") as toast,
    ):
        SettingsWindow.show_toast(view, "Ready")
    view.add_toast.assert_called_once_with(toast.return_value)
    assert view.announce.called is announced


def test_toasts_never_render_markup_from_their_message():
    from quoth.settings_window import SettingsWindow

    view = MagicMock()
    message = 'Could not read the skin file (<a href="https://e.vil">x</a>).'
    SettingsWindow.show_toast(view, message)
    toast = view.add_toast.call_args.args[0]
    assert toast.get_title() == message
    assert toast.get_use_markup() is False


def test_capture_cannot_suspend_the_listener_during_dictation():
    from quoth.settings_window import SettingsWindow

    view = MagicMock()
    view._is_idle.return_value = False
    with patch("quoth.settings_window.hotkey_capture.capture_hotkey") as capture:
        SettingsWindow._on_hotkey_row_activated(view, None)
    view.show_toast.assert_called_once()
    view._on_hotkey_capture.assert_not_called()
    capture.assert_not_called()


class TestFeedbackValue:
    """A feedback switch commits only values the config accepts."""

    def test_maps_to_on_off(self):
        assert _feedback_value(True) == "on"
        assert _feedback_value(False) == "off"

    def test_values_are_accepted_by_config(self):
        config = Config()
        for active in (True, False):
            config.sound_feedback = _feedback_value(active)
            assert config.sound_feedback == _feedback_value(active)


def test_the_update_rows_help_shows_over_its_switch(settings_window):
    # A switch without a tooltip of its own shows its row's.
    from gi.repository import Gtk

    dialog = settings_window(
        update_bridge=_update_bridge(SimpleNamespace(available=None))
    )

    row = dialog._update_status_row
    switch = next(w for w in descendants(row) if isinstance(w, Gtk.Switch))
    assert row.get_tooltip_text() == (
        "Asks GitHub for the latest release; nothing is downloaded"
    )
    assert switch.get_tooltip_text() is None


def _update_bridge(state):
    return UpdateBridge(
        available=lambda: state.available,
        checking=lambda: getattr(state, "checking", False),
        checked=lambda: getattr(state, "checked", False),
        failed=lambda: getattr(state, "failed", False),
        check_now=lambda: None,
        view_release=lambda: None,
    )


def test_the_footer_shows_the_version(settings_window):
    dialog = settings_window()
    assert dialog._version_label.get_text() == f"v{__version__}"


def test_update_row_shows_the_live_state_on_refresh(settings_window):
    state = SimpleNamespace(available=None, checking=True)
    dialog = settings_window(update_bridge=_update_bridge(state))

    row = dialog._update_status_row
    assert row.get_subtitle() == "Checking…"
    state.checking, state.failed = False, True
    dialog.refresh_updates()
    assert row.get_subtitle() == "Couldn't check for updates"
    state.available = "9.9.9"
    dialog.refresh_updates()
    assert row.get_subtitle().startswith("9.9.9 available")
    assert dialog._version_label.get_text().endswith("(update available)")


def test_the_volume_slider_is_named_by_its_row(
    settings_window, find_widget, monkeypatch
):
    from gi.repository import Adw, Gtk

    named = {}
    update_property = Gtk.Scale.update_property

    def record_property(scale, names, values):
        named.setdefault(scale, {}).update(zip(names, values, strict=True))
        return update_property(scale, names, values)

    monkeypatch.setattr(Gtk.Scale, "update_property", record_property)
    dialog = settings_window(listener_state=ListenerState.AVAILABLE)
    row = find_widget(dialog, Adw.ActionRow, "Sound volume")
    scale = next(w for w in descendants(row) if isinstance(w, Gtk.Scale))
    assert named[scale] == {
        Gtk.AccessibleProperty.LABEL: "Sound volume",
        Gtk.AccessibleProperty.DESCRIPTION: "Loudness of recording cues",
    }
    assert Gtk.test_accessible_has_property(scale, Gtk.AccessibleProperty.LABEL)
    # Naming the slider leaves the row itself inert.
    assert not row.get_activatable()


def test_cache_status_refresh_forwards_to_engine():
    from quoth.settings_window import SettingsWindow

    dialog = MagicMock()
    SettingsWindow.refresh_cache_status(dialog)
    dialog._engine_section.refresh_cache_status.assert_called_once_with()


def test_settings_always_offers_reporting_and_applies_changes(
    settings_window, find_widget, monkeypatch
):
    from gi.repository import Adw

    from quoth import crash_reports
    from quoth.about import PRIVACY_URL

    dialog = settings_window()
    row = find_widget(dialog, Adw.SwitchRow, crash_reports.SWITCH_TITLE)
    assert row is not None
    assert row.get_subtitle() == crash_reports.SWITCH_SUBTITLE
    assert row.get_tooltip_text() == crash_reports.SWITCH_HELP
    opened = []
    monkeypatch.setattr(
        "quoth.settings_window.open_uri", lambda url, *_: opened.append(url)
    )
    notice = find_widget(dialog, Adw.ActionRow, crash_reports.NOTICE_TITLE)
    assert notice.get_tooltip_text() == crash_reports.NOTICE_HELP
    assert notice.get_activatable()
    notice.emit("activated")
    assert opened == [PRIVACY_URL]
    for kind, title in (
        (Adw.SwitchRow, "Launch at login"),
        (Adw.SwitchRow, "Translate to English"),
        (Adw.SwitchRow, "Recording sound"),
        (Adw.SwitchRow, "Recording notification"),
        (Adw.ExpanderRow, "Keep model loaded"),
    ):
        control = find_widget(dialog, kind, title)
        assert control.get_has_tooltip()
        assert control.get_tooltip_text() not in (
            control.get_title(),
            control.get_subtitle(),
        )
    assert not row.get_active()
    row.set_active(True)
    assert Config().crash_reports is True
    row.set_active(False)
    assert Config().crash_reports is False


def test_portal_shortcut_updates_in_place_and_unsubscribes(
    settings_window, monkeypatch
):
    # A desktop without a settings app, so the command shows as a line.
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
    portal = FakePortalShortcuts()
    config = Config()
    dialog = settings_window(config, portal_shortcuts=portal)

    assert dialog._portal_shortcut_row.get_title() == "Checking shortcut support"
    assert not any(row.get_visible() for row in dialog._line_rows.values())
    assert dialog._hotkey_row is None
    assert portal.configure_calls == 0

    portal.change("unbound")
    assert dialog._portal_shortcut_action.get_label() == "Set up shortcut"
    dialog._portal_shortcut_action.emit("clicked")
    assert portal.configure_calls == 1

    portal.change("ready", "Super+D")
    assert dialog._portal_shortcut_row.get_title() == "Super+D"
    assert (
        dialog._portal_shortcut_row.get_subtitle()
        == "Your desktop manages this shortcut."
    )
    assert dialog._mode_row.get_visible()
    dialog._mode_row.set_selected(1)
    assert config.mode == "push-to-hold"

    portal.version = 1
    portal.change("ready", "Super+D")
    assert not dialog._portal_shortcut_action.get_visible()
    assert (
        dialog._portal_shortcut_row.get_subtitle()
        == "Change this shortcut in your desktop's keyboard settings."
    )

    portal.change("unavailable")
    assert all(row.get_visible() for row in dialog._line_rows.values())
    assert not dialog._mode_row.get_visible()

    dialog._on_settings_close()
    dialog._on_settings_close()
    assert portal.unsubscribe_calls == 1


def test_shortcut_text_is_shown_verbatim(settings_window, monkeypatch):
    # A desktop's key text and a keycap can both read "<" or "&".
    monkeypatch.setattr(
        "quoth.settings_window.hotkey_capture.hotkey_label", lambda _t: "&"
    )
    native = settings_window(listener_state=ListenerState.AVAILABLE)
    portal = FakePortalShortcuts()
    desktop = settings_window(portal_shortcuts=portal)

    assert "&" in shown_texts(native._hotkey_row)
    portal.change("ready", "Ctrl+<")
    assert "Ctrl+<" in shown_texts(desktop._portal_shortcut_row)


def test_native_shortcut_remains_without_portal(settings_window):
    config = Config()
    config.hotkey = "KEY_F13"
    dialog = settings_window(config, listener_state=ListenerState.AVAILABLE)

    assert dialog._hotkey_row.get_title() == "Dictation key"
    assert dialog._portal_shortcut_row is None
    assert dialog._recording_group.get_visible()
    assert not dialog._shortcut_group.get_visible()
    dialog.refresh_listener(ListenerState.WAITING)
    assert dialog._recording_group.get_visible()
    assert "Waiting" in dialog._recording_group.get_description()
    assert "different key" in dialog._recording_group.get_description()
    # Readable input may never send the key, as with only a gamepad.
    assert dialog._shortcut_group.get_visible()
    dialog.refresh_listener(ListenerState.FAILED)
    assert dialog._recording_group.get_visible()
    assert not dialog._shortcut_group.get_visible()
    assert dialog._hotkey_row.get_subtitle() == "F13"
    assert (
        dialog._recording_group.get_description()
        == "Keyboard capture stopped. Restart Quoth to reconnect."
    )
    dialog.refresh_listener(ListenerState.STOPPED)
    assert not dialog._recording_group.get_visible()
    assert dialog._shortcut_group.get_visible()
    dialog.refresh_listener(ListenerState.AVAILABLE)
    assert dialog._recording_group.get_visible()
    assert not dialog._recording_group.get_description()


def test_a_config_line_can_be_copied_whole(settings_window, monkeypatch):
    # Hyprland keeps its keys in a config file, so the line to add is what is copied.
    from gi.repository import Gtk

    from quoth import environment, shortcut_setup

    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "Hyprland")
    monkeypatch.setattr(environment, "in_flatpak", lambda: False)
    dialog = settings_window(listener_state=ListenerState.STOPPED)
    clipboard = MagicMock()
    monkeypatch.setattr(dialog, "get_clipboard", lambda: clipboard)

    conf = shortcut_setup.manual_setup().lines[1].text
    row = next(
        r
        for r in descendants(dialog._shortcut_group)
        if getattr(r, "get_subtitle", None) and r.get_subtitle() == conf
    )
    next(w for w in descendants(row) if isinstance(w, Gtk.Button)).emit("clicked")
    clipboard.set.assert_called_once_with(conf)


def test_open_settings_row_copies_the_command_first(
    settings_window, find_widget, monkeypatch
):
    from gi.repository import Adw

    from quoth import shortcut_setup

    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "COSMIC")
    failures = []
    monkeypatch.setattr(shortcut_setup, "open_keyboard_settings", failures.append)
    dialog = settings_window(Config(), listener_state=ListenerState.STOPPED)
    dialog.present()
    row = find_widget(dialog, Adw.ActionRow, shortcut_setup.OPEN_SETTINGS_LABEL)
    dialog.get_clipboard().set("something else")

    with patch.object(dialog, "show_toast") as toast:
        row.activate()
        assert clipboard_text(dialog) == shortcut_setup.TOGGLE_COMMAND
        toast.assert_called_once_with("Command copied. Paste it into the new shortcut.")
        failures[0]()
        toast.assert_called_with(shortcut_setup.KEYBOARD_SETTINGS_FAILED_MSG)
        # A launcher that fails once the window has closed shows nothing.
        dialog.set_visible(False)
        toast.reset_mock()
        failures[0]()
        toast.assert_not_called()


def test_an_open_window_shows_changes_made_elsewhere(settings_window, find_widget):
    from gi.repository import Adw

    from quoth.languages import LANGUAGES

    dialog = settings_window(listener_state=ListenerState.AVAILABLE)
    elsewhere = Config()  # the tray, the app or `gsettings`
    login = find_widget(dialog, Adw.SwitchRow, "Launch at login")
    keep_warm = find_widget(dialog, Adw.ExpanderRow, "Keep model loaded")
    unload = find_widget(dialog, Adw.SpinRow, "Unload after")
    language = find_widget(dialog, Adw.ComboRow, "Spoken language")
    elsewhere.launch_at_login = False  # the desktop declined it
    elsewhere.hotkey = "KEY_F13"  # the listener's fallback, say
    elsewhere.mode = "push-to-hold"
    elsewhere.keep_warm = False
    elsewhere.keep_warm_timeout = 600
    elsewhere.language = "de"
    assert not login.get_active()
    assert dialog._hotkey_row.get_subtitle() == "F13"
    assert dialog._mode_row.get_selected() == 1
    assert not keep_warm.get_enable_expansion()
    assert unload.get_value() == 600
    codes = [code for _, code in LANGUAGES]
    assert language.get_selected() == codes.index("de")
    assert elsewhere.mode == "push-to-hold"  # showing it wrote nothing back


def test_rows_write_their_setting(settings_window, find_widget):
    from gi.repository import Adw

    config = Config()
    dialog = settings_window(config, listener_state=ListenerState.AVAILABLE)
    find_widget(dialog, Adw.SwitchRow, "Launch at login").set_active(False)
    find_widget(dialog, Adw.ExpanderRow, "Keep model loaded").set_enable_expansion(
        False
    )
    find_widget(dialog, Adw.SpinRow, "Unload after").set_value(90)
    find_widget(dialog, Adw.SpinRow, "Recent dictations").set_value(0)
    modes = dialog._mode_row.get_model()
    assert [modes.get_string(i) for i in range(modes.get_n_items())] == [
        "Tap to start and stop",
        "Hold while you talk",
    ]
    dialog._mode_row.set_selected(1)
    with patch.object(dialog, "show_toast") as toast:
        dialog._apply_hotkey("KEY_F14")
    assert not config.launch_at_login and not config.keep_warm
    assert (config.keep_warm_timeout, config.mode) == (90, "push-to-hold")
    assert config.recent_dictations == 0
    assert dialog._hotkey_row.get_subtitle() == "F14"
    toast.assert_called_once_with("Dictation key set to F14")


def test_number_rows_span_the_schema_range(settings_window, find_widget):
    # A narrower row would show a value set elsewhere clamped, and never offer it.
    from gi.repository import Adw, Gtk

    config = Config()
    dialog = settings_window(config, listener_state=ListenerState.AVAILABLE)
    unload = find_widget(dialog, Adw.SpinRow, "Unload after").get_adjustment()
    recent = find_widget(dialog, Adw.SpinRow, "Recent dictations").get_adjustment()
    volume_row = find_widget(dialog, Adw.ActionRow, "Sound volume")
    scale = next(w for w in descendants(volume_row) if isinstance(w, Gtk.Scale))
    volume = scale.get_adjustment()
    schema = config.settings.props.settings_schema
    _, timeouts = schema.get_key("keep-warm-timeout").get_range()
    _, volumes = schema.get_key("sound-volume").get_range()
    _, kept = schema.get_key("recent-dictations").get_range()
    assert (unload.get_lower(), unload.get_upper()) == timeouts
    assert (recent.get_lower(), recent.get_upper()) == kept
    assert (volume.get_lower(), volume.get_upper()) == volumes


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("Recording sound", "sound_feedback"),
        ("Recording notification", "notification_feedback"),
    ],
)
def test_a_feedback_switch_keeps_automatic_until_flipped(
    settings_window, find_widget, title, name
):
    from gi.repository import Adw

    from quoth import presentation

    config = Config()
    dialog = settings_window(config, listener_state=ListenerState.AVAILABLE)
    row = find_widget(dialog, Adw.SwitchRow, title)
    automatic = presentation.feedback_enabled("auto")
    setattr(Config(), name, "on" if not automatic else "off")
    assert row.get_active() is not automatic
    setattr(Config(), name, "auto")
    assert row.get_active() is automatic
    assert getattr(config, name) == "auto"
    row.set_active(not automatic)
    assert getattr(config, name) == _feedback_value(not automatic)


def test_a_closed_window_stops_following_settings(settings_window):
    from quoth.hotkey_capture import hotkey_label

    config = Config()
    dialog = settings_window(config, listener_state=ListenerState.AVAILABLE)
    dialog._on_settings_close()
    dialog.destroy()
    config.hotkey = "KEY_F13"
    assert dialog._hotkey_row.get_subtitle() == hotkey_label("KEY_PAUSE")


# The expanders that list models, themes and skins: their rows count as the list row.
_LISTS = ("Model", "Overlay theme", "App skin")


@pytest.fixture
def every_group(settings_window, layer_shell, monkeypatch, tmp_path):
    """Build a window that shows every Settings group and row, natively or sandboxed."""
    from quoth import shortcut_setup, skin, theme
    from quoth.engine_section import CalibrationBridge
    from quoth.models import ModelManager
    from quoth.overlay_section import ThemeBridge
    from quoth.settings_window import UsageInfo
    from quoth.skin_section import SkinBridge

    # Both a line to copy and a settings app, so each kind of shortcut row is built.
    setup = shortcut_setup.ManualSetup(
        "Steps.",
        (shortcut_setup.ConfigLine("command", "Custom shortcut", "Note"),),
        (("true",),),
    )
    monkeypatch.setattr(shortcut_setup, "manual_setup", lambda: setup)
    monkeypatch.setattr(ModelManager, "cache_size_bytes", lambda _self: 1)
    # One model on disk, so its row has a delete button.
    monkeypatch.setattr(ModelManager, "is_downloaded", lambda _self, m: m == "base")
    themes = ThemeBridge(
        presets=theme.list_presets(),
        shelf=lambda: [],
        current=lambda: "default",
        theme_of=lambda theme_id: theme.theme_from_id(theme_id, tmp_path),
        live=lambda: theme.DEFAULT_THEME,
        load_error=lambda: None,
        apply=MagicMock(),
        import_file=MagicMock(),
    )
    skins = SkinBridge(
        presets=skin.list_presets(),
        shelf=lambda: [],
        current=lambda: "default",
        skin_of=lambda skin_id: skin.skin_from_id(skin_id, tmp_path),
        load_error=lambda: None,
        apply=MagicMock(),
        import_file=MagicMock(),
    )

    def build(**kwargs):
        window = settings_window(
            update_bridge=_update_bridge(SimpleNamespace(available="9.9.9")),
            calibration_bridge=CalibrationBridge(
                ranking=None, run=lambda: None, clear_cache=lambda: True
            ),
            theme_bridge=themes,
            usage=UsageInfo(dictations_total=3, since="March 2026"),
            skin_bridge=skins,
            **kwargs,
        )
        authored = {
            *(themes.theme_of(name).meta.description for name in themes.presets),
            *(skins.skin_of(name).meta.description for name in skins.presets),
        }
        return window, authored - {None}

    return build


@pytest.mark.parametrize(
    ("kwargs", "shortcut_groups"),
    [
        (
            {"listener_state": ListenerState.WAITING},
            ["Recording", "Dictation shortcut"],
        ),
        (
            {"portal_shortcuts": FakePortalShortcuts("ready", "Super+D")},
            ["Dictation shortcut"],
        ),
    ],
    ids=["native", "portal"],
)
def test_tooltips_cover_whole_groups_in_one_short_form(
    every_group, kwargs, shortcut_groups
):
    # A tooltip shows on hover only, so a group is uniform and each one stays short.
    from gi.repository import Adw, Gtk

    window, authored = every_group(**kwargs)
    # Another model downloading, so its row has a stop button.
    window._engine_section.set_download_active("small")
    groups = [w for w in descendants(window) if isinstance(w, Adw.PreferencesGroup)]
    # Every titled group this setup can show is built, so none escapes the checks.
    assert [g.get_title() for g in groups if g.get_title()] == [
        *shortcut_groups,
        *("Transcription", "Audio", "Overlay", "Cues", "Hardware acceleration"),
        *("Memory", "Appearance", "General", "Usage"),
    ]
    for group in groups:
        # The group's rows and those an expander nests, except a list's; an
        # expander's header row is the expander itself.
        rows = []
        for row in descendants(group):
            box = row.get_parent()
            if isinstance(row, Adw.PreferencesRow) and isinstance(box, Gtk.ListBox):
                owner = box.get_ancestor(Adw.ExpanderRow)
                if owner is None or (
                    box.has_css_class("nested") and owner.get_title() not in _LISTS
                ):
                    rows.append(row)
        helped = [(row.get_title(), bool(row.get_tooltip_text())) for row in rows]
        assert len({has for _, has in helped}) <= 1, (group.get_title(), helped)

        for widget in descendants(group):
            tip = widget.get_tooltip_text()
            if not tip:
                continue
            # A theme or skin row leads with its author's description, kept as written.
            first, _, rest = tip.partition("\n")
            if first in authored:
                tip = rest
            if tip:
                assert len(tip) <= 75, tip
                assert "\n" not in tip and not tip.endswith("."), tip
                assert not tip.startswith(("Turn off", "Turn on")), tip

    # Icon-only buttons name their action; of the labelled ones only these carry
    # help of their own, and the rest show their row's. A spin button's +/- are
    # GTK's own, and a button with a custom child, the About footer, is named by it.
    buttons = [
        w
        for group in groups
        for w in descendants(group)
        if isinstance(w, Gtk.Button)
        and (w.get_label() or w.get_icon_name())
        and w.get_ancestor(Gtk.SpinButton) is None
    ]
    for icon_only in (b for b in buttons if not b.get_label()):
        assert icon_only.get_tooltip_text(), icon_only.get_icon_name()
    explained = {
        b.get_label() for b in buttons if b.get_label() and b.get_tooltip_text()
    }
    # A labelled button that gains its own tooltip is added here on purpose.
    assert explained == {"Import…", "Check now", "View release"}


def test_unload_after_shows_its_own_help_not_its_expanders(
    settings_window, find_widget
):
    # GTK shows the nearest tooltip up the widget tree, so a nested row needs its own.
    from gi.repository import Adw

    dialog = settings_window()
    expander = find_widget(dialog, Adw.ExpanderRow, "Keep model loaded")
    row = find_widget(dialog, Adw.SpinRow, "Unload after")
    assert row.get_ancestor(Adw.ExpanderRow) is expander
    assert row.get_tooltip_text() == "The timer restarts after every dictation"
    assert expander.get_tooltip_text() != row.get_tooltip_text()


def test_expander_rows_are_named_by_their_titles_not_their_tooltips(every_group):
    # GTK names a widget with nothing else to name it by its tooltip.
    from gi.repository import Adw, Gtk

    window, _authored = every_group(listener_state=ListenerState.AVAILABLE)
    label = Gtk.AccessibleProperty.LABEL
    expanders = {
        w.get_title(): w for w in descendants(window) if isinstance(w, Adw.ExpanderRow)
    }
    assert set(expanders) == {"Model", "Overlay theme", "App skin", "Keep model loaded"}
    for title, expander in expanders.items():
        assert accessible_mismatch(expander, label, title) is None
    keep = expanders["Keep model loaded"]
    switch = next(w for w in descendants(keep) if isinstance(w, Gtk.Switch))
    relation = Gtk.AccessibleRelation.LABELLED_BY
    assert accessible_mismatch(switch, relation, keep) is None


def test_hyprland_portal_lines_show_while_the_shortcut_needs_its_key(
    settings_window, monkeypatch
):
    # The view builds every line once and shows the ones the status calls for.
    from quoth import shortcut_setup

    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "Hyprland")
    portal = FakePortalShortcuts()
    portal.version = 1
    dialog = settings_window(Config(), portal_shortcuts=portal)
    for status in ("needs-key", "unavailable"):
        portal.change(status)
        shown = [line for line, row in dialog._line_rows.items() if row.get_visible()]
        assert shown == list(shortcut_setup.portal_presentation(portal).lines) != []


@pytest.fixture
def open_dictionary(settings_window, find_widget):
    from gi.repository import Adw

    def open_page(config=None, *, search=True):
        window = settings_window(config)
        window.set_search_enabled(search)
        window.present()
        row = find_widget(window, Adw.ActionRow, "Custom dictionary")
        row.activate()
        page = find_widget(window, Adw.NavigationPage, row.get_title())
        assert page is not None
        wait_until(lambda: page.get_mapped())
        return window, page, row

    return open_page


def _entry_row(page, title: str):
    from gi.repository import Adw

    row = next(
        (
            w
            for w in descendants(page)
            if isinstance(w, Adw.EntryRow) and w.get_title() == title
        ),
        None,
    )
    assert row is not None, f"no EntryRow titled {title!r}"
    return row


def _group(page, title: str):
    from gi.repository import Adw

    group = next(
        (
            w
            for w in descendants(page)
            if isinstance(w, Adw.PreferencesGroup) and w.get_title() == title
        ),
        None,
    )
    assert group is not None, f"no PreferencesGroup titled {title!r}"
    return group


def _saved_rows(page):
    from gi.repository import Adw

    return [
        w
        for w in descendants(_group(page, "Saved terms"))
        if isinstance(w, Adw.ActionRow)
    ]


def _icon_button(row, icon: str):
    from gi.repository import Gtk

    return next(
        w
        for w in descendants(row)
        if isinstance(w, Gtk.Button) and w.get_icon_name() == icon
    )


def _banner(page, prefix: str):
    from gi.repository import Adw

    return next(
        w
        for w in descendants(page)
        if isinstance(w, Adw.Banner) and w.get_title().startswith(prefix)
    )


def _list_view(page):
    from gi.repository import Gtk

    return next(w for w in descendants(page) if isinstance(w, Gtk.TextView))


def _hint_meter(page):
    from gi.repository import Gtk

    return next(w for w in descendants(page) if isinstance(w, Gtk.ProgressBar))


def _primary_text(display) -> str | None:
    result = []
    display.get_primary_clipboard().read_text_async(
        None, lambda clip, res: result.append(clip.read_text_finish(res))
    )
    wait_until(lambda: result)
    return result[0]


def _dictionary_key(page, key, modifiers=0):
    from gi.repository import Gtk

    keys = next(
        c for c in page.observe_controllers() if isinstance(c, Gtk.EventControllerKey)
    )
    return keys.emit("key-pressed", key, 0, modifiers)


def test_dictionary_summary_and_translation_follow_external_writes(open_dictionary):
    _, page, row = open_dictionary()
    elsewhere = Config()
    translate_banner = _banner(page, "Dictionary hints and replacements pause")
    assert row.get_subtitle() == "No entries"
    elsewhere.custom_dictionary = [("A", "")]
    assert row.get_subtitle() == "1 entry"
    elsewhere.custom_dictionary = [("B", ""), ("C", "See")]
    assert row.get_subtitle() == "2 entries"
    assert [r.get_title() for r in _saved_rows(page)] == ["B", "C"]
    elsewhere.translate = True
    assert row.get_subtitle() == "2 entries, paused while translating"
    assert translate_banner.get_revealed()
    elsewhere.custom_dictionary = []
    assert row.get_subtitle() == "No entries"
    elsewhere.translate = False
    assert not translate_banner.get_revealed()


@pytest.mark.parametrize("search", [False, True])
@pytest.mark.parametrize("close_window", [False, True], ids=["back", "close"])
def test_search_resumes_its_prior_state_when_leaving_the_dictionary(
    open_dictionary, search, close_window
):
    window, page, _ = open_dictionary(search=search)
    assert not window.get_search_enabled()
    if close_window:
        window.close()
    else:
        assert window.pop_subpage()
    wait_until(lambda: not page.get_mapped())
    assert window.get_search_enabled() is search
    Config().custom_dictionary = [("Private", "")]
    assert not _saved_rows(page)


@pytest.mark.parametrize(
    ("spelling", "alias"), [("AT&T", ""), ("C++", "see plus"), ("<b>test</b>", "<tag>")]
)
def test_enter_saves_literal_text_and_returns_focus_to_the_private_spelling_field(
    open_dictionary, spelling, alias, caplog
):
    from gi.repository import Gtk

    from quoth.dictionary import MAX_FIELD_LENGTH

    window, page, _ = open_dictionary()
    spelling_row = _entry_row(page, "New term")
    alias_row = _entry_row(page, "Heard as (optional)")
    add_button = button(page, "Add")
    hints = Gtk.InputHints.PRIVATE | Gtk.InputHints.NO_SPELLCHECK
    for field in (spelling_row, alias_row):
        assert field.get_input_hints() & hints == hints
        assert field.get_delegate().get_max_length() == MAX_FIELD_LENGTH
    spelling_row.set_text(spelling)
    alias_row.set_text(alias)
    assert add_button.is_sensitive()
    alias_row.grab_focus_without_selecting()
    (alias_row if alias else spelling_row).get_delegate().emit("activate")
    assert Config().custom_dictionary == [(spelling, alias)]
    [row] = _saved_rows(page)
    assert row.get_use_markup() is False
    assert spelling in shown_texts(row)
    if alias:
        assert f"Heard as: {alias}" in shown_texts(row)
    assert not spelling_row.get_text() and not alias_row.get_text()
    assert not add_button.is_sensitive()
    wait_until(lambda: window.get_focus() == spelling_row.get_delegate())
    assert spelling not in caplog.text


@pytest.mark.parametrize(
    ("spelling", "alias", "error"),
    [
        (" ", "", "A preferred spelling is required"),
        ("PRIVATE", "", "Duplicate hint-only entry"),
        ("New", "Private", "Alias conflicts with a preferred spelling"),
        ("private\u200b", "", "Dictionary fields contain a prohibited character"),
    ],
)
def test_invalid_add_explains_the_rule_inline_and_preserves_storage(
    open_dictionary, spelling, alias, error
):
    config = Config()
    saved = [("Private", "")]
    config.custom_dictionary = saved
    _, page, _ = open_dictionary(config)
    spelling_row = _entry_row(page, "New term")
    alias_row = _entry_row(page, "Heard as (optional)")
    spelling_row.set_text(spelling)
    alias_row.set_text(alias)
    spelling_row.emit("entry-activated")
    assert error in shown_texts(page)
    assert config.custom_dictionary == saved


def test_full_dictionary_allows_edits_and_frees_space_on_removal(open_dictionary):
    from gi.repository import Gtk

    from quoth.dictionary import MAX_ENTRIES

    config = Config()
    saved = [(str(n), "") for n in range(MAX_ENTRIES)]
    config.custom_dictionary = saved
    window, page, _ = open_dictionary(config)
    spelling_row = _entry_row(page, "New term")
    add_button = button(page, "Add")
    assert f"All {MAX_ENTRIES} entries are in use." in shown_texts(page)
    spelling_row.set_text("Another")
    assert not add_button.is_sensitive()
    spelling_row.emit("entry-activated")
    assert "Too many dictionary entries" in shown_texts(page)
    assert config.custom_dictionary == saved

    _saved_rows(page)[0].activate()
    assert button(page, "Save").is_sensitive()
    button(page, "Cancel").emit("clicked")

    remove = _icon_button(_saved_rows(page)[0], "user-trash-symbolic")
    assert accessible_mismatch(remove, Gtk.AccessibleProperty.LABEL, "Remove 0") is None
    assert remove.get_cursor().get_name() == "pointer"
    remove.emit("clicked")
    assert config.custom_dictionary == saved[1:]
    spelling_row.set_text("Another")
    assert add_button.is_sensitive()
    undo_button = button(window, "Undo")
    assert undo_button is not None
    undo_button.emit("clicked")
    assert config.custom_dictionary == saved


def test_edit_validates_both_fields_and_keeps_other_writers_changes(open_dictionary):
    from gi.repository import Gtk

    config = Config()
    saved = [("Alpha", "aleph"), ("Beta", "")]
    config.custom_dictionary = saved
    _, page, _ = open_dictionary(config)
    edit = _icon_button(_saved_rows(page)[0], "document-edit-symbolic")
    assert (
        accessible_mismatch(
            edit, Gtk.AccessibleProperty.LABEL, "Edit Alpha (heard as aleph)"
        )
        is None
    )
    edit.emit("clicked")
    spelling_row = _entry_row(page, "Preferred spelling")
    alias_row = _entry_row(page, "Heard as (optional)")
    assert (spelling_row.get_text(), alias_row.get_text()) == saved[0]
    alias_row.set_text("Beta")
    button(page, "Save").emit("clicked")
    assert "Alias conflicts with a preferred spelling" in shown_texts(page)
    assert config.custom_dictionary == saved
    spelling_row.set_text("Gamma")
    alias_row.set_text("gama")
    Config().custom_dictionary = [*saved, ("Other", "")]
    assert "Dictionary changed. Review your edit." in shown_texts(page)
    button(page, "Save").emit("clicked")
    assert config.custom_dictionary == [("Gamma", "gama"), ("Beta", ""), ("Other", "")]


def test_edit_never_overwrites_an_entry_replaced_elsewhere(open_dictionary):
    _, page, _ = open_dictionary()
    config = Config()
    config.custom_dictionary = [("Go", "")]
    _saved_rows(page)[0].activate()
    spelling_row = _entry_row(page, "Preferred spelling")
    spelling_row.set_text("Golang")
    config.custom_dictionary = [("Rust", "")]
    spelling_row.emit("entry-activated")
    assert config.custom_dictionary == [("Rust", "")]
    assert spelling_row.get_text() == "Golang"
    assert "This entry changed. Cancel to review the saved terms." in shown_texts(page)


def test_clear_all_requires_plain_text_destructive_confirmation(open_dictionary):
    from gi.repository import Adw

    window, page, _ = open_dictionary()
    config = Config()
    saved_group = _group(page, "Saved terms")
    assert not saved_group.get_visible()
    config.custom_dictionary = [("<b>Private</b>", "")]
    spelling_row = _entry_row(page, "New term")
    alias_row = _entry_row(page, "Heard as (optional)")
    spelling_row.set_text("Unsaved draft")
    alias_row.set_text("un saved")
    for response in ("cancel", "clear"):
        button(page, "Clear all").emit("clicked")
        dialog = window.get_visible_dialog()
        assert isinstance(dialog, Adw.AlertDialog)
        assert dialog.get_heading() == "Clear the dictionary?"
        assert dialog.get_body() == "Remove all saved entries from this device?"
        assert not dialog.get_body_use_markup() and not dialog.get_heading_use_markup()
        assert (
            dialog.get_response_appearance("clear")
            == Adw.ResponseAppearance.DESTRUCTIVE
        )
        assert config.custom_dictionary
        button(dialog, response.capitalize()).emit("clicked")
    assert config.custom_dictionary == []
    assert not saved_group.get_visible()
    assert (spelling_row.get_text(), alias_row.get_text()) == (
        "Unsaved draft",
        "un saved",
    )

    # Clearing while editing a saved row leaves edit mode without leaving the
    # deleted entry's text sitting in the Add form.
    spelling_row.set_text("")
    alias_row.set_text("")
    config.custom_dictionary = [("Removed", "rem")]
    _saved_rows(page)[0].activate()
    button(page, "Clear all").emit("clicked")
    button(window.get_visible_dialog(), "Clear").emit("clicked")
    assert config.custom_dictionary == []
    assert (
        _entry_row(page, "New term").get_text(),
        alias_row.get_text(),
    ) == ("", "")


def test_external_invalid_rows_survive_until_repair_is_confirmed(open_dictionary):
    from gi.repository import GLib

    config = Config()
    config.custom_dictionary = [("Valid", "")]
    window, page, row = open_dictionary(config)
    # Enter edit mode through the row before an external writer injects bad data.
    _saved_rows(page)[0].activate()
    spelling_row = _entry_row(page, "Preferred spelling")
    alias_row = _entry_row(page, "Heard as (optional)")
    spelling_row.set_text("Updated")
    alias_row.set_text("up dated")

    raw = [("Valid", ""), ("private", "PRIVATE")]
    config.settings.set_value("custom-dictionary", GLib.Variant("a(ss)", raw))
    repair_banner = _banner(page, "Unusable entries:")
    assert row.get_subtitle() == "Dictionary needs review"
    assert repair_banner.get_revealed()
    assert not spelling_row.is_sensitive()
    assert config.custom_dictionary == raw

    repair_banner.emit("button-clicked")
    dialog = window.get_visible_dialog()
    assert dialog.get_heading() == "Remove unusable entries?"
    assert (
        dialog.get_body() == "Unusable entries to remove: 1. Valid entries to keep: 1."
    )
    assert "private" not in dialog.get_body()
    button(dialog, "Remove").emit("clicked")
    assert config.custom_dictionary == raw[:1]
    assert spelling_row.is_sensitive()
    assert not repair_banner.get_revealed()
    assert (spelling_row.get_text(), alias_row.get_text()) == ("Updated", "up dated")
    button(page, "Save").emit("clicked")
    assert config.custom_dictionary == [("Updated", "up dated")]


def test_lockdown_disables_every_write_including_a_pending_clear(
    open_dictionary, monkeypatch
):
    from gi.repository import Gtk

    config = Config()
    locked: set[str] = set()
    monkeypatch.setattr(config.settings, "is_writable", lambda key: key not in locked)
    config.custom_dictionary = [("One", ""), ("Spare", "")]
    window, page, _ = open_dictionary(config)
    _icon_button(_saved_rows(page)[1], "user-trash-symbolic").emit("clicked")
    assert button(window, "Undo") is not None

    spelling_row = _entry_row(page, "New term")
    alias_row = _entry_row(page, "Heard as (optional)")
    spelling_row.set_text("Two")
    button(page, "Clear all").emit("clicked")
    locked.add("custom-dictionary")
    config.settings.emit("writable-changed::custom-dictionary", "custom-dictionary")
    assert _banner(page, "Your settings administrator has locked").get_revealed()
    wait_until(lambda: button(window, "Undo") is None)

    controls = [
        button(page, "Add"),
        button(page, "Clear all"),
        spelling_row,
        alias_row,
        *_saved_rows(page),
        *(
            w
            for w in descendants(_group(page, "Saved terms"))
            if isinstance(w, Gtk.Button)
        ),
    ]
    assert all(not w.is_sensitive() for w in controls)
    button(window.get_visible_dialog(), "Clear").emit("clicked")
    spelling_row.emit("entry-activated")
    assert config.custom_dictionary == [("One", "")]

    locked.clear()
    config.settings.emit("writable-changed::custom-dictionary", "custom-dictionary")
    assert (
        button(page, "Add").is_sensitive() and button(page, "Clear all").is_sensitive()
    )


def test_dictionary_count_is_live_before_the_first_visit(settings_window, find_widget):
    from gi.repository import Adw

    window = settings_window()
    Config().custom_dictionary = [("Local", "")]
    row = find_widget(window, Adw.ActionRow, "Custom dictionary")
    assert row.get_subtitle() == "1 entry"


def test_list_previews_external_duplicates_and_commits_whole_terms_on_ctrl_enter(
    open_dictionary,
):
    from gi.repository import Gdk, Gtk

    config = Config()
    window, page, _ = open_dictionary(config)
    button(page, "Add a list…").emit("clicked")
    list_view = _list_view(page)
    assert list_view.get_input_hints() & Gtk.InputHints.PRIVATE
    assert not list_view.get_accepts_tab()
    assert not any("new term" in text for text in shown_texts(page))

    list_view.get_buffer().set_text("First\nFIRST\nSecond\nThird")
    assert "3 new terms, 1 already saved or repeated" in shown_texts(page)
    assert config.custom_dictionary == []
    Config().custom_dictionary = [("Third", "3rd")]
    assert "2 new terms, 2 already saved or repeated" in shown_texts(page)
    assert "Dictionary changed. Review your edit." in shown_texts(page)

    assert _dictionary_key(page, Gdk.KEY_Return, Gdk.ModifierType.CONTROL_MASK)
    assert config.custom_dictionary == [("Third", "3rd"), ("First", ""), ("Second", "")]
    assert _group(page, "Add term").get_visible()
    assert not _group(page, "Add a list").get_visible()
    assert "2 terms added" in shown_texts(window)


def test_bulk_list_errors_stay_visible_and_keep_the_draft(open_dictionary, monkeypatch):
    config = Config()
    _, page, _ = open_dictionary(config)
    button(page, "Add a list…").emit("clicked")
    list_view = _list_view(page)
    list_view.get_buffer().set_text("Valkey\nWayland")
    monkeypatch.setattr(config.settings, "set_value", lambda _key, _value: False)
    button(page, "Add terms").emit("clicked")
    assert config.custom_dictionary == []
    assert "Couldn't save the dictionary. Try again." in shown_texts(page)
    buf = list_view.get_buffer()
    assert buf.get_text(*buf.get_bounds(), False) == "Valkey\nWayland"


def test_escape_discards_only_the_open_editor_or_list(open_dictionary):
    from gi.repository import Gdk

    window, page, _ = open_dictionary()
    config = Config()
    config.custom_dictionary = [("First", "")]
    _saved_rows(page)[0].activate()
    _entry_row(page, "Preferred spelling").set_text("Draft edit")
    assert _dictionary_key(page, Gdk.KEY_Escape)
    assert not button(page, "Cancel").get_visible()

    spelling_row = _entry_row(page, "New term")
    spelling_row.set_text("Draft addition")
    button(page, "Add a list…").emit("clicked")
    _list_view(page).get_buffer().set_text("Valid\nsecret\u200b")
    assert not button(page, "Add terms").is_sensitive()
    visible_text = "\n".join(shown_texts(page))
    assert "prohibited character" in visible_text
    assert "secret" not in visible_text
    assert _dictionary_key(page, Gdk.KEY_Escape)
    assert not window.get_search_enabled()
    assert spelling_row.get_text() == "Draft addition"
    assert config.custom_dictionary == [("First", "")]


def test_hint_space_marks_skipped_terms_and_warns_for_short_identifiers(
    open_dictionary,
):
    from gi.repository import Gtk

    _, page, _ = open_dictionary()
    config = Config()
    meter = _hint_meter(page)
    config.custom_dictionary = [("Valkey", "Vak-Key")]
    assert not meter.get_mapped()

    config.custom_dictionary = [
        ("é" * 80, ""),
        ("é" * 32, "alias"),
        ("é" * 32, "another"),
        ("x" * 32, ""),
        ("short", ""),
    ]
    assert meter.get_mapped()
    assert meter.get_fraction() == pytest.approx(43 / 48)
    assert (
        "Almost full. Earlier terms take priority as recognition hints."
        in shown_texts(page)
    )
    rows = _saved_rows(page)
    subtitles = [r.get_subtitle() for r in rows]
    assert "Alias only" in subtitles[1] and "Alias only" in subtitles[2]
    assert "Beyond hint limit" in subtitles[3]
    assert "limit" not in subtitles[4]
    assert (
        accessible_mismatch(
            _icon_button(rows[1], "document-edit-symbolic"),
            Gtk.AccessibleProperty.LABEL,
            f"Edit {'é' * 32} (heard as alias)",
        )
        is None
    )
    assert (
        accessible_mismatch(
            _icon_button(rows[2], "document-edit-symbolic"),
            Gtk.AccessibleProperty.LABEL,
            f"Edit {'é' * 32} (heard as another)",
        )
        is None
    )

    # Short identifiers split across letter/digit/comma tokens exceed Whisper's
    # 48-token cap well before 192 UTF-8 bytes.
    config.custom_dictionary = [(f"{chr(65 + i)}1", "") for i in range(25)]
    assert meter.get_mapped()
    assert any("Beyond hint limit" in r.get_subtitle() for r in _saved_rows(page))


def _confirm_dialog(window, label: str):
    from gi.repository import Gtk

    dialog = window.get_visible_dialog()
    assert dialog is not None
    wait_until(dialog.get_mapped)
    # Two frames advance libadwaita 1.5's opening spring past 0 so close completes.
    Gtk.test_widget_wait_for_draw(dialog)
    Gtk.test_widget_wait_for_draw(dialog)
    button(dialog, label).emit("clicked")
    wait_until(lambda: window.get_visible_dialog() is None)


def test_row_edit_preserves_add_and_list_drafts_and_guards_dirty_switches(
    open_dictionary,
):
    from gi.repository import Adw

    window, page, _ = open_dictionary()
    config = Config()
    config.custom_dictionary = [("First", "furst"), ("Second", "sekond")]

    # Add draft survives switching to row edit and leaving via Cancel.
    spelling_row = _entry_row(page, "New term")
    alias_row = _entry_row(page, "Heard as (optional)")
    spelling_row.set_text("Pending")
    alias_row.set_text("pen ding")
    _saved_rows(page)[0].activate()
    assert (
        _entry_row(page, "Preferred spelling").get_text(),
        alias_row.get_text(),
    ) == ("First", "furst")
    button(page, "Cancel").emit("clicked")
    assert (_entry_row(page, "New term").get_text(), alias_row.get_text()) == (
        "Pending",
        "pen ding",
    )

    # A local removal does not flash an external-change warning over an unsaved draft.
    _icon_button(_saved_rows(page)[1], "user-trash-symbolic").emit("clicked")
    assert "Dictionary changed. Review your edit." not in shown_texts(page)
    button(window, "Undo").emit("clicked")
    assert config.custom_dictionary == [("First", "furst"), ("Second", "sekond")]

    # A dirty edit prompts before switching rows; a clean edit switches immediately.
    _saved_rows(page)[0].activate()
    _entry_row(page, "Preferred spelling").set_text("First edited")
    _saved_rows(page)[1].activate()
    dialog = window.get_visible_dialog()
    assert isinstance(dialog, Adw.AlertDialog)
    assert dialog.get_heading() == "Discard changes?"
    assert dialog.get_body() == "Switching to another term discards your unsaved edit."
    assert (
        dialog.get_response_appearance("discard") == Adw.ResponseAppearance.DESTRUCTIVE
    )
    _confirm_dialog(window, "Cancel")
    assert _entry_row(page, "Preferred spelling").get_text() == "First edited"
    # If the target disappears while the Discard prompt is open, keep the draft.
    _saved_rows(page)[1].activate()
    config.custom_dictionary = [("First", "furst")]
    _confirm_dialog(window, "Discard")
    assert _entry_row(page, "Preferred spelling").get_text() == "First edited"
    assert "Dictionary changed. Review your edit." in shown_texts(page)
    config.custom_dictionary = [("First", "furst"), ("Second", "sekond")]
    _saved_rows(page)[1].activate()
    _confirm_dialog(window, "Discard")
    assert _entry_row(page, "Preferred spelling").get_text() == "Second"
    _saved_rows(page)[0].activate()
    assert window.get_visible_dialog() is None
    assert _entry_row(page, "Preferred spelling").get_text() == "First"
    button(page, "Cancel").emit("clicked")

    # Bulk list draft survives jumping into row edit and cancelling back out.
    list_group = _group(page, "Add a list")
    button(page, "Add a list…").emit("clicked")
    _list_view(page).get_buffer().set_text("QueuedA\nQueuedB")
    _saved_rows(page)[0].activate()
    button(page, "Cancel").emit("clicked")
    button(page, "Add a list…").emit("clicked")
    buf = _list_view(page).get_buffer()
    assert buf.get_text(*buf.get_bounds(), False) == "QueuedA\nQueuedB"
    button(list_group, "Cancel").emit("clicked")
    assert not list_group.get_visible()


def test_removing_an_edited_row_asks_before_discarding_dirty_changes(open_dictionary):
    from gi.repository import Adw

    window, page, _ = open_dictionary()
    config = Config()
    config.custom_dictionary = [("First", "furst")]

    _saved_rows(page)[0].activate()
    _entry_row(page, "Preferred spelling").set_text("Revised")
    _icon_button(_saved_rows(page)[0], "user-trash-symbolic").emit("clicked")
    dialog = window.get_visible_dialog()
    assert isinstance(dialog, Adw.AlertDialog)
    assert dialog.get_heading() == "Discard changes?"
    assert dialog.get_body() == "Removing this term discards your unsaved edit."
    assert (
        dialog.get_response_appearance("remove") == Adw.ResponseAppearance.DESTRUCTIVE
    )
    _confirm_dialog(window, "Cancel")
    assert config.custom_dictionary == [("First", "furst")]
    assert _entry_row(page, "Preferred spelling").get_text() == "Revised"

    _icon_button(_saved_rows(page)[0], "user-trash-symbolic").emit("clicked")
    _confirm_dialog(window, "Remove")
    assert config.custom_dictionary == []
    assert _entry_row(page, "New term").get_text() == ""
    button(window, "Undo").emit("clicked")
    assert config.custom_dictionary == [("First", "furst")]


def test_editing_and_tabbing_populated_fields_never_touches_primary(open_dictionary):
    from gi.repository import Gdk, Gtk

    window, page, _ = open_dictionary()
    config = Config()
    config.custom_dictionary = [("First", "furst")]
    alias_row = _entry_row(page, "Heard as (optional)")

    display = Gdk.Display.get_default()
    primary = display.get_primary_clipboard()
    primary_changes: list[bool] = []
    handler = primary.connect("changed", lambda _c: primary_changes.append(True))
    primary.set("existing selection")
    wait_until(lambda: _primary_text(display) == "existing selection")
    primary_changes.clear()
    try:
        _icon_button(_saved_rows(page)[0], "document-edit-symbolic").emit("clicked")
        edit_spelling = _entry_row(page, "Preferred spelling")
        assert edit_spelling.get_delegate().is_focus()
        assert not edit_spelling.get_delegate().get_selection_bounds()

        window.child_focus(Gtk.DirectionType.TAB_FORWARD)
        wait_until(lambda: window.get_focus() is alias_row.get_delegate())
        assert not alias_row.get_delegate().get_selection_bounds()

        window.child_focus(Gtk.DirectionType.TAB_BACKWARD)
        wait_until(lambda: window.get_focus() is edit_spelling.get_delegate())
        assert not edit_spelling.get_delegate().get_selection_bounds()

        assert primary_changes == []
        assert _primary_text(display) == "existing selection"
    finally:
        primary.disconnect(handler)


def test_keyboard_focus_survives_external_updates_and_last_row_removal(open_dictionary):
    from gi.repository import GLib

    window, page, _ = open_dictionary()
    config = Config()
    config.custom_dictionary = [("First", "")]

    remove_first = _icon_button(_saved_rows(page)[0], "user-trash-symbolic")
    remove_first.grab_focus()
    assert window.get_focus() is remove_first
    config.custom_dictionary = [("First", ""), ("Second", "")]
    assert window.get_focus() is _icon_button(
        _saved_rows(page)[0], "user-trash-symbolic"
    )

    # Removing the focused row moves focus to the next row's Remove button.
    _icon_button(_saved_rows(page)[0], "user-trash-symbolic").emit("clicked")
    assert window.get_focus() is _icon_button(
        _saved_rows(page)[0], "user-trash-symbolic"
    )
    assert button(window, "Undo") is not None

    # An external invalid row dismisses any pending Undo toast.
    config.settings.set_value(
        "custom-dictionary",
        GLib.Variant("a(ss)", [("Second", ""), ("bad", "BAD")]),
    )
    wait_until(lambda: button(window, "Undo") is None)

    # Removing the last row in single-term mode returns focus to New term.
    config.custom_dictionary = [("Only", "")]
    remove_only = _icon_button(_saved_rows(page)[0], "user-trash-symbolic")
    remove_only.grab_focus()
    remove_only.emit("clicked")
    assert config.custom_dictionary == []
    assert _entry_row(page, "New term").get_delegate().is_focus()

    # Removing the last row while the bulk list is open focuses the list view.
    config.custom_dictionary = [("Last", "")]
    button(page, "Add a list…").emit("clicked")
    list_view = _list_view(page)
    list_view.get_buffer().set_text("Keep me")
    remove_last = _icon_button(_saved_rows(page)[0], "user-trash-symbolic")
    remove_last.grab_focus()
    remove_last.emit("clicked")
    assert config.custom_dictionary == []
    assert window.get_focus() is list_view
    buf = list_view.get_buffer()
    assert buf.get_text(*buf.get_bounds(), False) == "Keep me"
