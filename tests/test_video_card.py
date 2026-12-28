"""Tests for VideoCard component."""

import flet as ft
from flet_tree import walk_buttons, walk_texts

from components.video_card import VideoCard
from services.local_scanner import LocalVideo


def _frame(card):
    return next(iter(walk_buttons(card)))


def test_video_card_is_a_focusable_filled_button():
    video = LocalVideo(name="test.mp4", path="/path/test.mp4", size=1024)
    card = VideoCard(video=video, on_play=lambda p: None)
    assert isinstance(card, ft.Stack)
    assert isinstance(_frame(card), ft.FilledButton)


def test_video_card_shows_name():
    video = LocalVideo(name="My Movie.mkv", path="/path/movie.mkv", size=2048000)
    card = VideoCard(video=video, on_play=lambda p: None)
    texts = list(walk_texts(card))
    assert any("My Movie" in (t.value or "") for t in texts)


def test_video_card_fires_on_play():
    fired = []
    video = LocalVideo(name="test.mp4", path="/path/test.mp4")
    card = VideoCard(video=video, on_play=lambda p: fired.append(p))
    _frame(card).on_click(None)
    assert fired == ["/path/test.mp4"]


def test_video_card_thumbnail_fills_the_card():
    video = LocalVideo(
        name="Movie.mp4",
        path="/videos/Movie.mp4",
        size=1024 * 1024,
        duration="01:42:10",
        width=1920,
        height=1080,
        thumbnail="/cache/thumb.jpg",
    )
    played = []
    card = VideoCard(video=video, on_play=played.append, on_delete=lambda v: None)
    images = [c for c in _walk(card) if isinstance(c, ft.Image)]
    assert images and images[0].src == "/cache/thumb.jpg"
    assert images[0].fit == ft.BoxFit.COVER
    assert images[0].expand is True
    texts = [t.value for t in walk_texts(card)]
    assert any("01:42:10" in (v or "") for v in texts)
    assert any("MB" in (v or "") for v in texts)
    assert any("1920x1080" in (v or "") for v in texts)
    # Options are a top-right PopupMenuButton with Play + Delete, placed as
    # a Stack sibling outside the play button (house episode-card anatomy).
    popup = next(c for c in _walk(card) if isinstance(c, ft.PopupMenuButton))
    assert [item.content for item in popup.items] == ["Play", "Delete"]
    assert isinstance(card, ft.Stack)
    assert isinstance(card.controls[0], ft.FilledButton)
    assert popup not in _walk(card.controls[0])
    _frame(card).on_click(None)
    assert played == ["/videos/Movie.mp4"]


def test_video_card_portrait_frame_and_frosted_mismatch():
    from components.video_card import _media, folder_grid_mode

    video = LocalVideo(
        name="Vertical.mp4",
        path="/videos/Vertical.mp4",
        width=1080,
        height=1920,
        thumbnail="/cache/vertical.jpg",
    )
    card = VideoCard(
        video=video,
        on_play=lambda p: None,
        on_delete=lambda v: None,
        mode="portrait",
    )
    frame = _frame(card)
    assert frame.content.aspect_ratio == 0.67
    assert frame.style.padding == ft.Padding.all(8)

    # A portrait video's thumbnail does not fit a landscape cell: the media
    # stack uses the frosted-fill CONTAIN layer instead of cropping it.
    landscape = _media(video, "landscape")
    assert isinstance(landscape, ft.Stack)
    images = [c for c in _walk(landscape) if isinstance(c, ft.Image)]
    assert any(c.fit == ft.BoxFit.CONTAIN for c in images)
    assert any(getattr(c, "blur", 0) == 18 for c in _walk(landscape))

    portrait_folder = [
        LocalVideo(name=f"p{i}.mp4", path=f"/p{i}", width=1080, height=1920)
        for i in range(3)
    ]
    assert folder_grid_mode(portrait_folder) == "portrait"
    landscape_folder = [
        LocalVideo(name=f"l{i}.mp4", path=f"/l{i}", width=1920, height=1080)
        for i in range(3)
    ]
    assert folder_grid_mode(landscape_folder) == "landscape"


def test_video_card_menu_callbacks():
    video = LocalVideo(name="a.mp4", path="/videos/a.mp4")
    played, deleted = [], []
    card = VideoCard(video=video, on_play=played.append, on_delete=deleted.append)
    popup = next(c for c in _walk(card) if isinstance(c, ft.PopupMenuButton))
    popup.items[0].on_click(None)
    popup.items[1].on_click(None)
    assert played == ["/videos/a.mp4"]
    assert deleted == [video]


def _walk(control, seen=None):
    if seen is None:
        seen = set()
    if control is None or id(control) in seen:
        return []
    seen.add(id(control))
    found = [control]
    for attr in ("content", "controls", "error_content"):
        child = getattr(control, attr, None)
        if isinstance(child, (list, tuple)):
            for item in child:
                found.extend(_walk(item, seen))
        elif child is not None:
            found.extend(_walk(child, seen))
    return found
