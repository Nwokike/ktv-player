"""Play-start / replacement races — KTV 2.3.x no-start hardening.

These lock in the 2026-12-28 fixes:
- start_playback runs outside _play_lock (a slow/abandoned start can never
  wedge every later channel tap behind the lock)
- the Video control is built/replaced with its playlist already attached so
  Dart opens it once (no empty-playlist open + immediate play race)
- YouTube resolution rebuilds the placeholder control only if still open
- a new deep-link/Open With player closes existing players first, and a
  stale close-save can only remove/exit its own player — never the new view
"""

import asyncio
import base64
from types import SimpleNamespace
from unittest import mock

import pytest

import main as main_mod


class TestPlayLockDoesNotWedge:
    @pytest.mark.asyncio
    async def test_play_lock_released_while_start_playback_is_still_running(
        self, fake_page
    ):
        controller = main_mod.AppController(fake_page)
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_start(player_self):
            started.set()
            await release.wait()

        with (
            mock.patch.object(main_mod, "db_manager") as db,
            mock.patch.object(main_mod.ImmersivePlayer, "start_playback", slow_start),
        ):
            db.save_history = mock.AsyncMock()
            task = asyncio.create_task(
                controller.play_stream("http://tv.example/live.m3u8", None)
            )
            await asyncio.wait_for(started.wait(), timeout=1.0)
            assert controller._play_lock is not None
            assert not controller._play_lock.locked(), (
                "play lock must be released before start_playback awaits native calls"
            )
            assert any(getattr(v, "route", None) == "/play" for v in fake_page.views)
            release.set()
            await asyncio.wait_for(task, timeout=1.0)


class TestStaleCloseSaveCannotHitNewPlayer:
    def _player(self, url: str):
        return SimpleNamespace(
            source_url=url,
            _last_position=0.0,
            _last_duration=0.0,
            _is_closing=True,
            _position_saved=False,
            video=SimpleNamespace(update=lambda: None),
        )

    @pytest.mark.asyncio
    async def test_stale_close_save_removes_own_view_not_new_player_view(
        self, fake_page
    ):
        controller = main_mod.AppController(fake_page)
        old = self._player("http://example.com/old.m3u8")
        new = self._player("http://example.com/new.m3u8")
        shell = SimpleNamespace(route="/")
        old_view = SimpleNamespace(route="/play", controls=[old])
        new_view = SimpleNamespace(route="/play", controls=[new])
        fake_page.views = [shell, old_view, new_view]
        controller._deep_link_open = True
        controller._deep_link_player = new

        with mock.patch.object(
            controller, "_exit_to_caller", new=mock.AsyncMock()
        ) as exit_caller:
            await controller._close_player_with_save(old)
            exit_caller.assert_not_awaited()

        assert fake_page.views == [shell, new_view]

    @pytest.mark.asyncio
    async def test_stale_close_save_of_replaced_player_does_not_pop_or_exit(
        self, fake_page
    ):
        controller = main_mod.AppController(fake_page)
        old = self._player("http://example.com/old.m3u8")
        new = self._player("http://example.com/new.m3u8")
        shell = SimpleNamespace(route="/")
        new_view = SimpleNamespace(route="/play", controls=[new])
        fake_page.views = [shell, new_view]
        controller._deep_link_open = True
        controller._deep_link_player = new

        with mock.patch.object(
            controller, "_exit_to_caller", new=mock.AsyncMock()
        ) as exit_caller:
            await controller._close_player_with_save(old)
            exit_caller.assert_not_awaited()

        assert fake_page.views == [shell, new_view]

    @pytest.mark.asyncio
    async def test_close_existing_players_closes_every_old_player(self, fake_page):
        controller = main_mod.AppController(fake_page)
        closed = []

        async def handle_close():
            closed.append("closed")

        old = SimpleNamespace(handle_close=handle_close)
        fake_page.views = [SimpleNamespace(route="/play", controls=[old])]
        with mock.patch.object(
            controller,
            "_find_immersive_player",
            side_effect=lambda ctrl: old if ctrl is old else None,
        ):
            await controller._close_existing_players()

        assert closed == ["closed"]

    @pytest.mark.asyncio
    async def test_warm_deep_link_route_does_not_schedule_stale_close_save(
        self, fake_page
    ):
        controller = main_mod.AppController(fake_page)
        encoded = (
            base64.urlsafe_b64encode(b"http://example.com/new.m3u8")
            .decode()
            .rstrip("=")
        )
        fake_page.route = f"ktv://play?url={encoded}"
        old = self._player("http://example.com/old.m3u8")
        fake_page.views = [
            SimpleNamespace(route="/"),
            SimpleNamespace(route="/play", controls=[old]),
        ]

        with mock.patch.object(controller, "_handle_deep_link") as handle:
            await controller.route_change()
            handle.assert_called_once_with(fake_page.route)

        assert not any(
            fn is controller._close_player_with_save
            for fn, _args, _kwargs in fake_page._run_task_calls
        ), "deep-link launch must let play_stream close the old player, not race it"


