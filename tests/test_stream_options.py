"""v2.1.0 tests: quality/audio switching via proxy pinning + PiP guards."""

from types import SimpleNamespace
from unittest import mock

import flet as ft
import pytest

from components.player.handlers import open_player_settings
from components.player.immersive_player import ImmersivePlayer


class TestResourcePinning:
    def _player(self, resource="http://example.com/stream.m3u8"):
        p = ImmersivePlayer(resource=resource, title="T")
        p.update = mock.Mock()
        return p

    def test_cannot_switch_without_proxy(self):
        p = self._player()
        assert p.can_switch_quality is False

    def test_can_switch_with_proxy_and_http_source(self):
        p = self._player()
        p.hls_proxy = mock.MagicMock()
        assert p.can_switch_quality is True

    def test_local_files_cannot_switch(self):
        p = self._player(resource="/home/user/video.mp4")
        p.hls_proxy = mock.MagicMock()
        assert p.can_switch_quality is False

    def test_loopback_download_and_segment_are_not_probed(self):
        for resource in (
            "http://127.0.0.1:1234/local/token/episode.mkv",
            "http://127.0.0.1:1234/local/token/episode.mp4",
            "http://127.0.0.1:1234/segment?url=abc",
        ):
            p = self._player(resource=resource)
            p.hls_proxy = mock.MagicMock()
            assert p.can_switch_quality is False, resource

    def test_loopback_playlist_can_still_be_probed(self):
        for resource in (
            "http://127.0.0.1:1234/playlist.m3u8?url=abc",
            "http://127.0.0.1:1234/local/token/playlist.m3u?url=abc",
        ):
            p = self._player(resource=resource)
            p.hls_proxy = mock.MagicMock()
            assert p.can_switch_quality is True, resource

    def test_remote_direct_media_is_not_probed(self):
        p = self._player(resource="https://cdn.example/movie.mp4")
        p.hls_proxy = mock.MagicMock()
        assert p.can_switch_quality is False

    def test_remote_extensionless_hls_can_still_be_probed(self):
        p = self._player(resource="https://cdn.example/live/master?token=x")
        p.hls_proxy = mock.MagicMock()
        assert p.can_switch_quality is True

    def test_pinned_variant_goes_through_proxy(self):
        p = self._player()
        proxy = mock.MagicMock()
        proxy.get_proxy_url.return_value = "http://127.0.0.1:1/pinned.m3u8"
        p.hls_proxy = proxy
        p.source_proxied = False
        assert p._resource_url_for(1, None) == "http://127.0.0.1:1/pinned.m3u8"
        proxy.get_proxy_url.assert_called_once_with(
            "http://example.com/stream.m3u8",
            referer=None,
            headers=None,
            variant=1,
            audio=None,
        )

    def test_unpinned_direct_source_stays_original(self):
        p = self._player()
        p.hls_proxy = mock.MagicMock()
        p.source_proxied = False
        assert p._resource_url_for(None, None) == "http://example.com/stream.m3u8"
        p.hls_proxy.get_proxy_url.assert_not_called()

    def test_proxied_source_always_rebuilds(self):
        p = self._player()
        proxy = mock.MagicMock()
        p.hls_proxy = proxy
        p.source_proxied = True
        p._resource_url_for(None, None)
        proxy.get_proxy_url.assert_called_once()


