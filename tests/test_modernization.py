"""Tests for the Flet 1.2.2 upgrade, deep-link and ad modernization."""

import asyncio
import base64
from types import SimpleNamespace
from unittest import mock

import flet as ft
import pytest

from core.deeplink import parse_deep_link, parse_playback_extras
from core.state import state
from main import AppController
from services.ad_service import AdService


def _b64(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


class TestDeepLinkModernization:
    def test_url_encoded_title_wins_over_base64_attempt(self):
        url = _b64("http://example.com/live.m3u8")
        route = f"ktv://play?url={url}&title=Show%3A%20Episode%201%20-%20%28360p%29"
        _, title, _, _ = parse_deep_link(route)
        assert title == "Show: Episode 1 - (360p)"

    def test_legacy_base64_title_still_works(self):
        url = _b64("http://example.com/live.m3u8")
        _, title, _, _ = parse_deep_link(
            f"ktv://play?url={url}&title={_b64('Test Title')}"
        )
        assert title == "Test Title"

    def test_playback_extras_parse_variant_and_source_id(self):
        route = (
            "ktv://play?url="
            + _b64("http://example.com/live.m3u8")
            + "&variant=2&source_id="
            + _b64("show:1")
        )
        extras = parse_playback_extras(route)
        assert extras["variant"] == 2
        assert extras["source_id"] == "show:1"


class TestHlsProbeModernization:
    class _StreamResp:
        def __init__(self, body=b""):
            self.status_code = 200
            self._body = body

        async def aiter_bytes(self):
            yield self._body

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _FakeClient:
        def __init__(self, body=b""):
            self.body = body
            self.headers = None

        def stream(self, method, url, headers=None):
            self.headers = headers
            return TestHlsProbeModernization._StreamResp(self.body)

    @pytest.mark.asyncio
    async def test_fetch_master_rejects_non_hls_binary(self):
        from services.hls_proxy import HLSProxy

        proxy = HLSProxy()
        proxy._http_client = self._FakeClient(b"\x00\x00\x00\x18ftypmp42" * 20000)
        assert await proxy.fetch_master("http://127.0.0.1:9/movie") is None

    @pytest.mark.asyncio
    async def test_fetch_variants_uses_ua_and_referer(self):
        from services.hls_proxy import USER_AGENT, HLSProxy

        master = (
            "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360\n360.m3u8\n"
        )
        client = self._FakeClient(master.encode())
        proxy = HLSProxy()
        proxy._http_client = client
        variants = await proxy.fetch_variants(
            "https://cdn.example/master.m3u8",
            headers={"Cookie": "c=1"},
            referer="https://ref.example/",
        )
        assert variants[0]["label"].startswith("360p")
        assert client.headers["User-Agent"] == USER_AGENT
        assert client.headers["Referer"] == "https://ref.example/"
        assert client.headers["Cookie"] == "c=1"

    def test_loopback_quality_guard(self):
        from components.player.immersive_player import ImmersivePlayer

        p = ImmersivePlayer(resource="http://127.0.0.1:1/stream/abc")
        p.hls_proxy = mock.MagicMock()
        p.source_url = "http://127.0.0.1:1/stream/abc"
        assert p.can_switch_quality is True
        p.source_url = "http://127.0.0.1:1/segment?url=x"
        assert p.can_switch_quality is False
        p.source_url = "http://127.0.0.1:1/local/token/movie.mkv"
        assert p.can_switch_quality is False

    @pytest.mark.asyncio
    async def test_list_variants_retries_after_empty_probe(self):
        from components.player.immersive_player import ImmersivePlayer

        p = ImmersivePlayer(
            resource="http://127.0.0.1:1/playlist.m3u8",
            hls_proxy=mock.MagicMock(),
            source_url="http://127.0.0.1:1/playlist.m3u8",
            source_referer="https://ref/",
        )
        p.hls_proxy.fetch_variants = mock.AsyncMock(
            side_effect=[[], [{"index": 0, "label": "360p"}]]
        )
        assert await p.list_variants() == []
        assert await p.list_variants() == [{"index": 0, "label": "360p"}]
        p.hls_proxy.fetch_variants.assert_awaited_with(
            "http://127.0.0.1:1/playlist.m3u8",
            headers=None,
            referer="https://ref/",
        )


class TestPlayerTracksAndClose:
    def _player(self):
        from components.player.immersive_player import ImmersivePlayer

        p = ImmersivePlayer(resource="http://example.com/live.m3u8", title="T")
        p.update = mock.Mock()
        p._mock_page = mock.MagicMock()
        return p

    def test_native_track_event_reveals_chips_and_updates_labels(self):
        p = self._player()
        audio = SimpleNamespace(id="1", title="English", language="en", selected=True)
        video = SimpleNamespace(
            id="1", title="HD", language=None, width=1280, height=720, selected=True
        )
        p._on_media_tracks_change(
            SimpleNamespace(
                control=p.video,
                audio=[audio, SimpleNamespace(id="2")],
                video=[
                    video,
                    SimpleNamespace(
                        id="2",
                        title="SD",
                        language=None,
                        width=640,
                        height=360,
                        selected=False,
                    ),
                ],
                subtitle=[],
            )
        )
        assert p._native_audio_tracks and p._native_video_tracks
        assert p.quality_btn.content is p.quality_row
        assert p.audio_btn.content is p.audio_row
        assert p.quality_text.value == "720p"
        assert p.audio_text.value == "English (en)"
        assert p._video_track_label(video) == "720p"

    @pytest.mark.asyncio
    async def test_embedded_subtitle_and_native_selectors(self):
        p = self._player()
        p.video.set_subtitle_track = mock.AsyncMock(return_value=True)
        p.video.set_audio_track = mock.AsyncMock(return_value=True)
        p.video.set_video_track = mock.AsyncMock(return_value=True)
        p.video.set_audio_device = mock.AsyncMock(return_value=True)
        assert await p.apply_embedded_subtitle("sub1") is True
        assert p._embedded_subtitle_id == "sub1"
        assert p._subtitle_selection == "embedded"
        assert await p.apply_native_audio_track("a1") is True
        assert await p.apply_native_video_track("v1") is True
        assert await p.apply_audio_device("speaker") is True

    def test_overlay_tap_routes_through_on_back_funnel(self):
        p = self._player()
        p._on_back = mock.AsyncMock()
        p._enable_tap_to_close()
        p.overlay.on_click(None)
        p._mock_page.run_task.assert_called_once_with(p._on_back)

    def test_close_cleanup_done_exits_deep_link(self, fake_page):
        controller = AppController(fake_page)
        old = SimpleNamespace(
            source_url="http://example.com/a.m3u8",
            _last_position=0.0,
            _last_duration=0.0,
            _is_closing=True,
            _position_saved=False,
            _close_cleanup_done=True,
            video=SimpleNamespace(stop=mock.AsyncMock(), update=lambda: None),
        )
        view = SimpleNamespace(route="/play", controls=[old])
        fake_page.views = [view]
        controller._deep_link_open = True
        controller._deep_link_player = old
        controller._close_player()
        assert any(
            fn == controller._exit_to_caller
            for fn, _a, _kw in fake_page._run_task_calls
        )

    @pytest.mark.asyncio
    async def test_vod_completion_resets_position_without_overlay(self):
        p = self._player()
        p._playback_started = True
        p._last_duration = 300.0
        p._last_position = 296.0
        p.control_url = "http://127.0.0.1:9/control/t/"
        p._control_position_call = mock.AsyncMock()
        with (
            mock.patch(
                "components.player.immersive_player.db_manager.update_history_position",
                new=mock.AsyncMock(),
            ) as upd,
            mock.patch("components.player.handlers.handle_stream_complete") as handle,
        ):
            p._on_complete(None)
            await asyncio.sleep(0)
        assert not hasattr(p, "completion_overlay")
        upd.assert_awaited_once_with("http://example.com/live.m3u8", 0.0, 300.0)
        p._control_position_call.assert_awaited_once_with("position", 0.0, 300.0)
        handle.assert_not_called()

    @pytest.mark.asyncio
    async def test_spurious_early_complete_keeps_resume_checkpoint(self):
        p = self._player()
        p._playback_started = True
        p._last_duration = 1440.0
        p._last_position = 447.0
        p._initial_resume_position = 447.0
        p.source_url = "/videos/ep.mp4"
        with (
            mock.patch(
                "components.player.immersive_player.db_manager.update_history_position",
                new=mock.AsyncMock(),
            ) as upd,
            mock.patch("components.player.handlers.handle_stream_complete") as handle,
        ):
            p._on_complete(None)
            await asyncio.sleep(0)
        upd.assert_not_awaited()
        handle.assert_not_called()
        p._initial_resume_position = None
        p._on_complete(None)
        await asyncio.sleep(0)
        upd.assert_not_awaited()
        handle.assert_not_called()

    @pytest.mark.asyncio
    async def test_periodic_position_reports_to_control(self):
        p = self._player()
        p.source_url = "http://example.com/vod.mp4"
        p._last_position = 60.0
        p._last_duration = 600.0
        p.control_url = "http://127.0.0.1:9/control/t/"
        p._last_position_save = 0.0
        p._control_position_call = mock.AsyncMock()
        with mock.patch(
            "components.player.immersive_player.db_manager.update_history_position",
            new=mock.AsyncMock(),
        ):
            p._maybe_save_position_periodically()
            await asyncio.sleep(0)
        p._control_position_call.assert_awaited_once_with("position", 60.0, 600.0)


class TestAdModernization:
    @pytest.fixture(autouse=True)
    def _clean(self):
        state.reset()
        AdService._last_interstitial_at = 0.0
        yield
        state.reset()
        AdService._last_interstitial_at = 0.0

    def _page(self, mobile=True):
        page = SimpleNamespace(
            platform=SimpleNamespace(is_mobile=lambda: mobile),
            theme_mode=ft.ThemeMode.DARK,
            platform_brightness=ft.Brightness.DARK,
            run_task=mock.MagicMock(),
            services=[],
        )
        return page

    def test_native_ad_identity_and_consent_gate(self):
        page = self._page()
        svc = AdService(page)
        svc._can_request_ads = True
        state.ads_ready = True
        ad = svc.build_native_ad(page, variant="small", slot_key="home")
        assert ad is not None
        assert ad.unit_id == svc.NATIVE_ID
        svc._can_request_ads = False
        assert svc.build_native_ad(page, variant="small", slot_key="home") is None

    @pytest.mark.asyncio
    async def test_gather_consent_opens_gate_after_decision_and_preloads(self):
        page = self._page()
        page.run_task.return_value = mock.Mock()

        class FakeConsent:
            async def request_consent_info_update(self):
                pass

            async def load_and_show_consent_form_if_required(self):
                pass

            async def can_request_ads(self):
                return True

            async def get_privacy_options_requirement_status(self):
                return "notRequired"

        svc = AdService(page)
        svc.preload_interstitial = mock.AsyncMock()
        with mock.patch(
            "services.ad_service.get_shared", return_value=FakeConsent()
        ) as shared:
            await svc.gather_consent()
        shared.assert_called_once()
        svc.preload_interstitial.assert_awaited_once()
        assert state.ads_ready is True
        assert svc._can_request_ads is True
        assert svc.privacy_options_required is False

    @pytest.mark.asyncio
    async def test_gather_consent_pending_form_keeps_ads_off(self):
        page = self._page()

        class FakeConsent:
            async def request_consent_info_update(self):
                pass

            async def load_and_show_consent_form_if_required(self):
                pass

            async def can_request_ads(self):
                return False

            async def get_privacy_options_requirement_status(self):
                return "unknown"

        svc = AdService(page)
        svc.preload_interstitial = mock.AsyncMock()
        with mock.patch("services.ad_service.get_shared", return_value=FakeConsent()):
            await svc.gather_consent()
        assert state.ads_ready is True
        assert svc._can_request_ads is False
        assert svc.build_native_ad(page, slot_key="x") is None
        assert await svc.show_interstitial() is False

    @pytest.mark.asyncio
    async def test_interstitial_uses_preloader_and_cooldown(self):
        page = self._page()
        svc = AdService(page)
        svc._can_request_ads = True
        state.ads_ready = True
        fake_pre = mock.MagicMock()
        fake_pre.get_available_count = mock.AsyncMock(return_value=1)
        fake_pre.show = mock.AsyncMock()
        with mock.patch.object(svc, "_ensure_preloader", return_value=fake_pre):
            assert await svc.show_interstitial() is True
            fake_pre.show.assert_awaited_once()
            AdService._mark_shown()
            assert await svc.show_interstitial() is False
        assert fake_pre.show.await_count == 1

    def test_snackbar_uses_managed_dialog_stack(self):
        from utils import notifications

        fake_page = mock.MagicMock()
        with mock.patch.object(
            type(ft.context),
            "page",
            mock.PropertyMock(return_value=fake_page),
        ):
            notifications._show_snackbar("hello")
        fake_page.show_dialog.assert_called_once()
        assert isinstance(fake_page.show_dialog.call_args[0][0], ft.SnackBar)


class TestSharedServicesAndMigration:
    def test_get_shared_caches_singleton(self, fake_page):
        from core.shared_services import get_shared

        calls = []

        def factory():
            calls.append(1)
            return object()

        first = get_shared(fake_page, "thing", factory)
        second = get_shared(fake_page, "thing", factory)
        assert first is second
        assert len(calls) == 1

    def test_windows_legacy_storage_migration(self, tmp_path, monkeypatch):
        from database import manager

        legacy = tmp_path / "Your Company" / "KTV Player" / "data" / "ktv-player"
        legacy.mkdir(parents=True)
        (legacy / "ktv_storage.json").write_text('{"settings": {"a": "1"}}')
        new_dir = tmp_path / "Kiri" / "KTV Player" / "data" / "ktv-player"
        new_dir.mkdir(parents=True)
        monkeypatch.setenv("APPDATA", str(tmp_path))
        manager._migrate_legacy_windows_storage(new_dir)
        assert (new_dir / "ktv_storage.json").read_text() == '{"settings": {"a": "1"}}'

    def test_keyboard_key_enum_back_key(self):
        from hooks.use_focus_scope import FocusScope

        received = []
        fake_event = SimpleNamespace(key=ft.KeyboardKey.BROWSER_BACK)
        scope = FocusScope(child=ft.Text("x"), on_back=lambda e: received.append(e))
        asyncio.run(scope.content.on_key_down(fake_event))
        assert received == [fake_event]


def test_workflow_uses_jdk21_and_installer_template():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    workflow = (root / ".github/workflows/build-all.yml").read_text()
    assert workflow.count("java-version: 21") >= 3
    assert "java-version: 17" not in workflow
    assert (root / "installer.iss").exists()
    assert "iscc installer.iss" in workflow
