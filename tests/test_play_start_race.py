"""Play-start / replacement races — KTV 2.3.x no-start hardening.

These lock in the 2026-12-28 fixes:
- start_playback runs outside _play_lock (a slow/abandoned start can never
  wedge every later channel tap behind the lock)
- native play()/is_playing() calls are bounded (a detached platform channel
  can never hang the play path forever)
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


class TestNativeCallTimeouts:
    @pytest.mark.asyncio
    async def test_hanging_play_call_times_out_instead_of_wedging(self, monkeypatch):
        from components.player import immersive_player as ip_mod

        player = ip_mod.ImmersivePlayer(
            resource="http://example.com/live.m3u8", title="Live"
        )

        class HangingVideo:
            def __init__(self):
                self.playlist = []
                self.visible = True

            def update(self):
                pass

            async def play(self):
                await asyncio.sleep(30)

            async def is_playing(self):
                return False

        player.video = HangingVideo()
        monkeypatch.setattr(ip_mod, "_NATIVE_PLAY_TIMEOUT", 0.05)
        errors = []
        player._show_final_error = lambda message="Playback failed.": errors.append(
            message
        )

        await asyncio.wait_for(player.start_playback(), timeout=1.0)
        assert errors, "native play() timeout must surface the error overlay"

    @pytest.mark.asyncio
    async def test_slow_is_playing_probe_does_not_fail_started_playback(
        self, monkeypatch
    ):
        from components.player import immersive_player as ip_mod

        player = ip_mod.ImmersivePlayer(
            resource="http://example.com/live.m3u8", title="Live"
        )

        class SlowQueryVideo:
            def __init__(self):
                self.playlist = []
                self.visible = True

            def update(self):
                pass

            async def play(self):
                pass

            async def is_playing(self):
                await asyncio.sleep(30)

        player.video = SlowQueryVideo()
        monkeypatch.setattr(ip_mod, "_NATIVE_QUERY_TIMEOUT", 0.05)
        errors = []
        player._show_final_error = lambda message="Playback failed.": errors.append(
            message
        )

        await asyncio.wait_for(player.start_playback(), timeout=1.0)
        assert errors == []

    @pytest.mark.asyncio
    async def test_close_while_play_is_awaiting_does_not_rearm_pip_or_ui(self):
        """The play lock is released before start_playback awaits native play();
        a replacement player may close this one mid-await. The post-await path
        must not re-arm PiP, show overlays or start the control heartbeat."""
        from components.player import immersive_player as ip_mod

        player = ip_mod.ImmersivePlayer(
            resource="http://example.com/live.m3u8", title="Live"
        )
        started = asyncio.Event()
        release = asyncio.Event()

        class ControlledVideo:
            def __init__(self):
                self.playlist = []
                self.visible = True

            def update(self):
                pass

            async def play(self):
                started.set()
                await release.wait()

            async def is_playing(self):
                return True

        player.video = ControlledVideo()
        player.control_url = "http://127.0.0.1:9999/control/token/"
        calls = []
        player._hide_overlay = lambda: calls.append("hide_overlay")
        player._arm_auto_pip = lambda: calls.append("arm_pip")
        player._refresh_pip_availability = lambda: calls.append("refresh_pip")
        player._apply_source_subtitle = lambda: calls.append("apply_subtitle")
        player._start_heartbeat = lambda: calls.append("heartbeat")

        task = asyncio.create_task(player.start_playback())
        await asyncio.wait_for(started.wait(), timeout=1.0)
        player._is_closing = True
        release.set()
        await asyncio.wait_for(task, timeout=1.0)

        assert calls == []
