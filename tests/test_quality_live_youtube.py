"""Regression tests for quality controls, live streams and YouTube probing."""

import inspect
from types import SimpleNamespace
from unittest import mock

import flet as ft
import pytest

from components.player.controls import build_player_controls
from components.player.handlers import (
    _audio_choice_state,
    _quality_choice_state,
    handle_stream_complete,
)
from components.player.immersive_player import (
    ImmersivePlayer,
    _quality_variants_for_ui,
    _short_variant_label,
    audio_has_choices,
    quality_has_choices,
)
from core.utils import compact_label
from services.hls_proxy import HLSProxy, classify_hls_live
from services.youtube_resolver import _PLAYER_CLIENTS


def _control_index(bar, control) -> int:
    return next(i for i, item in enumerate(bar) if item is control)


def _player(**kwargs) -> ImmersivePlayer:
    player = ImmersivePlayer(
        resource=kwargs.pop("resource", "http://example.com/stream.m3u8"),
        title=kwargs.pop("title", "Player"),
        **kwargs,
    )
    player.update = mock.Mock()
    player._mock_page = mock.MagicMock()
    return player


# --- Quality/audio chips open Player Settings, before speed ---


def test_quality_and_audio_chips_open_player_settings_before_speed():
    player = mock.MagicMock()
    player.speed_text = mock.MagicMock()
    player.speed_available = True
    player.show_favorite_button = False
    build_player_controls(player)

    for variant in player._control_variants:
        bar = variant["bar"].bottom_button_bar
        quality_i = _control_index(bar, variant["quality_btn"])
        audio_i = _control_index(bar, variant["audio_btn"])
        speed_i = _control_index(bar, variant["speed_container"])
        assert quality_i < speed_i
        assert audio_i < speed_i

    player.quality_btn.on_click(None)
    player.page.run_task.assert_called_once_with(player._open_player_settings)
    player.page.run_task.reset_mock()
    player.audio_btn.on_click(None)
    player.page.run_task.assert_called_once_with(player._open_player_settings)


def test_extra_quality_modal_is_gone():
    from components.player import controls as controls_module
    from components.player import handlers, immersive_player

    assert not hasattr(handlers, "open_quality_picker")
    assert not hasattr(immersive_player.ImmersivePlayer, "_open_quality_picker")
    assert "_open_player_settings" in inspect.getsource(controls_module)


@pytest.mark.parametrize(
    ("variants", "native_video", "expected"),
    [
        (None, None, False),
        ([{"index": 0, "label": "720p"}], [], False),
        (
            [
                {"index": 0, "label": "720p"},
                {"index": 1, "label": "1080p"},
            ],
            [],
            True,
        ),
        ([{"label": "missing index"}], [], False),
        ([], [SimpleNamespace(id="v1", height=720)], False),
        (
            [],
            [
                SimpleNamespace(id="v1", height=720),
                SimpleNamespace(id="v2", height=1080),
            ],
            True,
        ),
        (
            [{"index": 0, "label": "720p"}],
            [SimpleNamespace(id="v1", height=720)],
            False,
        ),
        (
            [
                {"index": 0, "label": "720p"},
                {"index": 1, "label": "1080p"},
            ],
            [SimpleNamespace(id="v1", height=1080)],
            True,
        ),
        (
            [{"index": 0, "label": "720p"}],
            [SimpleNamespace(id="v1"), SimpleNamespace(id="v2")],
            True,
        ),
        ([], [SimpleNamespace(title="no id")], False),
    ],
)
def test_quality_has_choices_only_when_multiple_options(
    variants, native_video, expected
):
    assert quality_has_choices(variants, native_video) is expected


@pytest.mark.parametrize(
    ("hls_audio", "native_audio", "expected"),
    [
        (None, None, False),
        ([], [], False),
        ([{"name": "English", "language": "en"}], [], False),
        ([{"name": "English"}, {"name": "French"}], [], True),
        ([{"name": "English"}, {"language": "English"}], [], False),
        ([{"language": "en"}, {"language": "fr"}], [], True),
        ([], [SimpleNamespace(id="a1")], False),
        ([], [SimpleNamespace(id="a1"), SimpleNamespace(id="a2")], True),
        ([{"name": "English"}], [SimpleNamespace(id="a1")], False),
        (
            [{"name": "English"}, {"name": "French"}],
            [SimpleNamespace(id="a1")],
            True,
        ),
        (
            [{"name": "English"}],
            [SimpleNamespace(id="a1"), SimpleNamespace(id="a2")],
            True,
        ),
        ([{"name": "Audio"}], [SimpleNamespace(title="no id")], False),
    ],
)
def test_audio_has_choices_only_when_multiple_options(
    hls_audio, native_audio, expected
):
    assert audio_has_choices(hls_audio, native_audio) is expected


