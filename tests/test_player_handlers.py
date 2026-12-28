"""Tests for player handler logic."""

import asyncio
from unittest import mock

import flet as ft
import pytest

from components.player.handlers import (
    cycle_speed,
    handle_stream_complete,
    reconnect_stream,
)


class TestCycleSpeed:
    """Tests for cycle_speed -- playback speed cycling."""

    @pytest.mark.asyncio
    async def test_cycle_speed_advances_through_speeds(self):
        """Calling cycle_speed should advance _speed_idx and update the player."""
        player = mock.AsyncMock()
        player._speed_idx = 2
        player._speeds = [0.25, 0.5, 1.0, 1.25, 1.5, 2.0]
        player.video = mock.MagicMock()
        player.speed_text = mock.MagicMock()

        await cycle_speed(player)

        assert player._speed_idx == 3
        assert player.video.playback_rate == 1.25
        assert player.speed_text.value == "1.25x"
        assert player.video.update.called
        assert player.speed_text.update.called

    @pytest.mark.asyncio
    async def test_cycle_speed_wraps_around(self):
        """Cycling past the last speed should wrap to the first."""
        player = mock.AsyncMock()
        player._speed_idx = 5
        player._speeds = [0.25, 0.5, 1.0, 1.25, 1.5, 2.0]
        player.video = mock.MagicMock()
        player.speed_text = mock.MagicMock()

        await cycle_speed(player)

        assert player._speed_idx == 0
        assert player.video.playback_rate == 0.25
        assert player.speed_text.value == "0.25x"

    @pytest.mark.asyncio
    async def test_cycle_speed_handles_update_failure_gracefully(self):
        """cycle_speed should not raise if video.update() fails."""
        player = mock.AsyncMock()
        player._speed_idx = 2
        player._speeds = [0.25, 0.5, 1.0, 1.25, 1.5, 2.0]
        player.video = mock.MagicMock()
        player.video.update.side_effect = Exception("UI gone")
        player.speed_text = mock.MagicMock()

        # Must not raise
        await cycle_speed(player)

        assert player._speed_idx == 3


class TestHandleStreamComplete:
    """Tests for handle_stream_complete -- stream reconnection logic."""

    def test_handle_stream_complete_triggers_reconnect_for_http(self):
        """HTTP streams should trigger reconnection via run_task."""
        player = mock.MagicMock()
        player.resource = "http://example.com/stream"
        player._reconnect_count = 0
        player.page = mock.MagicMock()

        handle_stream_complete(player, mock.MagicMock())

        assert player._reconnect_count == 1
        player._show_progress.assert_called_once_with("Reconnecting stream (1/5)...")
        assert player.page.run_task.called

    def test_handle_stream_complete_reconnects_for_https(self):
        """HTTPS streams should also trigger reconnection."""
        player = mock.MagicMock()
        player.resource = "https://cdn.example.com/stream"
        player._reconnect_count = 0
        player.page = mock.MagicMock()

        handle_stream_complete(player, mock.MagicMock())

        assert player._reconnect_count == 1
        player._show_progress.assert_called_once()

    def test_handle_stream_complete_shows_error_after_max_reconnects(self):
        """After STREAM_RECONNECT_MAX attempts, show final error instead."""
        player = mock.MagicMock()
        player.resource = "http://example.com/stream"
        player._reconnect_count = 5  # STREAM_RECONNECT_MAX = 5
        player.page = mock.MagicMock()

        handle_stream_complete(player, mock.MagicMock())

        assert player._show_final_error.called
        assert not player.page.run_task.called


class TestReconnectStream:
    """Tests for reconnect_stream -- actual reconnection logic."""

    @pytest.mark.asyncio
    async def test_reconnect_stream_replaces_video_and_arms_watchdog(self):
        """reconnect_stream should replace the Video with a fresh preloaded
        playlist (no racy play()) and arm the watchdog."""
        player = mock.MagicMock()
        player._is_closing = False
        player.resource = "http://example.com/stream"
        player._replace_video_control.return_value = mock.MagicMock()

        await reconnect_stream(player)

        player._replace_video_control.assert_called_once_with(
            "http://example.com/stream", autoplay=True
        )
        player._safe_update.assert_called_once()
        player._start_watchdog.assert_called_once()

    @pytest.mark.asyncio
    async def test_reconnect_stream_skips_when_closing(self):
        """reconnect_stream should do nothing if the player is closing."""
        player = mock.MagicMock()
        player._is_closing = True
        player.video = mock.MagicMock()

        await reconnect_stream(player)

        player._replace_video_control.assert_not_called()

    @pytest.mark.asyncio
    async def test_reconnect_stream_shows_error_on_failure(self):
        """If replacing the player fails, reconnect_stream shows final error."""
        player = mock.MagicMock()
        player._is_closing = False
        player.resource = "http://example.com/stream"
        player._replace_video_control.side_effect = Exception("Playback failed")

        await reconnect_stream(player)

        player._show_final_error.assert_called_once()


