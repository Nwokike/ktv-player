"""Subtitle sync tests (mpv sub-delay via a safe Video re-init)."""

from types import SimpleNamespace
from unittest import mock

import flet as ft
import flet_video as fv
import pytest
from flet_tree import walk, walk_texts

from components.player.handlers import format_subtitle_delay, pick_subtitles
from components.player.immersive_player import ImmersivePlayer


def _player(resource: str = "http://example.com/stream.m3u8") -> ImmersivePlayer:
    player = ImmersivePlayer(resource=resource, title="Test Video")
    player.update = mock.Mock()
    return player


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0.0, "0.0s"),
        (0.04, "0.0s"),
        (0.1, "+0.1s"),
        (0.5, "+0.5s"),
        (-0.1, "-0.1s"),
        (-1.5, "-1.5s"),
    ],
)
def test_format_subtitle_delay(seconds, expected):
    assert format_subtitle_delay(seconds) == expected


def test_initial_video_has_no_sub_delay_property():
    player = _player()
    props = player.video.configuration.mpv_properties
    assert "sub-delay" not in props
    assert props["network-timeout"] == 10
    assert props["cache"] == "yes"


def test_mpv_properties_include_sub_delay_only_when_nonzero():
    player = _player()
    assert "sub-delay" not in player._mpv_properties(0.0)
    assert player._mpv_properties(0.5)["sub-delay"] == "0.50"
    assert player._mpv_properties(-0.2)["sub-delay"] == "-0.20"


def test_set_and_adjust_subtitle_delay_are_clamped_and_rounded():
    player = _player()
    assert player._subtitle_delay == 0.0
    assert player.set_subtitle_delay(0.3) == 0.3
    assert player.adjust_subtitle_delay(0.5) == 0.8
    assert player.adjust_subtitle_delay(-0.1) == 0.7
    assert player.set_subtitle_delay(999) == 60.0
    assert player.set_subtitle_delay(-999) == -60.0
    assert player.set_subtitle_delay(0.04) == 0.0
    assert player.set_subtitle_delay("not-a-number") == 0.0


def test_set_subtitle_delay_schedules_one_rebuild_while_active():
    player = _player()
    player._mock_page = mock.MagicMock()
    task = mock.MagicMock()
    task.done.return_value = False
    player._mock_page.run_task.return_value = task

    player.set_subtitle_delay(0.1)
    player.adjust_subtitle_delay(0.1)

    assert player._mock_page.run_task.call_count == 1
    assert player._subtitle_delay == 0.2


@pytest.mark.asyncio
async def test_apply_subtitle_delay_loop_coalesces_changes():
    player = _player()
    player._subtitle_delay = 0.2
    player._start_watchdog = mock.Mock()
    seen: list[float] = []

    async def fake_rebuild():
        seen.append(player._subtitle_delay)
        if len(seen) == 1:
            # A tap lands while the first rebuild is running.
            player._subtitle_delay = 0.5
            return 0.2
        return player._subtitle_delay

    player._rebuild_video_for_subtitle_delay = fake_rebuild

    with mock.patch(
        "components.player.immersive_player.asyncio.sleep", new=mock.AsyncMock()
    ):
        await player._apply_subtitle_delay()

    assert seen == [0.2, 0.5]
    assert player._applied_subtitle_delay == 0.5
    assert player._subtitle_delay_task is None


@pytest.mark.asyncio
async def test_rebuild_video_applies_sub_delay_and_preserves_state():
    player = _player()
    old_video = player.video
    old_video.get_current_position = mock.AsyncMock(
        return_value=ft.Duration(seconds=42)
    )
    old_video.get_duration = mock.AsyncMock(return_value=ft.Duration(seconds=600))
    old_video.is_playing = mock.AsyncMock(return_value=True)
    old_video.volume = 70.0
    old_video.muted = True
    old_video.playback_rate = 1.25
    old_video.fit = ft.BoxFit.COVER
    track = fv.VideoSubtitleTrack(
        src="https://example.com/subtitles.vtt", title="English"
    )
    old_video.subtitle_track = track
    player._speed_idx = 3  # 1.25x
    player._overlay_hidden = True
    player._subtitle_delay = 0.5
    player._start_watchdog = mock.Mock()

    applied = await player._rebuild_video_for_subtitle_delay()

    assert applied == 0.5
    new_video = player.video
    assert new_video is not old_video
    props = new_video.configuration.mpv_properties
    assert props["sub-delay"] == "0.50"
    assert props["cache"] == "yes"
    assert props["network-timeout"] == 10
    assert new_video.autoplay is True
    assert new_video.volume == 70.0
    assert new_video.muted is True
    assert new_video.playback_rate == 1.25
    assert new_video.fit == ft.BoxFit.COVER
    assert new_video.subtitle_track == track
    assert len(new_video.playlist) == 1
    assert new_video.playlist[0].resource == player.resource
    assert player.controls[1] is new_video
    assert old_video not in player.controls
    assert player._pending_seek == 42
    assert player.speed_text.value == "1.25x"
    player.update.assert_called()
    player._start_watchdog.assert_called_once()


@pytest.mark.asyncio
async def test_rebuild_video_preserves_paused_state_and_pending_seek():
    player = _player()
    old_video = player.video
    old_video.get_current_position = mock.AsyncMock(
        return_value=ft.Duration(seconds=30)
    )
    old_video.get_duration = mock.AsyncMock(return_value=ft.Duration(seconds=600))
    old_video.is_playing = mock.AsyncMock(return_value=False)
    player._overlay_hidden = True
    player._subtitle_delay = -0.2
    player._start_watchdog = mock.Mock()
    player._cancel_watchdog = mock.Mock()

    applied = await player._rebuild_video_for_subtitle_delay()

    assert applied == -0.2
    assert player.video.autoplay is False
    assert player.video.configuration.mpv_properties["sub-delay"] == "-0.20"
    assert player._pending_seek == 30
    player._start_watchdog.assert_not_called()
    player._cancel_watchdog.assert_called_once()


