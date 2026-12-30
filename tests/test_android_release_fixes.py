"""Regression tests for Android playback/quality, local orientation, ads and logs."""

import ast
import asyncio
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
    @staticmethod
    def _track_control_updates(p):
        updates = {}
        for variant in p._control_variants:
            prefix = "desktop-" if variant["desktop"] else "mobile-"
            for name in ("quality_btn", "quality_text", "audio_btn", "audio_text"):
                control = variant.get(name)
                if control is not None:
                    control.update = mock.Mock()
                    updates[prefix + name] = control
        return updates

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
                    SimpleNamespace(id="v1", height=1080, width=1920, selected=True),
                    SimpleNamespace(id="v2", height=720, width=1280, selected=False),
                ]

        p._refresh_native_tracks = native_refresh
        updates = self._track_control_updates(p)
        with mock.patch(
            "components.player.immersive_player.asyncio.sleep", new=mock.AsyncMock()
        ):
            await p._probe_stream_options()

        assert calls == 2
        assert len(p._native_video_tracks) == 2
        for variant in p._control_variants:
            assert variant["quality_btn"].content is variant["quality_row"]
            btn = variant["quality_btn"]
            assert btn.update.called
            assert variant["quality_text"].value == "1080p"
        assert updates["mobile-quality_btn"].update.called
        assert updates["desktop-quality_btn"].update.called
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
            side_effect=[
                [],
                [
                    {"index": 0, "label": "720p", "resolution": "1280x720"},
                    {"index": 1, "label": "1080p", "resolution": "1920x1080"},
                ],
            ]
        )
        p.list_audio_tracks = mock.AsyncMock(return_value=[])
        p._refresh_native_tracks = mock.AsyncMock()
        p._safe_update = mock.Mock()
        with mock.patch(
            "components.player.immersive_player.asyncio.sleep", new=mock.AsyncMock()
        ):
            await p._probe_stream_options()
        assert p.list_variants.await_count == 2
        assert len(p._variants_cache) == 2
        for variant in p._control_variants:
            assert variant["quality_btn"].content is variant["quality_row"]

    def test_single_quality_and_single_audio_options_keep_chips_hidden(self):
        p = _player()
        updates = self._track_control_updates(p)
        p._native_video_tracks = [
            SimpleNamespace(id="v1", height=1080, width=1920, selected=True)
        ]
        p._native_audio_tracks = [
            SimpleNamespace(id="a1", title="English", selected=True)
        ]
        p._apply_probed_stream_options()
        for variant in p._control_variants:
            assert variant["quality_btn"].content is None
            assert variant["audio_btn"].content is None
        for control in updates.values():
            control.update.assert_not_called()

    def test_single_hls_variant_and_audio_keep_chips_hidden(self):
        p = _player(resource="https://cdn.example/live/master.m3u8")
        updates = self._track_control_updates(p)
        p._variants_cache = [{"index": 0, "label": "720p", "resolution": "1280x720"}]
        p._audio_tracks_cache = [{"name": "English", "language": "en"}]
        p._native_video_tracks = [
            SimpleNamespace(id="v1", height=720, width=1280, selected=True)
        ]
        p._native_audio_tracks = [SimpleNamespace(id="a1", title="English")]
        p._apply_probed_stream_options()
        for variant in p._control_variants:
            assert variant["quality_btn"].content is None
            assert variant["audio_btn"].content is None
        for control in updates.values():
            control.update.assert_not_called()

    @pytest.mark.asyncio
    async def test_single_variant_probe_retries_then_reveals_multiple_variants(self):
        p = _player(resource="https://cdn.example/live/master.m3u8")
        p.hls_proxy = mock.MagicMock()
        p.hls_proxy.detect_live = mock.AsyncMock(return_value=None)
        one = [{"index": 0, "label": "720p", "resolution": "1280x720"}]
        two = [
            *one,
            {"index": 1, "label": "1080p", "resolution": "1920x1080"},
        ]
        p.list_variants = mock.AsyncMock(side_effect=[one, two])
        p.list_audio_tracks = mock.AsyncMock(return_value=[])
        p._refresh_native_tracks = mock.AsyncMock()
        self._track_control_updates(p)
        with mock.patch(
            "components.player.immersive_player.asyncio.sleep", new=mock.AsyncMock()
        ):
            await p._probe_stream_options()
        assert p.list_variants.await_count == 2
        for variant in p._control_variants:
            assert variant["quality_btn"].content is variant["quality_row"]
            assert variant["quality_btn"].update.called

    @pytest.mark.asyncio
    async def test_single_variant_probe_retries_once_and_stays_hidden(self):
        p = _player(resource="https://cdn.example/live/master.m3u8")
        p.hls_proxy = mock.MagicMock()
        p.hls_proxy.detect_live = mock.AsyncMock(return_value=None)
        one = [{"index": 0, "label": "720p", "resolution": "1280x720"}]
        p.list_variants = mock.AsyncMock(side_effect=[one, one])
        p.list_audio_tracks = mock.AsyncMock(return_value=[])
        p._refresh_native_tracks = mock.AsyncMock()
        updates = self._track_control_updates(p)
        with mock.patch(
            "components.player.immersive_player.asyncio.sleep", new=mock.AsyncMock()
        ):
            await p._probe_stream_options()
        assert p.list_variants.await_count == 2
        for variant in p._control_variants:
            assert variant["quality_btn"].content is None
            assert variant["audio_btn"].content is None
        for control in updates.values():
            control.update.assert_not_called()

    def test_option_discovery_updates_all_chips_without_replacing_video(self):
        p = _player(resource="https://cdn.example/live/master.m3u8")
        p._mock_page = SimpleNamespace(width=800, on_resize=None)
        p.video.update = mock.Mock()
        old_video = p.video
        old_controls = old_video.controls
        updates = self._track_control_updates(p)
        p._variants_cache = [
            {"index": 0, "label": "720p", "resolution": "1280x720"},
            {"index": 1, "label": "1080p", "resolution": "1920x1080"},
        ]

        with mock.patch.object(
            p,
            "_replace_video_control",
            side_effect=AssertionError("must not replace/restart the Video"),
        ):
            p._apply_probed_stream_options()

        assert p.video is old_video
        assert p.video.controls is old_controls
        p.video.update.assert_not_called()
        for variant in p._control_variants:
            assert variant["quality_btn"].content is variant["quality_row"]
            assert variant["quality_btn"].update.call_count == 1
            assert variant["quality_text"].value == "Auto"

        for control in updates.values():
            control.update.reset_mock()

        p._current_variant = 0
        p._apply_probed_stream_options()
        for variant in p._control_variants:
            assert variant["quality_text"].value == "720p"
            assert variant["quality_text"].update.call_count == 1
            assert variant["quality_btn"].update.call_count == 1
        p.video.update.assert_not_called()

        # An unchanged re-apply must not emit another patch.
        for control in updates.values():
            control.update.reset_mock()
        p._apply_probed_stream_options()
        for control in updates.values():
            control.update.assert_not_called()

    def test_media_tracks_change_reveals_audio_chip_without_replacing_video(self):
        p = _player(resource="/storage/emulated/0/Movies/clip.mp4")
        p.video.update = mock.Mock()
        old_video = p.video
        old_controls = old_video.controls
        self._track_control_updates(p)
        event = SimpleNamespace(
            control=p.video,
            audio=[
                SimpleNamespace(id="a1", title="English", selected=True),
                SimpleNamespace(id="a2", title="French", selected=False),
            ],
            video=[],
            subtitle=[],
        )
        with mock.patch.object(
            p,
            "_replace_video_control",
            side_effect=AssertionError("must not replace/restart the Video"),
        ):
            p._on_media_tracks_change(event)

        assert p.video is old_video
        assert p.video.controls is old_controls
        p.video.update.assert_not_called()
        for variant in p._control_variants:
            assert variant["audio_btn"].content is variant["audio_row"]
            assert variant["audio_btn"].update.call_count == 1
            assert variant["audio_text"].value == "English"

    def test_pip_availability_reveals_button_in_place(self):
        p = _player()
        p.video.update = mock.Mock()
        old_controls = p.video.controls
        mobile = p._control_variants[0]
        mobile["pip_slot"].update = mock.Mock()
        mobile["pip_btn"].update = mock.Mock()
        assert mobile["pip_slot"].content is None
        assert mobile["pip_btn"].disabled is True

        with mock.patch("services.pip_service.is_pip_supported", return_value=True):
            p._refresh_pip_availability()

        assert p.pip_available is True
        assert mobile["pip_slot"].content is mobile["pip_btn"]
        assert mobile["pip_btn"].disabled is False
        mobile["pip_slot"].update.assert_called_once()
        assert p.video.controls is old_controls
        p.video.update.assert_not_called()

        mobile["pip_slot"].update.reset_mock()
        with mock.patch("services.pip_service.is_pip_supported", return_value=False):
            p._refresh_pip_availability()
        assert p.pip_available is False
        assert mobile["pip_slot"].content is None
        assert mobile["pip_btn"].disabled is True
        mobile["pip_slot"].update.assert_called_once()
        assert p.video.controls is old_controls
        p.video.update.assert_not_called()


