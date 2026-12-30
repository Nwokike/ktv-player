"""Tests for player control configuration."""

from unittest import mock

import flet as ft

from components.player.controls import build_player_controls


def _player(**attrs):
    player = mock.MagicMock()
    player.speed_text = mock.MagicMock()
    player.show_favorite_button = True
    for k, v in attrs.items():
        setattr(player, k, v)
    return player


def _fresh_controls(player):
    controls = build_player_controls(player)
    assert len(player._control_variants) == 2
    return controls


def _fav_buttons(bar):
    return [
        c
        for c in (bar or [])
        if getattr(c, "tooltip", None) in ("Add to Favorites", "Remove from Favorites")
    ]


def _camera_buttons(bar):
    return [c for c in (bar or []) if getattr(c, "tooltip", None) == "Take Snapshot"]


def _settings_buttons(bar):
    return [
        c
        for c in (bar or [])
        if getattr(c, "tooltip", None) == "Player & Snapshot Settings"
    ]


def _walk_controls(item, seen=None):
    if seen is None:
        seen = set()
    if item is None or id(item) in seen:
        return []
    seen.add(id(item))
    found = []
    if isinstance(item, ft.BaseControl):
        found.append(item)
    for attr in ("content", "controls"):
        child = getattr(item, attr, None)
        if isinstance(child, (list, tuple)):
            for entry in child:
                found.extend(_walk_controls(entry, seen))
        else:
            found.extend(_walk_controls(child, seen))
    return found


def _bar_control_ids(player, *, desktop: bool) -> set[int]:
    variant = next(v for v in player._control_variants if v["desktop"] is desktop)
    ids = set()
    for item in [
        *variant["bar"].top_button_bar,
        *variant["bar"].bottom_button_bar,
    ]:
        ids.update(c._i for c in _walk_controls(item))
    return ids


def test_player_controls_returns_adaptive_controls():
    """build_player_controls should return an AdaptiveVideoControls instance."""
    import flet_video as fv

    player = _player()
    controls = _fresh_controls(player)
    assert isinstance(controls, fv.AdaptiveVideoControls)


def test_mobile_and_desktop_variants_use_distinct_control_instances():
    """Never share Flet controls between adaptive variants.

    Flet Dart creates separate Control objects with the same id for each
    occurrence and keeps only the last in controlsIndex; shared controls make
    Android patch the hidden desktop instance instead of the visible mobile
    one (quality chips never repaint).
    """
    player = _player()
    _fresh_controls(player)
    material_ids = _bar_control_ids(player, desktop=False)
    desktop_ids = _bar_control_ids(player, desktop=True)
    assert material_ids
    assert desktop_ids
    assert material_ids.isdisjoint(desktop_ids)


def test_fav_camera_and_settings_buttons_are_in_top_bar():
    import flet_video as fv

    player = _player(show_favorite_button=True)
    controls = _fresh_controls(player)
    assert isinstance(controls, fv.AdaptiveVideoControls)
    for bar in (controls.material, controls.material_desktop):
        top = bar.top_button_bar
        fav = _fav_buttons(top)
        camera = _camera_buttons(top)
        settings = _settings_buttons(top)
        assert fav and camera and settings
        assert top.index(fav[0]) < top.index(camera[0]) < top.index(settings[0])
        assert not _fav_buttons(bar.bottom_button_bar)
        assert not _camera_buttons(bar.bottom_button_bar)
        assert not _settings_buttons(bar.bottom_button_bar)


def test_fav_button_hidden_when_show_favorite_false():
    """Deep-link plays must not show the in-player favorite star."""
    import flet_video as fv

    player = _player(show_favorite_button=False)
    controls = _fresh_controls(player)
    assert isinstance(controls, fv.AdaptiveVideoControls)
    for bar in (controls.material, controls.material_desktop):
        assert not _fav_buttons(bar.top_button_bar)
        assert not _fav_buttons(bar.bottom_button_bar)
        assert _camera_buttons(bar.top_button_bar)
        assert _settings_buttons(bar.top_button_bar)
        assert not _camera_buttons(bar.bottom_button_bar)
        assert not _settings_buttons(bar.bottom_button_bar)


def test_title_is_bounded_and_ellipsized():
    player = _player()
    player._title_slot_width = mock.Mock(return_value=123.0)
    controls = _fresh_controls(player)
    for variant in player._control_variants:
        title = variant["title_text"]
        slot = variant["title_slot"]
        assert title.max_lines == 1
        assert title.overflow == ft.TextOverflow.ELLIPSIS
        assert slot.width == 123.0
        assert slot.clip_behavior == ft.ClipBehavior.HARD_EDGE
        assert slot.content.controls[0] is title
        bar = controls.material_desktop if variant["desktop"] else controls.material
        assert slot in bar.top_button_bar


def test_bottom_bar_keeps_transport_and_fullscreen_buttons():
    import flet_video as fv

    player = _player(show_favorite_button=True)
    controls = _fresh_controls(player)
    for variant in player._control_variants:
        bar = (
            controls.material_desktop.bottom_button_bar
            if variant["desktop"]
            else controls.material.bottom_button_bar
        )
        assert any(isinstance(c, fv.VideoFullscreenButton) for c in bar)
        assert variant["quality_btn"] in bar
        assert variant["audio_btn"] in bar
        assert variant["speed_container"] in bar
        assert not _settings_buttons(bar)


def test_desktop_controls_have_no_skip_buttons():
    """Desktop controls should NOT have skip buttons (single-item playlist)."""
    import flet_video as fv

    player = _player()
    controls = _fresh_controls(player)
    desktop = controls.material_desktop
    assert isinstance(desktop, fv.MaterialDesktopVideoControls)
    if desktop.primary_button_bar:
        for btn in desktop.primary_button_bar:
            assert not isinstance(
                btn, (fv.VideoSkipPreviousButton, fv.VideoSkipNextButton)
            )


def test_mobile_controls_have_no_skip_buttons():
    """Mobile controls should NOT have skip buttons (single-item playlist)."""
    import flet_video as fv

    player = _player()
    controls = _fresh_controls(player)
    mobile = controls.material
    assert isinstance(mobile, fv.MaterialVideoControls)
    if mobile.primary_button_bar:
        for btn in mobile.primary_button_bar:
            assert not isinstance(
                btn, (fv.VideoSkipPreviousButton, fv.VideoSkipNextButton)
            )


def test_desktop_play_and_pause_on_tap_enabled():
    """Desktop controls should disable play_and_pause_on_tap per user request."""
    import flet_video as fv

    player = _player()
    controls = _fresh_controls(player)
    desktop = controls.material_desktop
    assert isinstance(desktop, fv.MaterialDesktopVideoControls)
    assert desktop.play_and_pause_on_tap is False


def test_quality_btn_mounted_in_each_bottom_bar():
    player = _player()
    controls = _fresh_controls(player)
    assert hasattr(player, "quality_btn")
    for variant in player._control_variants:
        bar = (
            controls.material_desktop.bottom_button_bar
            if variant["desktop"]
            else controls.material.bottom_button_bar
        )
        assert variant["quality_btn"] in bar


def test_audio_btn_mounted_in_each_bottom_bar():
    player = _player()
    controls = _fresh_controls(player)
    assert hasattr(player, "audio_btn")
    for variant in player._control_variants:
        bar = (
            controls.material_desktop.bottom_button_bar
            if variant["desktop"]
            else controls.material.bottom_button_bar
        )
        assert variant["audio_btn"] in bar
