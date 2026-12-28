import base64
import json

from core.deeplink import parse_playback_extras


def _b64(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def test_parse_playback_extras_round_trips_session_fields():
    subtitles = [
        {"url": "http://127.0.0.1:9/sub.vtt", "title": "English", "default": True}
    ]
    route = (
        "ktv://play?url="
        + _b64("http://127.0.0.1:9/media.m3u8")
        + "&subtitles="
        + _b64(json.dumps(subtitles))
        + "&position=42.5"
        + "&control="
        + _b64("http://127.0.0.1:9/control/token/")
        + "&session="
        + _b64("ep-1")
    )
    extras = parse_playback_extras(route)
    assert extras["subtitles"] == subtitles
    assert extras["position"] == 42.5
    assert extras["control"] == "http://127.0.0.1:9/control/token/"
    assert extras["session"] == "ep-1"


def test_parse_playback_extras_is_additive_for_legacy_links():
    extras = parse_playback_extras(
        "ktv://play?url=" + _b64("http://example.com/a.m3u8")
    )
    assert extras == {
        "subtitles": [],
        "position": None,
        "control": None,
        "session": None,
        "variant": None,
        "source_id": None,
        "live": False,
    }


def test_parse_playback_extras_live_flag():
    assert parse_playback_extras("ktv://play?live=1")["live"] is True
    assert parse_playback_extras("ktv://play?live=true")["live"] is True
    assert parse_playback_extras("ktv://play?is_live=1")["live"] is True
    assert parse_playback_extras("ktv://play?live=0")["live"] is False