class TestControlRefreshAndTitleLayout:
    def test_title_width_tracks_page_width_and_favorites_visibility(self):
        p = _player()
        p._mock_page = SimpleNamespace(width=360)
        portrait = p._title_slot_width()
        assert 72 <= portrait <= 360

        p._mock_page.width = 800
        landscape = p._title_slot_width()
        assert landscape > portrait

        p.show_favorite_button = False
        without_fav = p._title_slot_width()
        assert without_fav > landscape

    def test_update_title_width_patches_variants_without_rebuilding(self):
        p = _player()
        p._mock_page = SimpleNamespace(width=800)
        p.video.update = mock.Mock()
        old_controls = p.video.controls
        for variant in p._control_variants:
            variant["title_slot"].update = mock.Mock()

        p._update_title_width()

        expected = p._title_slot_width()
        assert expected == 552.0
        for variant in p._control_variants:
            assert variant["title_slot"].width == expected
            variant["title_slot"].update.assert_called_once()
        assert p.video.controls is old_controls
        p.video.update.assert_not_called()

    def test_page_resize_uses_listener_and_removes_cleanly(self):
        p = _player()
        listeners = []

        def add_listener(listener):
            listeners.append(listener)

            def remover():
                if listener in listeners:
                    listeners.remove(listener)

            return remover

        page = SimpleNamespace(width=360, _add_resize_listener=add_listener)
        p._mock_page = page
        p._schedule_title_width_refresh = mock.Mock()

        p._install_page_resize_hook()
        assert len(listeners) == 1
        listeners[0](SimpleNamespace(width=800, height=400))
        p._schedule_title_width_refresh.assert_called_once()

        p._remove_page_resize_hook()
        assert listeners == []
        assert p._page_resize_handler is None
        assert p._page_resize_remover is None

    def test_page_resize_fallback_chains_and_restores_previous_handler(self):
        p = _player()
        calls = []
        previous = mock.Mock(side_effect=lambda e: calls.append(e))
        page = SimpleNamespace(width=360, on_resize=previous)
        p._mock_page = page
        p._schedule_title_width_refresh = mock.Mock()

        p._install_page_resize_hook()
        assert page.on_resize is not previous
        event = SimpleNamespace(width=800, height=400)
        page.on_resize(event)
        p._schedule_title_width_refresh.assert_called_once()
        assert calls == [event]

        p._remove_page_resize_hook()
        assert page.on_resize is previous

    @pytest.mark.asyncio
    async def test_fullscreen_transitions_schedule_title_refresh(self):
        p = _player()
        p._schedule_title_width_refresh = mock.Mock()
        await p._on_enter_fullscreen(None)
        await p._on_exit_fullscreen(None)
        assert p._schedule_title_width_refresh.call_count == 2

    @pytest.mark.asyncio
    async def test_scheduled_title_refresh_runs_update(self):
        p = _player()
        p._update_title_width = mock.Mock()
        p._schedule_title_width_refresh(delay=0)
        await asyncio.sleep(0.01)
        p._update_title_width.assert_called_once()

    def test_did_mount_defers_refresh_until_after_register_response(self):
        p = _player()
        p._register_active_toast = mock.Mock()
        p._install_page_resize_hook = mock.Mock()
        p._schedule_mount_refresh = mock.Mock()
        p._update_title_width = mock.Mock()
        p._refresh_pip_availability = mock.Mock()

        p.did_mount()

        p._register_active_toast.assert_called_once()
        p._install_page_resize_hook.assert_called_once()
        p._schedule_mount_refresh.assert_called_once()
        p._update_title_width.assert_not_called()
        p._refresh_pip_availability.assert_not_called()

    @pytest.mark.asyncio
    async def test_scheduled_mount_refresh_updates_title_and_pip(self):
        p = _player()
        p._update_title_width = mock.Mock()
        p._refresh_pip_availability = mock.Mock()
        p._schedule_mount_refresh(delay=0)
        await asyncio.sleep(0.01)
        p._update_title_width.assert_called_once()
        p._refresh_pip_availability.assert_called_once()