class TestApplyVariant:
    def _player(self):
        p = ImmersivePlayer(resource="http://example.com/stream.m3u8", title="T")
        p.update = mock.Mock()
        p.hls_proxy = mock.MagicMock()
        p.hls_proxy.get_proxy_url.return_value = "http://127.0.0.1:1/pinned.m3u8"
        p.video.get_current_position = mock.AsyncMock(
            return_value=ft.Duration(seconds=42)
        )
        p.video.get_duration = mock.AsyncMock(return_value=ft.Duration(seconds=600))
        p.video.play = mock.AsyncMock()
        p.video.seek = mock.AsyncMock()
        p.video.update = mock.Mock()
        p._start_watchdog = mock.Mock()
        return p

    @pytest.mark.asyncio
    async def test_vod_switch_restores_position(self):
        p = self._player()
        old_video = p.video
        await p.apply_variant(0)
        assert p._current_variant == 0
        assert p.resource == "http://127.0.0.1:1/pinned.m3u8"
        assert p.video is not old_video
        assert p.video.playlist[0].resource == "http://127.0.0.1:1/pinned.m3u8"
        assert p.video.autoplay is True
        assert old_video.on_position_change is None
        assert p._playback_started is False
        # Seek is deferred: media isn't loaded yet at fresh-open time, so the
        # seek would be a no-op. _swap_media records the target in _pending_seek.
        p.video.seek = mock.AsyncMock()
        p.video.get_duration = mock.AsyncMock(return_value=ft.Duration(seconds=600))
        p.video.get_current_position = mock.AsyncMock(
            return_value=ft.Duration(seconds=0)
        )
        assert p._pending_seek == 42

        # Simulate first positive playback tick after media loads. Avoid the
        # background probe here; this test only exercises seek scheduling.
        p._options_probed = True
        with mock.patch.object(
            ImmersivePlayer, "page", new_callable=mock.PropertyMock
        ) as mock_page:
            import asyncio
            from types import SimpleNamespace

            def _run(coro, *a, **kw):
                return asyncio.create_task(coro(*a, **kw))

            mock_page.return_value = mock.MagicMock()
            mock_page.return_value.run_task.side_effect = _run
            p._on_pos_change(SimpleNamespace(data=ft.Duration(seconds=0.5)))
            await asyncio.sleep(0.15)
        p.video.seek.assert_awaited_once_with(ft.Duration(seconds=42))
        assert p._pending_seek is None
        p._start_watchdog.assert_called_once()

    @pytest.mark.asyncio
    async def test_live_switch_skips_seek(self):
        p = self._player()
        p.is_live = True
        old_video = p.video
        p.video.get_duration = mock.AsyncMock(return_value=ft.Duration(seconds=0))
        await p.apply_variant(1)
        assert p._current_variant == 1
        assert p._pending_seek is None
        old_video.get_current_position.assert_not_awaited()
        old_video.get_duration.assert_not_awaited()
        assert p.video is not old_video
        assert p.video.playlist[0].resource == "http://127.0.0.1:1/pinned.m3u8"

    @pytest.mark.asyncio
    async def test_auto_resets_pin_to_original(self):
        p = self._player()
        p.source_proxied = False
        p._current_variant = 2
        await p.apply_variant(None)
        assert p._current_variant is None
        assert p.resource == "http://example.com/stream.m3u8"

    @pytest.mark.asyncio
    async def test_apply_audio_pins_name(self):
        p = self._player()
        await p.apply_audio("Japanese")
        assert p._current_audio == "Japanese"
        p.hls_proxy.get_proxy_url.assert_called_once_with(
            "http://example.com/stream.m3u8",
            referer=None,
            headers=None,
            variant=None,
            audio="Japanese",
        )


class TestPipServiceDesktop:
    def test_pip_not_supported_without_jvm(self):
        from services import pip_service

        assert pip_service.api_level() == 0
        assert pip_service.is_pip_supported() is False
        assert pip_service.enter_pip() is False

    def test_set_auto_pip_noop_below_api_31(self):
        from services import pip_service

        assert pip_service.set_auto_pip(True) is True

    def test_player_pip_flag_false_on_desktop(self):
        p = ImmersivePlayer(resource="http://example.com/s.m3u8", title="T")
        assert p.pip_available is False