class TestPlaybackStatesAndWatchdog:
    """Real ImmersivePlayer: overlay states, watchdog guarantees, retry."""

    def _player(self):
        from components.player.immersive_player import ImmersivePlayer

        p = ImmersivePlayer(resource="http://example.com/stream.m3u8", title="T")
        p.update = mock.Mock()
        return p

    def test_show_progress_shows_back_and_hides_retry(self):
        p = self._player()
        p._show_progress("Connecting...")
        assert p.status_text.value == "Connecting..."
        assert p.loading_ring.visible is True
        assert p.overlay.visible is True
        assert p.error_actions_row.visible is True
        assert p.back_error_btn.visible is True
        assert p.retry_btn.visible is False
        assert p.overlay.on_click is not None  # tap-to-close escape

    def test_final_error_shows_both_buttons(self):
        p = self._player()
        p._show_final_error("nope")
        assert p.status_text.value == "nope"
        assert p.loading_ring.visible is False
        assert p.retry_btn.visible is True
        assert p.back_error_btn.visible is True

    def test_network_timeout_configured_on_video(self):
        """mpv network-timeout must be set — the 60s default let dead hosts
        spin the loader forever without an error event."""
        p = self._player()
        props = p.video.configuration.mpv_properties or {}
        assert props.get("network-timeout") == 10

    @pytest.mark.asyncio
    async def test_watchdog_fires_when_stalled(self):
        p = self._player()
        p._show_final_error = mock.Mock()
        p._show_progress("Loading stream...")
        p._start_watchdog(timeout=0.05)
        await asyncio.sleep(0.12)
        p._show_final_error.assert_called_once()

    @pytest.mark.asyncio
    async def test_watchdog_cancelled_on_success(self):
        p = self._player()
        p._show_final_error = mock.Mock()
        p._show_progress("Loading stream...")
        p._start_watchdog(timeout=0.05)
        p._hide_overlay()  # on_load / first position tick
        await asyncio.sleep(0.12)
        p._show_final_error.assert_not_called()

    @pytest.mark.asyncio
    async def test_watchdog_cancelled_on_final_error(self):
        p = self._player()
        p._show_progress("Loading stream...")
        p._start_watchdog(timeout=0.05)
        # A real error arrives before the watchdog fires
        p._show_final_error("Unable to load stream.")
        assert p._is_final_error is True
        assert p._watchdog_task is None  # cancelled and cleared

    @pytest.mark.asyncio
    async def test_manual_retry_resets_state_and_arms_watchdog(self):
        p = self._player()
        old_video = p.video
        p._reconnect_count = 4
        p._is_final_error = True
        p._start_watchdog = mock.Mock()
        await p._manual_retry()
        assert p._reconnect_count == 0
        assert p._is_final_error is False
        assert p.video is not old_video
        assert old_video.on_position_change is None
        assert p.back_error_btn.visible is True  # escape stays during retry
        p._start_watchdog.assert_called_once()

    @pytest.mark.asyncio
    async def test_manual_retry_error_shows_buttons_again(self):
        p = self._player()
        p._replace_video_control = mock.Mock(side_effect=Exception("boom"))
        p._start_watchdog = mock.Mock()
        await p._manual_retry()
        assert p._is_final_error is True
        assert p.retry_btn.visible is True
        assert p.back_error_btn.visible is True
        p._start_watchdog.assert_not_called()


class TestVodResumeAndPositionTracking:
    def _player(self, source_url="http://example.com/vod.mp4"):
        from components.player.immersive_player import ImmersivePlayer

        p = ImmersivePlayer(resource=source_url, source_url=source_url, title="T")
        p.update = mock.Mock()
        return p

    @pytest.mark.asyncio
    async def test_save_current_position_vod(self):
        from database.manager import db_manager

        p = self._player("http://example.com/movie.mp4")
        p.video.get_current_position = mock.AsyncMock(
            return_value=ft.Duration(seconds=150)
        )
        p.video.get_duration = mock.AsyncMock(return_value=ft.Duration(seconds=600))
        with mock.patch.object(
            db_manager, "update_history_position", new_callable=mock.AsyncMock
        ) as mock_update:
            await p._save_current_position()
            mock_update.assert_awaited_once_with(
                "http://example.com/movie.mp4", 150.0, 600.0
            )

    @pytest.mark.asyncio
    async def test_skip_save_position_live(self):
        from database.manager import db_manager

        p = self._player("http://example.com/live.m3u8")
        p.video.get_current_position = mock.AsyncMock(
            return_value=ft.Duration(seconds=150)
        )
        p.video.get_duration = mock.AsyncMock(return_value=ft.Duration(seconds=0))
        with mock.patch.object(
            db_manager, "update_history_position", new_callable=mock.AsyncMock
        ) as mock_update:
            await p._save_current_position()
            mock_update.assert_not_called()

    @pytest.mark.asyncio
    async def test_completion_resets_position(self):
        from database.manager import db_manager

        p = self._player("http://example.com/movie.mp4")
        p._playback_started = True
        p._last_duration = 600.0
        p._last_position = 596.0
        with mock.patch.object(
            db_manager, "update_history_position", new_callable=mock.AsyncMock
        ) as mock_update:
            p._on_complete(mock.MagicMock())
            await asyncio.sleep(0.05)
            mock_update.assert_called_with("http://example.com/movie.mp4", 0.0, 600.0)