def _native_slot_specs(module):
    """Collect literal NativeAdSlot keyword args via AST (formatting-independent)."""
    tree = ast.parse(inspect.getsource(module))
    specs = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = (
            func.id
            if isinstance(func, ast.Name)
            else func.attr
            if isinstance(func, ast.Attribute)
            else None
        )
        if name != "NativeAdSlot":
            continue
        spec = {}
        for kw in node.keywords:
            if not kw.arg:
                continue
            if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                spec[kw.arg] = kw.value.value
            else:
                spec[kw.arg] = ast.unparse(kw.value)
        specs.append(spec)
    return specs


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

        assert _native_slot_specs(home_screen) == [
            {"slot_key": "home-top", "variant": "small"}
        ]

        grid_specs = _native_slot_specs(channel_grid)
        assert grid_specs
        assert all(spec.get("variant") == "medium" for spec in grid_specs)
        assert any("grid-inline-" in spec.get("slot_key", "") for spec in grid_specs)
        assert any("grid-bottom-" in spec.get("slot_key", "") for spec in grid_specs)

        assert {
            (spec.get("slot_key"), spec.get("variant"))
            for spec in _native_slot_specs(search_screen)
        } == {
            ("search-top", "small"),
            ("search-local", "medium"),
        }

        settings_specs = _native_slot_specs(settings_screen)
        assert {
            (spec.get("slot_key"), spec.get("variant")) for spec in settings_specs
        } == {
            ("settings-top", "medium"),
            ("settings-bottom", "small"),
            ("settings-about", "medium"),
        }

        local_specs = _native_slot_specs(local_screen)
        assert {
            (spec.get("slot_key"), spec.get("variant")) for spec in local_specs
        } == {
            ("local-mid", "medium"),
            ("local-bottom", "medium"),
        }

        assert _native_slot_specs(recently_watched_screen) == [
            {"slot_key": "history-inline", "variant": "small"}
        ]

    def test_local_prewarm_refresh_uses_revision_helper(self):
        from screens import local_screen

        assert local_screen._next_thumbnail_revision(0) == 1
        assert local_screen._next_thumbnail_revision(7) == 8

        tree = ast.parse(inspect.getsource(local_screen))
        prewarm = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "_prewarm"
        )
        called = {
            node.func.id
            for node in ast.walk(prewarm)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        assert "set_thumbnails_version" in called
        assert "set_folders" not in called

    def test_native_ad_slot_behavior_gates_and_delegates(self):
        from components.native_ad import NativeAdSlot

        impl = NativeAdSlot.__component_impl__
        ad = ft.Text("ad")
        service = mock.Mock()
        service.build_native_ad.return_value = ad
        page = SimpleNamespace(ad_service=service)
        state = SimpleNamespace(ads_ready=True, is_premium=False)

        with (
            mock.patch("components.native_ad.ft.use_context", return_value=state),
            mock.patch.object(ft, "context", SimpleNamespace(page=page), create=True),
            mock.patch(
                "components.native_ad.AppColors.get_card_bg", return_value="#000000"
            ),
            mock.patch(
                "components.native_ad.AppColors.get_border_color",
                return_value="#FFFFFF",
            ),
        ):
            control = impl(slot_key="home-top", variant="small")
            assert control.content is ad
            service.build_native_ad.assert_called_once_with(
                page, variant="small", slot_key="home-top"
            )

            state.ads_ready = False
            hidden = impl(slot_key="home-top", variant="small")
            assert hidden.visible is False

            state.ads_ready = True
            state.is_premium = True
            hidden_premium = impl(slot_key="home-top", variant="small")
            assert hidden_premium.visible is False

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