class TestSettingsDialogStreamSections:
    @pytest.mark.asyncio
    async def test_stream_section_visible_when_options_exist(self):
        """Player Settings dialog shows Stream (Quality & Audio) section when multiple
        variants exist."""
        player = mock.MagicMock()
        player.include_subtitles_in_snapshot = True
        player.snapshot_format = "image/png"
        player.can_switch_quality = True
        player._current_variant = None
        player._current_audio = None
        player._variants_cache = [
            {"index": 0, "label": "720p"},
            {"index": 1, "label": "1080p"},
        ]
        player._audio_tracks_cache = []
        player.list_variants = mock.AsyncMock(return_value=player._variants_cache)
        player.list_audio_tracks = mock.AsyncMock(return_value=[])
        player.video = mock.MagicMock()
        player.video.fit = ft.BoxFit.CONTAIN
        player.page = mock.MagicMock()
        player.page.run_task = mock.MagicMock()

        await open_player_settings(player)

        dialog = player.page.show_dialog.call_args[0][0]
        stream_header = next(
            c
            for c in dialog.content.controls
            if getattr(c, "value", None) == "Stream (Quality & Audio)"
        )
        assert stream_header.visible is True

    @pytest.mark.asyncio
    async def test_settings_still_shows_single_hls_quality_option(self):
        """Player Settings must stay unchanged: one HLS variant is still listed."""
        player = mock.MagicMock()
        player.include_subtitles_in_snapshot = True
        player.snapshot_format = "image/png"
        player.can_switch_quality = True
        player._current_variant = None
        player._current_audio = None
        player._variants_cache = [{"index": 0, "label": "720p"}]
        player._audio_tracks_cache = []
        player.list_variants = mock.AsyncMock(return_value=player._variants_cache)
        player.list_audio_tracks = mock.AsyncMock(return_value=[])
        player.video = mock.MagicMock()
        player.video.fit = ft.BoxFit.CONTAIN
        player.page = mock.MagicMock()
        player.page.run_task = mock.MagicMock()

        await open_player_settings(player)

        dialog = player.page.show_dialog.call_args[0][0]
        stream_header = next(
            c
            for c in dialog.content.controls
            if getattr(c, "value", None) == "Stream (Quality & Audio)"
        )
        quality_dd = next(
            c for c in dialog.content.controls if getattr(c, "label", None) == "Quality"
        )
        assert stream_header.visible is True
        assert quality_dd.visible is True
        assert len(quality_dd.options) == 2

    @pytest.mark.asyncio
    async def test_settings_still_shows_single_native_quality_option(self):
        """A single native video track is still exposed in Player Settings."""
        player = mock.MagicMock()
        player.include_subtitles_in_snapshot = True
        player.snapshot_format = "image/png"
        player.can_switch_quality = False
        player._current_variant = None
        player._current_audio = None
        player._variants_cache = []
        player._audio_tracks_cache = []
        player._native_video_tracks = [
            SimpleNamespace(id="v1", height=720, width=1280, selected=True)
        ]
        player._video_track_label = lambda track: "720p"
        player.list_variants = mock.AsyncMock(return_value=[])
        player.list_audio_tracks = mock.AsyncMock(return_value=[])
        player.video = mock.MagicMock()
        player.video.fit = ft.BoxFit.CONTAIN
        player.page = mock.MagicMock()
        player.page.run_task = mock.MagicMock()

        await open_player_settings(player)

        dialog = player.page.show_dialog.call_args[0][0]
        stream_header = next(
            c
            for c in dialog.content.controls
            if getattr(c, "value", None) == "Stream (Quality & Audio)"
        )
        quality_dd = next(
            c for c in dialog.content.controls if getattr(c, "label", None) == "Quality"
        )
        assert stream_header.visible is True
        assert quality_dd.visible is True
        assert len(quality_dd.options) == 1

    @pytest.mark.asyncio
    async def test_stream_section_hidden_for_local_or_single_stream(self):
        """Local videos and single-quality streams hide the Stream (Quality & Audio) section."""
        player = mock.MagicMock()
        player.include_subtitles_in_snapshot = True
        player.snapshot_format = "image/png"
        player.can_switch_quality = False
        player._current_variant = None
        player._current_audio = None
        player._variants_cache = []
        player._audio_tracks_cache = []
        player.list_variants = mock.AsyncMock(return_value=[])
        player.list_audio_tracks = mock.AsyncMock(return_value=[])
        player.video = mock.MagicMock()
        player.video.fit = ft.BoxFit.CONTAIN
        player.page = mock.MagicMock()
        player.page.run_task = mock.MagicMock()

        await open_player_settings(player)

        dialog = player.page.show_dialog.call_args[0][0]
        stream_header = next(
            c
            for c in dialog.content.controls
            if getattr(c, "value", None) == "Stream (Quality & Audio)"
        )
        assert stream_header.visible is False
