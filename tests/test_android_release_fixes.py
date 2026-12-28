"""Regression tests for Android playback/quality, local orientation, ads and logs."""

import inspect
import logging
from types import SimpleNamespace
from unittest import mock

import flet as ft
import pytest


def _player(resource="http://example.com/stream.m3u8", **kwargs):
    from components.player.immersive_player import ImmersivePlayer

    p = ImmersivePlayer(resource=resource, title=kwargs.pop("title", "T"), **kwargs)
    p.update = mock.Mock()
    p._mock_page = mock.MagicMock()
    return p


class TestPlaybackGating:
    def test_zero_duration_and_position_events_do_not_start_or_hide(self):
        ad = mock.MagicMock()
        ad.show_interstitial = mock.AsyncMock()
        p = _player(ad_service=ad)
        p._arm_auto_pip = mock.Mock()
        p._refresh_pip_availability = mock.Mock()
        p._apply_source_subtitle = mock.Mock()
        p._schedule_options_probe = mock.Mock()
        p._show_progress("Loading stream...")

        p._on_duration_change(SimpleNamespace(data=ft.Duration(seconds=0)))
        p._on_pos_change(SimpleNamespace(data=ft.Duration(seconds=0)))

        assert p._playback_started is False
        assert p._overlay_hidden is False
        assert p.overlay.visible is True
        p._schedule_options_probe.assert_not_called()
        ad.show_interstitial.assert_not_called()

    def test_first_positive_tick_confirms_playback_and_requests_ad_once(self):
        from components.player.immersive_player import ImmersivePlayer

        ad = mock.MagicMock()
        ad.show_interstitial = mock.AsyncMock()
        p = _player(ad_service=ad)
        p._arm_auto_pip = mock.Mock()
        p._refresh_pip_availability = mock.Mock()
        p._apply_source_subtitle = mock.Mock()
        p._schedule_options_probe = mock.Mock()
        page = mock.MagicMock()

        with mock.patch.object(
            ImmersivePlayer, "page", new_callable=mock.PropertyMock, return_value=page
        ):
            p._on_pos_change(SimpleNamespace(data=ft.Duration(milliseconds=250)))
            assert p._playback_started is True
            assert p._overlay_hidden is True
            assert p.overlay.visible is False
            assert p._last_position == pytest.approx(0.25)
            assert p._schedule_options_probe.call_count == 1
            page.run_task.assert_called_once_with(ad.show_interstitial)

            # Later progress/events must not request the interstitial again.
            p._on_duration_change(SimpleNamespace(data=ft.Duration(seconds=60)))
            p._on_pos_change(SimpleNamespace(data=ft.Duration(seconds=1)))
            assert p._last_duration == 60.0
            assert p._schedule_options_probe.call_count == 1
            page.run_task.assert_called_once_with(ad.show_interstitial)

    def test_positive_duration_starts_and_records_duration(self):
        p = _player()
        p._arm_auto_pip = mock.Mock()
        p._refresh_pip_availability = mock.Mock()
        p._apply_source_subtitle = mock.Mock()
        p._schedule_options_probe = mock.Mock()

        p._on_duration_change(SimpleNamespace(data=ft.Duration(seconds=600)))

        assert p._playback_started is True
        assert p._last_duration == 600.0
        assert p._overlay_hidden is True
        assert p.overlay.visible is False
        p._schedule_options_probe.assert_called_once()

    def test_fresh_playlist_complete_ignored_before_playback(self):
        p = _player()
        p._disarm_auto_pip = mock.Mock()
        with mock.patch(
            "components.player.handlers.handle_stream_complete"
        ) as complete:
            p._on_complete(None)
        complete.assert_not_called()
        p._disarm_auto_pip.assert_not_called()

    def test_completed_false_event_is_ignored_even_after_start(self):
        """flet-video forwards completed=false from media_kit stop()/open();
        only a true completion may reconnect or finish playback."""
        p = _player(is_live=True)
        p._playback_started = True
        p._disarm_auto_pip = mock.Mock()
        with mock.patch(
            "components.player.handlers.handle_stream_complete"
        ) as complete:
            p._on_complete(SimpleNamespace(data=False))
        complete.assert_not_called()
        p._disarm_auto_pip.assert_not_called()

        with mock.patch(
            "components.player.handlers.handle_stream_complete"
        ) as complete:
            p._on_complete(SimpleNamespace(data=True))
        complete.assert_called_once()
        p._disarm_auto_pip.assert_called_once()