def test_chip_labels_are_sanitized_and_compact():
    assert compact_label("  A\nB\tC  ", 10) == "A B C"
    long = compact_label("A very long label with\nnewlines", 12)
    assert len(long) <= 12 and long.endswith("\u2026")
    assert "\n" not in long
    assert _short_variant_label({"resolution": "1920x1080"}) == "1080p"
    assert _short_variant_label({"resolution": "426x240"}) == "240p"
    assert _short_variant_label({"bandwidth": 4_200_000}) == "4M"
    assert len(_short_variant_label({"resolution": "unusual\nvalue"})) <= 7
    track = SimpleNamespace(title="A very long audio track name", language="en", id="1")
    assert len(ImmersivePlayer._short_track_label(track)) <= 14
    assert (
        ImmersivePlayer._video_track_label(
            SimpleNamespace(height=720, width=1280, id="v")
        )
        == "720p"
    )


def test_settings_options_merge_hls_and_native_tracks():
    variants = [
        {"index": 0, "label": "720p (2.5 Mbps)"},
        {"index": 1, "label": "1080p (5.0 Mbps)"},
    ]
    native_video = [
        SimpleNamespace(id="v1", height=360, selected=False),
        SimpleNamespace(id="v2", height=480, selected=True),
    ]
    player = SimpleNamespace(_current_variant=None, _current_audio=None)
    options, value = _quality_choice_state(player, variants, native_video)
    assert [o.key for o in options] == [
        "auto",
        "hls:0",
        "hls:1",
        "native:v1",
        "native:v2",
    ]
    assert value == "native:v2"

    audio_options, audio_value = _audio_choice_state(
        player,
        [{"name": "English", "language": "en"}],
        [SimpleNamespace(id="a1", title="Japanese", selected=False)],
    )
    assert [o.key for o in audio_options] == [
        "default",
        "hls:English",
        "native:a1",
    ]
    assert audio_value == "default"


# --- Live streams never resume/save/show speed or VOD completion ---


def test_live_channel_skips_history_and_explicit_resume():
    with mock.patch(
        "components.player.immersive_player.db_manager.get_history_entry_sync",
        return_value={"position": 120.0, "duration": 600.0},
    ) as lookup:
        p = ImmersivePlayer(
            resource="http://example.com/live.m3u8",
            show_favorite=True,
            is_live=True,
            resume_position=90.0,
        )
    lookup.assert_not_called()
    assert p._initial_resume_position is None
    assert p.speed_available is False


@pytest.mark.asyncio
async def test_live_duration_ignored_and_position_not_saved():
    from components.player import immersive_player as ip_mod

    p = _player(is_live=True)
    p._on_duration_change(SimpleNamespace(data=ft.Duration(seconds=67)))
    assert p._last_duration == 0.0
    p._last_position = 26.0
    p._last_duration = 67.0
    p.video.get_current_position = mock.AsyncMock(return_value=ft.Duration(seconds=26))
    p.video.get_duration = mock.AsyncMock(return_value=ft.Duration(seconds=67))
    upd = mock.AsyncMock()
    with mock.patch.object(ip_mod.db_manager, "update_history_position", upd):
        await p._save_current_position()
        p._maybe_save_position_periodically()
    upd.assert_not_awaited()
    assert not hasattr(p, "completion_overlay")


@pytest.mark.asyncio
async def test_live_quality_switch_skips_position_seek():
    p = _player(is_live=True)
    old_video = p.video
    p.hls_proxy = mock.MagicMock()
    p.hls_proxy.get_proxy_url.return_value = "http://127.0.0.1:1/pinned.m3u8"
    p.video.get_current_position = mock.AsyncMock(return_value=ft.Duration(seconds=26))
    p.video.get_duration = mock.AsyncMock(return_value=ft.Duration(seconds=600))
    p.video.play = mock.AsyncMock()
    p.video.update = mock.Mock()
    p._start_watchdog = mock.Mock()
    await p.apply_variant(0)
    old_video.get_current_position.assert_not_awaited()
    old_video.get_duration.assert_not_awaited()
    assert p._pending_seek is None
    assert p.video is not old_video
    assert p.video.playlist[0].resource == "http://127.0.0.1:1/pinned.m3u8"


def test_live_completion_reconnects_instead_of_vod_overlay():
    p = _player(is_live=True)
    p._playback_started = True
    p._last_duration = 67.0
    p._last_position = 66.0
    with (
        mock.patch("components.player.handlers.handle_stream_complete") as complete,
        mock.patch(
            "components.player.immersive_player.db_manager.update_history_position",
            new=mock.AsyncMock(),
        ) as upd,
    ):
        p._on_complete(None)
    complete.assert_called_once()
    upd.assert_not_awaited()
    assert not hasattr(p, "completion_overlay")


def test_live_complete_reconnects_in_handler():
    p = _player(is_live=True)
    p._last_duration = 67.0
    p._last_position = 66.0
    p.resource = "http://example.com/live.m3u8"
    p._reconnect_count = 0
    p._show_progress = mock.Mock()
    handle_stream_complete(p, None)
    assert p._reconnect_count == 1
    p._show_progress.assert_called_once()


