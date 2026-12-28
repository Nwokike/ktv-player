"""Tests for player control configuration."""

from unittest import mock

import flet as ft

from components.player.controls import build_player_controls


def test_player_controls_returns_adaptive_controls():
    """build_player_controls should return an AdaptiveVideoControls instance."""
    import flet_video as fv

    player = mock.MagicMock()
    player.speed_text = mock.MagicMock()
    controls = build_player_controls(player)
    assert isinstance(controls, fv.AdaptiveVideoControls)


def _fav_buttons(bar):
    return [
        c
        for c in (bar or [])
        if getattr(c, "tooltip", None) in ("Add to Favorites", "Remove from Favorites")
    ]


def _camera_buttons(bar):
    return [c for c in (bar or []) if getattr(c, "tooltip", None) == "Take Snapshot"]


def test_fav_and_camera_buttons_are_in_top_bar():
    import flet_video as fv

    player = mock.MagicMock()
    player.speed_text = mock.MagicMock()
    player.show_favorite_button = True
    controls = build_player_controls(player)
    assert isinstance(controls, fv.AdaptiveVideoControls)
    for bar in (controls.material, controls.material_desktop):
        assert _fav_buttons(bar.top_button_bar)
        assert _camera_buttons(bar.top_button_bar)
        assert not _fav_buttons(bar.bottom_button_bar)
        assert not _camera_buttons(bar.bottom_button_bar)


def test_fav_button_hidden_when_show_favorite_false():
    """Deep-link plays must not show the in-player favorite star."""
    import flet_video as fv

    player = mock.MagicMock()
    player.speed_text = mock.MagicMock()
    player.show_favorite_button = False
    controls = build_player_controls(player)
    assert isinstance(controls, fv.AdaptiveVideoControls)
    for bar in (controls.material, controls.material_desktop):
        assert not _fav_buttons(bar.top_button_bar)
        assert not _fav_buttons(bar.bottom_button_bar)
        assert _camera_buttons(bar.top_button_bar)


def test_title_is_bounded_and_ellipsized():
    player = mock.MagicMock()
    player.speed_text = mock.MagicMock()
    player.show_favorite_button = True
    player._title_slot_width = mock.Mock(return_value=123.0)
    controls = build_player_controls(player)

    assert player.title_text.max_lines == 1
    assert player.title_text.overflow == ft.TextOverflow.ELLIPSIS
    assert player.title_slot.width == 123.0
    assert player.title_slot.clip_behavior == ft.ClipBehavior.HARD_EDGE
    assert player.title_slot.content.controls[0] is player.title_text
    assert player.title_slot in controls.material.top_button_bar
    assert player.title_slot in controls.material_desktop.top_button_bar


def test_bottom_bar_keeps_transport_and_fullscreen_buttons():
    import flet_video as fv

    player = mock.MagicMock()
    player.speed_text = mock.MagicMock()
    player.show_favorite_button = True
    controls = build_player_controls(player)
    for bar in (
        controls.material.bottom_button_bar,
        controls.material_desktop.bottom_button_bar,
    ):
        assert any(isinstance(c, fv.VideoFullscreenButton) for c in bar)
        assert player.quality_btn in bar
        assert player.audio_btn in bar
        assert player.speed_container in bar
        assert any(
            getattr(c, "tooltip", None) == "Player & Snapshot Settings" for c in bar
        )


def test_desktop_controls_have_no_skip_buttons():
    """Desktop controls should NOT have skip buttons (single-item playlist)."""
    import flet_video as fv

    player = mock.MagicMock()
    player.speed_text = mock.MagicMock()
    controls = build_player_controls(player)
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

    player = mock.MagicMock()
    player.speed_text = mock.MagicMock()
    controls = build_player_controls(player)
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

    player = mock.MagicMock()
    player.speed_text = mock.MagicMock()
    controls = build_player_controls(player)
    desktop = controls.material_desktop
    assert isinstance(desktop, fv.MaterialDesktopVideoControls)
    assert desktop.play_and_pause_on_tap is False


def test_quality_btn_mounted_in_bottom_bar():
    player = mock.MagicMock()
    player.speed_text = mock.MagicMock()
    controls = build_player_controls(player)
    assert hasattr(player, "quality_btn")
    assert player.quality_btn in controls.material.bottom_button_bar
    assert player.quality_btn in controls.material_desktop.bottom_button_bar


def test_audio_btn_mounted_in_bottom_bar():
    player = mock.MagicMock()
    player.speed_text = mock.MagicMock()
    controls = build_player_controls(player)
    assert hasattr(player, "audio_btn")
    assert player.audio_btn in controls.material.bottom_button_bar
    assert player.audio_btn in controls.material_desktop.bottom_button_bar