class TestQualityProbeAndLiveDetection:
    @pytest.mark.asyncio
    async def test_probe_retries_once_then_repaints_quality_chip(self):
        p = _player(resource="/storage/emulated/0/Movies/clip.mp4")
        p.hls_proxy = mock.MagicMock()
        p.hls_proxy.detect_live = mock.AsyncMock(return_value=None)
        calls = 0

        async def native_refresh():
            nonlocal calls
            calls += 1
            if calls >= 2:
                p._native_video_tracks = [
                    SimpleNamespace(id="v1", height=1080, width=1920, selected=True)
                ]

        p._refresh_native_tracks = native_refresh
        p._safe_update = mock.Mock()
        with mock.patch(
            "components.player.immersive_player.asyncio.sleep", new=mock.AsyncMock()
        ):
            await p._probe_stream_options()

        assert calls == 2
        assert p._native_video_tracks
        assert p.quality_btn.content is p.quality_row
        p._safe_update.assert_called()
        p.hls_proxy.detect_live.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_local_source_skips_hls_live_detection(self):
        p = _player(resource="/storage/emulated/0/Movies/clip.mp4")
        p.hls_proxy = mock.MagicMock()
        p.hls_proxy.detect_live = mock.AsyncMock(return_value=True)
        await p._detect_live_stream()
        p.hls_proxy.detect_live.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_empty_first_probe_retries_for_hls_then_shows_chip(self):
        p = _player(resource="https://cdn.example/live/master.m3u8")
        p.hls_proxy = mock.MagicMock()
        p.hls_proxy.detect_live = mock.AsyncMock(return_value=None)
        p.list_variants = mock.AsyncMock(
            side_effect=[[], [{"index": 0, "label": "720p", "resolution": "1280x720"}]]
        )
        p.list_audio_tracks = mock.AsyncMock(return_value=[])
        p._refresh_native_tracks = mock.AsyncMock()
        p._safe_update = mock.Mock()
        with mock.patch(
            "components.player.immersive_player.asyncio.sleep", new=mock.AsyncMock()
        ):
            await p._probe_stream_options()
        assert p.list_variants.await_count == 2
        assert p._variants_cache
        assert p.quality_btn.content is p.quality_row


class TestAdPlacementsAndTemplates:
    def test_ad_slots_match_requested_medium_first_placement(self):
        from components import channel_grid
        from screens import (
            home_screen,
            local_screen,
            recently_watched_screen,
            search_screen,
            settings_screen,
        )

        home = inspect.getsource(home_screen)
        assert 'NativeAdSlot(slot_key="home-top", variant="small")' in home

        grid = inspect.getsource(channel_grid)
        assert 'slot_key=f"grid-inline-{current_page}-{chunk_start}"' in grid
        assert 'slot_key=f"grid-bottom-{current_page}", variant="medium"' in grid
        assert 'variant="small"' not in grid

        search = inspect.getsource(search_screen)
        assert 'NativeAdSlot(slot_key="search-top", variant="small")' in search
        assert 'NativeAdSlot(slot_key="search-local", variant="medium")' in search

        settings = inspect.getsource(settings_screen)
        assert 'NativeAdSlot(slot_key="settings-top", variant="medium")' in settings
        assert 'NativeAdSlot(slot_key="settings-bottom", variant="small")' in settings
        assert 'NativeAdSlot(slot_key="settings-about", variant="medium")' in settings

        local = inspect.getsource(local_screen)
        assert 'NativeAdSlot(slot_key="local-mid", variant="medium")' in local
        assert 'NativeAdSlot(slot_key="local-bottom", variant="medium")' in local

        history = inspect.getsource(recently_watched_screen)
        assert 'NativeAdSlot(slot_key="history-inline", variant="small")' in history

    def test_local_prewarm_refresh_uses_revision_counter(self):
        from screens import local_screen

        src = inspect.getsource(local_screen)
        assert "set_thumbnails_version(lambda v: v + 1)" in src
        assert "set_folders(lambda" not in src

    def test_native_ad_builder_supports_small_and_medium(self):
        try:
            import flet_ads as fta
        except ImportError:
            pytest.skip("flet-ads not installed")
        from core.state import state
        from services.ad_service import AdService

        state.reset()
        try:
            page = SimpleNamespace(
                platform=SimpleNamespace(is_mobile=lambda: True),
                theme_mode=ft.ThemeMode.DARK,
                platform_brightness=ft.Brightness.DARK,
            )
            svc = AdService(page)
            svc._can_request_ads = True
            state.ads_ready = True

            small = svc.build_native_ad(page, variant="small", slot_key="s")
            medium = svc.build_native_ad(page, variant="medium", slot_key="m")
            assert small.template_style.template_type == fta.NativeAdTemplateType.SMALL
            assert (
                medium.template_style.template_type == fta.NativeAdTemplateType.MEDIUM
            )
            assert small.media_aspect_ratio is None
            assert medium.media_aspect_ratio == fta.NativeAdMediaAspectRatio.LANDSCAPE
        finally:
            state.reset()


