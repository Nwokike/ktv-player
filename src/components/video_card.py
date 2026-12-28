"""VideoCard — full-bleed local video artwork tile.

Mirrors the house artwork-card anatomy: a focusable card frame with
full-bleed media (or a designed typographic fallback), a bottom scrim with
title/metadata, a centered play glyph, and a top-right overflow menu that is
a Stack sibling of the play button (never nested inside it, so the menu
stays tappable and reachable by D-pad). Portrait and landscape frames follow
the video's real shape; mismatched thumbnails use the frosted-fill panel so
the image is shown, never cut in half.
"""

import os
import re
from collections.abc import Callable

import flet as ft
from flet import Control

from components.focus_styles import attach_focus_pop, card_button_style
from core.theme import AppColors
from core.utils import compact_label
from services.local_scanner import LocalVideo

LANDSCAPE = "landscape"
PORTRAIT = "portrait"

CARD_ASPECT_LANDSCAPE = 1.67
CARD_ASPECT_PORTRAIT = 0.67
FILL_TOLERANCE = 0.25
FROSTED_BLUR = 18
FROSTED_SCRIM_OPACITY = 0.45

_ratio_cache: dict[tuple[str, float], float | None] = {}


def _aspect_for(mode: str) -> float:
    return CARD_ASPECT_LANDSCAPE if mode == LANDSCAPE else CARD_ASPECT_PORTRAIT