@pytest.mark.asyncio
async def test_rebuild_restores_probed_quality_and_audio_buttons():
    player = _player()
    player.hls_proxy = mock.MagicMock()
    player._variants_cache = [
        {
            "index": 0,
            "label": "720p",
            "resolution": "1280x720",
            "bandwidth": 2_000_000,
        },
        {
            "index": 1,
            "label": "1080p",
            "resolution": "1920x1080",
            "bandwidth": 4_000_000,
        },
    ]
    player._audio_tracks_cache = [
        {"name": "Japanese", "language": "ja"},
        {"name": "English", "language": "en"},
    ]
    player._current_variant = 1
    player._current_audio = "Japanese"
    await player._probe_stream_options()
    assert player.quality_btn.content is player.quality_row
    assert player.audio_btn.content is player.audio_row

    old_video = player.video
    old_video.get_current_position = mock.AsyncMock(
        return_value=ft.Duration(seconds=20)
    )
    old_video.get_duration = mock.AsyncMock(return_value=ft.Duration(seconds=600))
    old_video.is_playing = mock.AsyncMock(return_value=True)
    player._overlay_hidden = True
    player._start_watchdog = mock.Mock()
    player._subtitle_delay = 0.2

    await player._rebuild_video_for_subtitle_delay()

    assert player.video is not old_video
    assert player.quality_btn.content is player.quality_row
    assert player.quality_btn.padding == ft.Padding(6, 3, 6, 3)
    assert player.quality_text.value == "1080p"
    assert player.audio_btn.content is player.audio_row
    assert player.audio_btn.padding == ft.Padding(6, 3, 6, 3)
    assert player.audio_text.value == "Japanese"


@pytest.mark.asyncio
async def test_rebuild_detaches_old_handlers_and_ignores_stale_events():
    player = _player()
    old_video = player.video
    old_video.get_current_position = mock.AsyncMock(
        return_value=ft.Duration(seconds=10)
    )
    old_video.get_duration = mock.AsyncMock(return_value=ft.Duration(seconds=600))
    old_video.is_playing = mock.AsyncMock(return_value=True)
    player._overlay_hidden = True
    player._start_watchdog = mock.Mock()
    player._check_and_trigger_seek = mock.Mock()
    player._subtitle_delay = 0.3

    await player._rebuild_video_for_subtitle_delay()

    assert old_video.on_position_change is None
    assert old_video.on_duration_change is None
    assert old_video.on_error is None
    assert old_video.on_complete is None

    player._last_position = 12.0
    player._on_pos_change(
        SimpleNamespace(control=old_video, data=ft.Duration(seconds=999))
    )
    assert player._last_position == 12.0

    player._on_pos_change(
        SimpleNamespace(control=player.video, data=ft.Duration(seconds=25))
    )
    assert player._last_position == 25.0

    player._show_final_error = mock.Mock()
    player._on_error(SimpleNamespace(control=old_video, data="old error"))
    player._show_final_error.assert_not_called()


@pytest.mark.asyncio
async def test_rebuild_video_autoplays_while_initial_loading_overlay_is_visible():
    player = _player()
    old_video = player.video
    old_video.get_current_position = mock.AsyncMock(return_value=ft.Duration(seconds=0))
    old_video.get_duration = mock.AsyncMock(return_value=ft.Duration(seconds=0))
    old_video.is_playing = mock.AsyncMock(return_value=False)
    player._overlay_hidden = False
    player._is_final_error = False
    player._start_watchdog = mock.Mock()

    await player._rebuild_video_for_subtitle_delay()

    assert player.video.autoplay is True


@pytest.mark.asyncio
async def test_rebuild_video_skips_when_closing():
    player = _player()
    old_video = player.video
    player._is_closing = True
    player._subtitle_delay = 0.3

    assert await player._rebuild_video_for_subtitle_delay() is None
    assert player.video is old_video
    player.update.assert_not_called()


@pytest.mark.asyncio
async def test_subtitle_dialog_has_sync_controls_and_updates_delay():
    player = _player()
    fake_page = mock.MagicMock()
    player._schedule_subtitle_delay_apply = mock.Mock()
    with mock.patch.object(
        ImmersivePlayer, "page", new_callable=mock.PropertyMock
    ) as page_prop:
        page_prop.return_value = fake_page
        await pick_subtitles(player)

    dialog = fake_page.show_dialog.call_args[0][0]
    assert any("Subtitle Sync" in (t.value or "") for t in walk_texts(dialog))
    assert any("Delay: 0.0s" in (t.value or "") for t in walk_texts(dialog))

    def button(label):
        return next(
            c
            for c in walk(dialog)
            if isinstance(c, ft.TextButton) and c.content == label
        )

    button("+0.5s").on_click(None)
    assert player._subtitle_delay == 0.5
    assert any("Delay: +0.5s" in (t.value or "") for t in walk_texts(dialog))
    button("-0.1s").on_click(None)
    assert player._subtitle_delay == 0.4
    assert any("Delay: +0.4s" in (t.value or "") for t in walk_texts(dialog))
    button("Reset").on_click(None)
    assert player._subtitle_delay == 0.0
    assert any("Delay: 0.0s" in (t.value or "") for t in walk_texts(dialog))
