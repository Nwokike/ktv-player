"""Lifecycle tests for the external-player control API."""

from unittest import mock

import pytest

from components.player.immersive_player import ImmersivePlayer


@pytest.mark.asyncio
async def test_notify_ended_calls_ended_and_clears_control():
    """Closing KTV must tell the caller the session ended, not just save a
    position. The old implementation left AnimePahe's FGS/notification alive
    until its 180s idle timeout."""
    player = ImmersivePlayer(
        resource="http://example.com/stream.m3u8",
        title="The Apothecary Diaries",
        control_url="http://127.0.0.1:9999/control/token/",
        control_session="session-1",
    )
    player._last_position = 42.0
    player._last_duration = 100.0
    calls: list[str] = []

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url):
            calls.append(url)
            return mock.Mock()

    with mock.patch("httpx.AsyncClient", FakeClient):
        await player._notify_ended()

    assert calls
    assert calls[0].startswith("http://127.0.0.1:9999/control/token/ended?")
    assert "session=session-1" in calls[0]
    assert "position=42.000" in calls[0]
    assert "duration=100.000" in calls[0]
    assert player.control_url is None