@pytest.mark.asyncio
async def test_dynamic_live_detection_marks_player_live():
    p = _player()
    p.speed_available = True
    p._pending_seek = 26.0
    p._last_duration = 67.0
    p._resolved_media_url = "https://cdn.example/live/master.m3u8"
    p.hls_proxy = mock.MagicMock()
    p.hls_proxy.detect_live = mock.AsyncMock(return_value=True)
    await p._detect_live_stream()
    assert p.is_live is True
    assert p._pending_seek is None
    assert p._last_duration == 0.0
    assert p.speed_available is False


# --- HLS live classification ---


def test_classify_hls_live_manifest_shapes():
    assert classify_hls_live("#EXTM3U\n#EXTINF:4.0,\nseg.ts\n") is True
    assert classify_hls_live("#EXTM3U\n#EXT-X-ENDLIST\n") is False
    assert classify_hls_live("#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXTINF:4,\n") is False
    assert (
        classify_hls_live(
            "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1,RESOLUTION=640x360\nv.m3u8\n"
        )
        is None
    )
    assert classify_hls_live("#EXTM3U\n#EXTINF:4,\nseg.ts\n", truncated=True) is None


@pytest.mark.asyncio
async def test_detect_live_follows_master_to_variant(monkeypatch):
    proxy = HLSProxy()
    calls = []

    async def fake_prefix(url, headers=None, referer=None):
        calls.append(url)
        if url.endswith("master.m3u8"):
            return (
                "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1,RESOLUTION=640x360\n360.m3u8\n",
                False,
            )
        return "#EXTM3U\n#EXTINF:2,\nseg.ts\n", False

    monkeypatch.setattr(proxy, "_fetch_manifest_prefix", fake_prefix)
    assert await proxy.detect_live("https://x/master.m3u8") is True
    assert calls == [
        "https://x/master.m3u8",
        "https://x/360.m3u8",
    ]


# --- YouTube resolver / variants ---


def test_youtube_client_prefers_ios_producer_and_keeps_android_fallback():
    names = [spec["name"] for spec in _PLAYER_CLIENTS]
    assert names == ["IOS_PRODUCER", "ANDROID"]


@pytest.mark.asyncio
async def test_youtube_resolver_prefers_hls_manifest(monkeypatch):
    from services import youtube_resolver as yt

    posted = []

    class FakeResponse:
        status_code = 200

        def __init__(self, data=None):
            self._data = data or {}

        def json(self):
            return self._data

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, _url, json=None, headers=None, **kwargs):
            posted.append((headers, json))
            return FakeResponse(
                {
                    "streamingData": {
                        "hlsManifestUrl": "https://manifest.googlevideo.com/x.m3u8"
                    }
                }
            )

    monkeypatch.setattr(yt.httpx, "AsyncClient", lambda *a, **k: FakeClient())
    resolved = await yt.resolve_youtube_url(
        "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
    )
    assert resolved == "https://manifest.googlevideo.com/x.m3u8"
    assert posted[0][0]["X-YouTube-Client-Name"] == "92"
    assert posted[0][1]["context"]["client"]["clientName"] == "IOS_PRODUCER"


def test_youtube_variants_dedupe_sort_and_keep_manifest_indices():
    variants = [
        {"index": 0, "resolution": "426x240", "bandwidth": 310_508},
        {"index": 1, "resolution": "426x240", "bandwidth": 395_075},
        {"index": 2, "resolution": "640x360", "bandwidth": 818_057},
        {"index": 3, "resolution": "1920x1080", "bandwidth": 7_206_106},
    ]
    unique = _quality_variants_for_ui(variants)
    assert [v["resolution"] for v in unique] == [
        "1920x1080",
        "640x360",
        "426x240",
    ]
    assert unique[-1]["index"] == 1


@pytest.mark.asyncio
async def test_youtube_quality_probe_uses_resolved_manifest_url():
    p = _player(
        resource="https://www.youtube.com/watch?v=aqz-KE-bpKQ",
        show_favorite=False,
    )
    p.source_url = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
    p._resolved_media_url = "https://manifest.googlevideo.com/x.m3u8"
    p.hls_proxy = mock.MagicMock()
    p.hls_proxy.fetch_variants = mock.AsyncMock(
        return_value=[
            {"index": 0, "resolution": "1920x1080", "bandwidth": 7_000_000},
            {"index": 1, "resolution": "640x360", "bandwidth": 800_000},
        ]
    )
    variants = await p.list_variants()
    p.hls_proxy.fetch_variants.assert_awaited_once_with(
        "https://manifest.googlevideo.com/x.m3u8",
        headers=None,
        referer=None,
    )
    assert [v["resolution"] for v in variants] == ["1920x1080", "640x360"]