def _format_size(size_bytes: int) -> str:
    """Format bytes into human-readable size."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


def _monogram(name: str) -> str:
    """One or two initials from a filename, without its extension."""
    stem = name.rsplit(".", 1)[0] if "." in name else name
    words = [w for w in re.split(r"[^0-9A-Za-z]+", stem) if w]
    if not words:
        return ""
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[1][0]).upper()


def _sniff_dimensions(buf: bytes) -> tuple[int, int] | None:
    """(width, height) from a JPEG/PNG/WebP/GIF header; None if unreadable."""
    if len(buf) >= 24 and buf[:8] == b"\x89PNG\r\n\x1a\n":
        return int.from_bytes(buf[16:20], "big"), int.from_bytes(buf[20:24], "big")
    if len(buf) >= 4 and buf[:2] == b"\xff\xd8":
        i = 2
        while i + 4 <= len(buf):
            if buf[i] != 0xFF:
                i += 1
                continue
            marker = buf[i + 1]
            if marker == 0xFF:
                i += 1
                continue
            if marker == 0x01 or 0xD0 <= marker <= 0xD9:
                i += 2
                continue
            seg_len = int.from_bytes(buf[i + 2 : i + 4], "big")
            if marker in (
                0xC0,
                0xC1,
                0xC2,
                0xC3,
                0xC5,
                0xC6,
                0xC7,
                0xC9,
                0xCA,
                0xCB,
                0xCD,
                0xCE,
                0xCF,
            ) and i + 9 <= len(buf):
                height = int.from_bytes(buf[i + 5 : i + 7], "big")
                width = int.from_bytes(buf[i + 7 : i + 9], "big")
                return width, height
            if marker == 0xDA:
                return None
            i += 2 + seg_len
    return None


def _video_ratio(video: LocalVideo) -> float | None:
    """Aspect ratio from MediaStore metadata, else sniffed from the thumbnail."""
    try:
        width = int(getattr(video, "width", 0) or 0)
        height = int(getattr(video, "height", 0) or 0)
        if width > 0 and height > 0:
            return width / height
    except (TypeError, ValueError):
        pass
    thumb = getattr(video, "thumbnail", "") or ""
    if not thumb:
        return None
    try:
        mtime = os.path.getmtime(thumb)
    except OSError:
        mtime = 0.0
    key = (thumb, mtime)
    if key in _ratio_cache:
        return _ratio_cache[key]
    ratio = None
    try:
        with open(thumb, "rb") as handle:
            dims = _sniff_dimensions(handle.read(65536))
        if dims and dims[0] > 0 and dims[1] > 0:
            ratio = dims[0] / dims[1]
    except OSError:
        ratio = None
    _ratio_cache[key] = ratio
    return ratio


def folder_grid_mode(videos: list[LocalVideo]) -> str:
    """Pick portrait or landscape for a folder from its videos' shapes.

    Uses the house rule: a 60% supermajority of parsed shapes; otherwise
    landscape stays the default.
    """
    shapes: list[str] = []
    for video in videos:
        ratio = _video_ratio(video)
        if ratio is None:
            continue
        if ratio > 1.15:
            shapes.append(LANDSCAPE)
        elif ratio < 0.87:
            shapes.append(PORTRAIT)
    if not shapes:
        return LANDSCAPE
    portrait = shapes.count(PORTRAIT)
    if portrait / len(shapes) >= 0.6 and portrait > shapes.count(LANDSCAPE):
        return PORTRAIT
    return LANDSCAPE


def _fallback_cover(video: LocalVideo, mode: str) -> Control:
    """Designed typographic cover when no frame thumbnail is available."""
    mono = _monogram(video.name)
    layers: list[Control] = [
        ft.Container(
            gradient=ft.LinearGradient(
                begin=ft.Alignment.TOP_LEFT,
                end=ft.Alignment.BOTTOM_RIGHT,
                colors=[
                    ft.Colors.with_opacity(0.16, AppColors.PRIMARY),
                    ft.Colors.TRANSPARENT,
                ],
            ),
            expand=True,
        ),
    ]
    if mode == LANDSCAPE:
        layers.append(
            ft.Container(
                alignment=ft.Alignment.CENTER,
                content=ft.Text(
                    mono or "\u2022",
                    size=64,
                    weight=ft.FontWeight.W_900,
                    color=ft.Colors.with_opacity(0.10, ft.Colors.ON_SURFACE),
                ),
            )
        )
        layers.append(
            ft.Container(
                alignment=ft.Alignment.BOTTOM_RIGHT,
                padding=ft.Padding.only(right=10, bottom=10),
                content=ft.Icon(
                    ft.Icons.MOVIE_FILTER_ROUNDED,
                    size=36,
                    color=ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE),
                ),
            )
        )
    else:
        tile = ft.Container(
            width=46,
            height=46,
            border_radius=14,
            bgcolor=ft.Colors.with_opacity(0.16, AppColors.PRIMARY),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.35, AppColors.PRIMARY)),
            alignment=ft.Alignment.CENTER,
            content=(
                ft.Text(
                    mono,
                    size=16,
                    weight=ft.FontWeight.W_800,
                    color=AppColors.PRIMARY,
                )
                if mono
                else ft.Icon(
                    ft.Icons.MOVIE_CREATION_OUTLINED,
                    size=20,
                    color=AppColors.PRIMARY,
                )
            ),
        )
        layers.append(
            ft.Container(
                alignment=ft.Alignment.TOP_CENTER,
                padding=ft.Padding.only(top=18),
                content=tile,
            )
        )
        layers.append(
            ft.Container(
                alignment=ft.Alignment.BOTTOM_RIGHT,
                padding=ft.Padding.only(right=10, bottom=10),
                content=ft.Icon(
                    ft.Icons.MOVIE_FILTER_ROUNDED,
                    size=36,
                    color=ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE),
                ),
            )
        )
    return ft.Container(
        content=ft.Stack(controls=layers, expand=True),
        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
        expand=True,
    )


def _media(video: LocalVideo, mode: str) -> Control:
    """Full-bleed thumbnail, frosted mismatch fill, or designed fallback."""
    fallback = _fallback_cover(video, mode)
    if not video.thumbnail:
        return fallback
    ratio = _video_ratio(video)
    cell = _aspect_for(mode)
    fills = ratio is None or abs(ratio - cell) / cell <= FILL_TOLERANCE
    if fills:
        return ft.Image(
            src=video.thumbnail,
            fit=ft.BoxFit.COVER,
            expand=True,
            error_content=fallback,
        )
    return ft.Stack(
        controls=[
            ft.Image(
                src=video.thumbnail,
                fit=ft.BoxFit.COVER,
                expand=True,
                error_content=fallback,
            ),
            ft.Container(blur=FROSTED_BLUR, expand=True),
            ft.Container(
                bgcolor=ft.Colors.with_opacity(FROSTED_SCRIM_OPACITY, ft.Colors.BLACK),
                expand=True,
            ),
            ft.Container(
                content=ft.Image(
                    src=video.thumbnail,
                    fit=ft.BoxFit.CONTAIN,
                    expand=True,
                    error_content=fallback,
                ),
                alignment=ft.Alignment.CENTER,
                padding=12,
                expand=True,
            ),
        ],
        expand=True,
    )


def _facts(video: LocalVideo) -> str:
    parts: list[str] = []
    if video.duration:
        parts.append(compact_label(video.duration, 16))
    width = int(getattr(video, "width", 0) or 0)
    height = int(getattr(video, "height", 0) or 0)
    if width > 0 and height > 0:
        parts.append(f"{width}x{height}")
    if video.size:
        parts.append(_format_size(video.size))
    if not parts and "." in video.name:
        ext = video.name.rsplit(".", 1)[-1].strip().upper()
        if 1 < len(ext) <= 5:
            parts.append(ext)
    return " \u2022 ".join(parts)


def _overflow_menu(
    video: LocalVideo,
    on_play: Callable[[str], None],
    on_delete: Callable[[LocalVideo], None] | None,
    on_menu: Callable[[LocalVideo], None] | None,
) -> Control:
    items: list[ft.PopupMenuItem] = [
        ft.PopupMenuItem(
            content="Play",
            icon=ft.Icons.PLAY_CIRCLE_FILL_ROUNDED,
            height=40,
            on_click=lambda e: on_play(video.path),
        )
    ]
    if on_delete is not None:
        items.append(
            ft.PopupMenuItem(
                content="Delete",
                icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                height=40,
                on_click=lambda e: on_delete(video),
            )
        )
    elif on_menu is not None:
        items.append(
            ft.PopupMenuItem(
                content="Options",
                icon=ft.Icons.MORE_HORIZ_ROUNDED,
                height=40,
                on_click=lambda e: on_menu(video),
            )
        )
    return ft.Container(
        alignment=ft.Alignment.TOP_RIGHT,
        padding=ft.Padding.only(top=8, right=4),
        content=ft.PopupMenuButton(
            icon=ft.Icons.MORE_VERT_ROUNDED,
            icon_size=20,
            icon_color=ft.Colors.WHITE,
            menu_position=ft.PopupMenuPosition.UNDER,
            tooltip="Video options",
            items=items,
        ),
    )


def VideoCard(
    video: LocalVideo,
    on_play: Callable[[str], None],
    on_long_press: Callable[[LocalVideo], None] | None = None,
    on_delete: Callable[[LocalVideo], None] | None = None,
    on_menu: Callable[[LocalVideo], None] | None = None,
    mode: str = LANDSCAPE,
) -> Control:
    """Artwork card for one local video.

    The thumbnail (or designed fallback) fills the frame; a bottom scrim
    carries the filename and facts, a centered play glyph marks the primary
    action, and a top-right PopupMenuButton lists Play/Delete. Menu and play
    button are Stack siblings like the house episode cards.
    """
    facts = _facts(video)
    overlay: list[Control] = [
        ft.Container(
            gradient=ft.LinearGradient(
                begin=ft.Alignment.TOP_CENTER,
                end=ft.Alignment.BOTTOM_CENTER,
                colors=[
                    ft.Colors.TRANSPARENT,
                    ft.Colors.with_opacity(0.85, ft.Colors.BLACK),
                ],
            ),
            expand=True,
        ),
        ft.Container(
            alignment=ft.Alignment.CENTER,
            content=ft.Icon(
                ft.Icons.PLAY_CIRCLE_FILL_ROUNDED,
                size=48,
                color=ft.Colors.WHITE,
            ),
        ),
        ft.Container(
            alignment=ft.Alignment.BOTTOM_LEFT,
            padding=12,
            content=ft.Column(
                spacing=4,
                tight=True,
                controls=[
                    ft.Text(
                        video.name,
                        color=ft.Colors.WHITE,
                        weight=ft.FontWeight.BOLD,
                        size=14,
                        max_lines=2,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    *(
                        [
                            ft.Text(
                                facts,
                                size=12,
                                color=ft.Colors.with_opacity(0.7, ft.Colors.WHITE),
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            )
                        ]
                        if facts
                        else []
                    ),
                ],
            ),
        ),
    ]

    card_padding = 8 if mode == PORTRAIT else 4
    frame = attach_focus_pop(
        ft.FilledButton(
            key=ft.ValueKey(video.path),
            on_click=lambda e: on_play(video.path),
            style=card_button_style(padding=ft.Padding.all(card_padding), radius=16),
            content=ft.Container(
                content=ft.Stack(
                    controls=[_media(video, mode), *overlay],
                    expand=True,
                ),
                border_radius=12,
                clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                aspect_ratio=_aspect_for(mode),
            ),
        )
    )
    card = ft.Stack(
        controls=[
            frame,
            _overflow_menu(video, on_play, on_delete, on_menu),
        ],
        expand=True,
    )
    if on_long_press is None:
        return card
    return ft.GestureDetector(
        content=card,
        on_long_press=lambda e: on_long_press(video),
    )