class TestAndroidMediaStoreOrientation:
    def _install_fake_jnius(self, monkeypatch, tmp_path, orientation):
        import jnius

        clip = tmp_path / "camera clip.mp4"
        clip.write_bytes(b"")

        class Cursor:
            def __init__(self, with_orientation):
                self.with_orientation = with_orientation
                self.index = -1
                self.closed = False

            def getColumnIndex(self, name):
                if name == "orientation" and self.with_orientation:
                    return 7
                return -1

            def moveToNext(self):
                self.index += 1
                return self.index == 0

            def getLong(self, idx):
                return {0: 99, 3: 1234, 4: 5678}.get(idx, 0)

            def getString(self, idx):
                return {1: str(clip), 2: "camera clip.mp4"}.get(idx)

            def getInt(self, idx):
                return {5: 1920, 6: 1080, 7: orientation}.get(idx, 0)

            def close(self):
                self.closed = True

        class Resolver:
            def __init__(self):
                self.queries = []

            def query(self, uri, projection, *_args):
                self.queries.append(list(projection))
                if "orientation" in projection and orientation is None:
                    raise RuntimeError("no orientation column")
                return Cursor(with_orientation="orientation" in projection)

        resolver = Resolver()
        activity = SimpleNamespace(getContentResolver=lambda: resolver)
        media_store = SimpleNamespace(
            EXTERNAL_CONTENT_URI="content://media/external/video/media"
        )

        class ContentUris:
            @staticmethod
            def withAppendedId(uri, media_id):
                return SimpleNamespace(toString=lambda: f"{uri}/{media_id}")

        def fake_autoclass(name):
            if name.endswith("MainActivity"):
                return SimpleNamespace(mActivity=activity)
            if name == "android.provider.MediaStore$Video$Media":
                return media_store
            if name == "android.content.ContentUris":
                return ContentUris
            raise RuntimeError(f"unexpected autoclass {name}")

        monkeypatch.setattr(jnius, "autoclass", fake_autoclass)
        return resolver

    def test_mediastore_orientation_swaps_dimensions(self, monkeypatch, tmp_path):
        from services.local_scanner import scan_android_mediastore

        resolver = self._install_fake_jnius(monkeypatch, tmp_path, orientation=90)
        videos = scan_android_mediastore()
        assert len(videos) == 1
        assert videos[0].width == 1080
        assert videos[0].height == 1920
        assert videos[0].content_uri.endswith("/99")
        assert "orientation" in resolver.queries[0]

    def test_mediastore_without_orientation_column_still_scans(
        self, monkeypatch, tmp_path
    ):
        from services.local_scanner import scan_android_mediastore

        resolver = self._install_fake_jnius(monkeypatch, tmp_path, orientation=None)
        videos = scan_android_mediastore()
        assert len(videos) == 1
        assert videos[0].width == 1920
        assert videos[0].height == 1080
        assert len(resolver.queries) == 2
        assert "orientation" in resolver.queries[0]
        assert "orientation" not in resolver.queries[1]


class TestLoggingAndDeviceInfo:
    def test_noisy_network_loggers_are_warning(self, monkeypatch):
        from core import logging_config

        monkeypatch.setattr(logging_config, "_configured", False)
        logging_config.setup_logging()
        for name in ("hpack", "h2", "hyperframe", "urllib3"):
            assert logging.getLogger(name).level == logging.WARNING

    def test_device_info_reads_build_version_class(self, monkeypatch):
        import jnius

        from services import device_info

        class Build:
            MANUFACTURER = "Google"
            MODEL = "Pixel 9"

        class Version:
            RELEASE = "17"
            SDK_INT = 37

        def fake_autoclass(name):
            if name == "android.os.Build":
                return Build
            if name == "android.os.Build$VERSION":
                return Version
            raise RuntimeError(f"unexpected autoclass {name}")

        monkeypatch.setattr(jnius, "autoclass", fake_autoclass)
        summary = device_info.get_device_summary()
        assert "Google Pixel 9" in summary
        assert "Android 17 (SDK 37)" in summary