class TestPlaybackStartArchitecture:
    @pytest.mark.asyncio
    async def test_initial_video_preloads_playlist_without_play_call(self):
        from components.player import immersive_player as ip_mod

        player = ip_mod.ImmersivePlayer(
            resource="http://example.com/live.m3u8", title="Live"
        )
        media = player.video.playlist[0]
        assert media.resource == "http://example.com/live.m3u8"
        assert player.video.autoplay is True
        player.video.play = mock.AsyncMock(
            side_effect=AssertionError("start_playback must not call play()")
        )
        player._show_progress = mock.Mock()
        player._start_watchdog = mock.Mock()
        player._start_heartbeat = mock.Mock()

        await asyncio.wait_for(player.start_playback(), timeout=1.0)

        player.video.play.assert_not_awaited()
        player._start_watchdog.assert_called_once()
        assert player._start_heartbeat.call_count == 0

    @pytest.mark.asyncio
    async def test_youtube_resolution_replaces_placeholder_video(self):
        from components.player import immersive_player as ip_mod

        url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        player = ip_mod.ImmersivePlayer(resource=url, title="YT")
        old_video = player.video
        assert old_video.playlist == []
        assert old_video.autoplay is False
        resolved = "https://cdn.example/hls/master.m3u8"
        progress = []
        player._show_progress = mock.Mock(side_effect=progress.append)
        player._start_watchdog = mock.Mock()
        player._start_heartbeat = mock.Mock()
        player._refresh_pip_availability = mock.Mock()

        with mock.patch(
            "services.youtube_resolver.resolve_youtube_url",
            new=mock.AsyncMock(return_value=resolved),
        ):
            await asyncio.wait_for(player.start_playback(), timeout=1.0)

        assert player.resource == resolved
        assert player._resolved_media_url == resolved
        assert player.video is not old_video
        assert player.video.playlist[0].resource == resolved
        assert player.video.autoplay is True
        assert old_video.on_position_change is None
        assert old_video.on_duration_change is None
        assert old_video.on_complete is None
        assert old_video.on_load is None
        assert player._playback_started is False
        assert progress == [
            "Loading stream...",
            "Resolving YouTube stream...",
            "Loading stream...",
        ]
        player._start_watchdog.assert_called_once()

    @pytest.mark.asyncio
    async def test_close_while_youtube_resolving_does_not_replace_or_rearm(self):
        """Closing the player during the resolver await must not mount a new
        Video, start the watchdog/heartbeat, or touch overlay state."""
        from components.player import immersive_player as ip_mod

        player = ip_mod.ImmersivePlayer(
            resource="https://www.youtube.com/watch?v=dQw4w9WgXcQ", title="YT"
        )
        old_video = player.video
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_resolve(url):
            started.set()
            await release.wait()
            return "https://cdn.example/hls/master.m3u8"

        player._show_progress = mock.Mock()
        player._start_watchdog = mock.Mock()
        player._start_heartbeat = mock.Mock()
        player.control_url = "http://127.0.0.1:9999/control/token/"
        events = []
        player._hide_overlay = lambda: events.append("hide_overlay")
        player._arm_auto_pip = lambda: events.append("arm_pip")
        player._refresh_pip_availability = lambda: events.append("refresh_pip")

        with mock.patch(
            "services.youtube_resolver.resolve_youtube_url",
            new=slow_resolve,
        ):
            task = asyncio.create_task(player.start_playback())
            await asyncio.wait_for(started.wait(), timeout=1.0)
            player._is_closing = True
            release.set()
            await asyncio.wait_for(task, timeout=1.0)

        assert player.video is old_video
        assert player.resource == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        player._start_watchdog.assert_not_called()
        player._start_heartbeat.assert_not_called()
        assert events == []
