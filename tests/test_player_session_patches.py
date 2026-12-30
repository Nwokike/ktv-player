"""End-to-end control delivery tests against Flet's real Session.

These lock in the two root causes of the dead controls / missing chips /
stale title regression:

* AdaptiveVideoControls serializes both the material and material_desktop
  bars. The Dart backend indexes nested controls by ``_i`` (last duplicate
  wins), so every variant must own distinct control instances.
* Did-mount patches must wait until the client has applied the register
  response, and updates must patch the mounted controls directly instead of
  replacing ``Video.controls`` (media_kit's theme comparison is inverted and
  replaced Python controls drop out of Flet's weak session index).
"""

import asyncio

import flet as ft
import msgpack
import pytest
from flet.controls.base_control import BaseControl
from flet.messaging.connection import Connection
from flet.messaging.protocol import (
    Message,
    MessageAction,
    configure_encode_object_for_msgpack,
)
from flet.messaging.session import Session
from flet.pubsub.pubsub_hub import PubSubHub


class _FakeConnection(Connection):
    def __init__(self):
        super().__init__()
        self.messages: list[Message] = []
        self.pubsubhub = PubSubHub()

    def send_message(self, message):
        self.messages.append(message)


def _wire(obj):
    encoder = configure_encode_object_for_msgpack(BaseControl)
    packed = msgpack.packb(obj, default=encoder, use_bin_type=True)
    return msgpack.unpackb(packed, raw=False, strict_map_key=False)


def _control_ids(obj) -> list[int]:
    found = []
    if isinstance(obj, dict):
        if "_c" in obj and "_i" in obj:
            found.append(obj["_i"])
        for value in obj.values():
            found.extend(_control_ids(value))
    elif isinstance(obj, list):
        for value in obj:
            found.extend(_control_ids(value))
    return found


@pytest.mark.asyncio
async def test_mount_patches_clicks_and_resize_reach_mounted_controls():
    from components.player.immersive_player import ImmersivePlayer

    conn = _FakeConnection()
    conn.loop = asyncio.get_running_loop()
    session = Session(conn)
    page = session.page
    page.platform = ft.PagePlatform.ANDROID
    page.width = 360
    page.height = 800

    player = ImmersivePlayer(
        resource="https://cdn.example/live/master.m3u8",
        title="A very long title that must ellipsize and reflow",
        show_favorite=True,
    )
    page.views[0].controls.append(player)
    try:
        # During get_page_patch, did_mount runs before the register response
        # is queued; no patch may be emitted synchronously.
        raw_patch = session.get_page_patch()
        assert conn.messages == []
        initial = _wire(raw_patch)
        control_ids = _control_ids(initial)
        assert len(control_ids) == len(set(control_ids))

        # Wait for the deferred post-mount title patch.
        await asyncio.sleep(0.2)
        mobile = player._control_variants[0]
        desktop = player._control_variants[1]
        mount_patches = list(conn.messages)
        assert {m.action for m in mount_patches} == {MessageAction.PATCH_CONTROL}
        assert {m.body.id for m in mount_patches} == {
            mobile["title_slot"]._i,
            desktop["title_slot"]._i,
        }
        for message in mount_patches:
            body = _wire(message.body)
            assert any(op[2] == "width" and op[3] == 160.0 for op in body["patch"][1:])

        # A click on the visible Android variant reaches Python and is not
        # rejected as detached or stale.
        clicked = []

        async def fake_open_settings():
            clicked.append(True)

        player._open_player_settings = fake_open_settings
        await session.dispatch_event(mobile["settings_btn"]._i, "click", None)
        await asyncio.sleep(0.05)
        assert clicked == [True]

        # Direct chip reveal patches target each unique variant control and
        # introduces the Row/Text/Icon controls exactly once.
        conn.messages.clear()
        player._variants_cache = [
            {"index": 0, "label": "720p", "resolution": "1280x720"},
            {"index": 1, "label": "1080p", "resolution": "1920x1080"},
        ]
        player._apply_probed_stream_options()
        reveal_patches = list(conn.messages)
        assert {m.body.id for m in reveal_patches} == {
            mobile["quality_btn"]._i,
            desktop["quality_btn"]._i,
        }
        added_ids = []
        for message in reveal_patches:
            body = _wire(message.body)
            added_ids.extend(_control_ids(body["patch"]))
        assert len(added_ids) == 6
        assert len(added_ids) == len(set(added_ids))
        for variant in (mobile, desktop):
            for name in ("quality_btn", "quality_row", "quality_text"):
                control = variant[name]
                assert session.index.get(control._i) is control
                assert control.page is page

        # A label change patches the already-mounted Text controls directly.
        conn.messages.clear()
        player._current_variant = 0
        player._apply_probed_stream_options()
        assert {m.body.id for m in conn.messages} == {
            mobile["quality_text"]._i,
            desktop["quality_text"]._i,
        }

        # Rotation/resize updates both title slots to the landscape width.
        conn.messages.clear()
        session.apply_patch(page._i, {"width": 800, "height": 400})
        await session.dispatch_event(page._i, "resize", {"width": 800, "height": 400})
        await asyncio.sleep(0.2)
        slot_messages = [
            m
            for m in conn.messages
            if m.body.id in {mobile["title_slot"]._i, desktop["title_slot"]._i}
        ]
        assert len(slot_messages) == 2
        for message in slot_messages:
            body = _wire(message.body)
            assert any(op[2] == "width" and op[3] == 600.0 for op in body["patch"][1:])
        assert len(vars(page).get("_resize_listeners", [])) == 1
    finally:
        # Unmounting restores the page resize listeners and cancels tasks.
        page.views[0].controls.clear()
        session.patch_control(page.views[0])
        assert vars(page).get("_resize_listeners", []) == []
