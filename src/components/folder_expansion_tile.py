"""FolderExpansionTile — expandable folder tile with incremental video loading.

@ft.component with use_state for expanded state and current page count.
When expanded, renders a responsive grid of full-bleed VideoCards (first
PAGE_SIZE items) plus a "Load more" button if there are more videos.
"""

from collections.abc import Callable

import flet as ft
from flet import Control

from components.video_card import VideoCard, folder_grid_mode
from core.constants import PAGE_SIZE
from core.theme import AppColors
from services.local_scanner import VideoFolder

# Two columns on a phone, three on a small tablet, four on a tablet and six
# on a TV/widescreen — the same 2/3/4/6 rhythm as the channel grid.
_VIDEO_CARD_COL = {"xs": 6, "sm": 4, "md": 3, "lg": 2, "xl": 2}


def _format_total_size(videos) -> str:
    total = sum(max(0, int(getattr(v, "size", 0) or 0)) for v in videos)
    if total <= 0:
        return ""
    if total < 1024 * 1024:
        return f"{total / 1024:.0f} KB"
    if total < 1024 * 1024 * 1024:
        return f"{total / (1024 * 1024):.1f} MB"
    return f"{total / (1024 * 1024 * 1024):.2f} GB"


@ft.component
def FolderExpansionTile(
    folder: VideoFolder,
    on_play: Callable[[str], None],
    is_custom: bool = False,
    on_remove_custom: Callable[[str], None] | None = None,
    on_long_press_video: Callable | None = None,
    on_video_menu: Callable | None = None,
    on_delete_video: Callable | None = None,
) -> Control:
    expanded, set_expanded = ft.use_state(False)
    count, set_count = ft.use_state(PAGE_SIZE)

    def _expand(e):
        set_expanded(not expanded)
        if not expanded:
            set_count(PAGE_SIZE)

    def _load_more(e):
        set_count(count + PAGE_SIZE)

    visible_videos = folder.videos[:count]
    total = len(folder.videos)
    total_size = _format_total_size(folder.videos)
    mode = folder_grid_mode(folder.videos)

    facts = f"{total} video{'s' if total != 1 else ''}"
    if total_size:
        facts = f"{facts} \u2022 {total_size}"
    if is_custom:
        header_subtitle = f"{facts} \u2022 {folder.path}"
    else:
        header_subtitle = facts

    preview = next((v.thumbnail for v in folder.videos if v.thumbnail), "")
    fallback_icon = ft.Icon(
        ft.Icons.VIDEO_LIBRARY_ROUNDED
        if not is_custom
        else ft.Icons.FOLDER_SPECIAL_ROUNDED,
        size=22,
        color=AppColors.PRIMARY,
    )
    leading: Control = ft.Container(
        width=42,
        height=42,
        border_radius=12,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        bgcolor=ft.Colors.with_opacity(0.15, AppColors.PRIMARY),
        alignment=ft.Alignment.CENTER,
        content=(
            ft.Image(
                src=preview,
                width=42,
                height=42,
                fit=ft.BoxFit.COVER,
                error_content=fallback_icon,
            )
            if preview
            else fallback_icon
        ),
    )
    header = ft.Container(
        border_radius=16,
        bgcolor=ft.Colors.with_opacity(0.045, ft.Colors.ON_SURFACE),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.09, ft.Colors.ON_SURFACE)),
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        content=ft.ListTile(
            leading=leading,
            title=ft.Text(
                folder.name,
                size=15,
                weight=ft.FontWeight.W_700,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
            ),
            subtitle=ft.Text(
                header_subtitle,
                size=11,
                color=ft.Colors.ON_SURFACE_VARIANT,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
            ),
            trailing=ft.Row(
                tight=True,
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=8, vertical=3),
                        border_radius=9,
                        bgcolor=ft.Colors.with_opacity(0.12, AppColors.PRIMARY),
                        content=ft.Text(
                            str(total),
                            size=10,
                            weight=ft.FontWeight.W_700,
                            color=AppColors.PRIMARY,
                        ),
                    ),
                    ft.Icon(
                        ft.Icons.EXPAND_LESS_ROUNDED
                        if expanded
                        else ft.Icons.EXPAND_MORE_ROUNDED,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                ],
            ),
            on_click=_expand,
        ),
    )

    if not expanded:
        return ft.Container(content=header, padding=ft.Padding.symmetric(vertical=4))

    items: list[Control] = [header]

    if is_custom and on_remove_custom:
        remove_btn = ft.Container(
            content=ft.TextButton(
                "Remove Custom Folder",
                icon=ft.Icons.DELETE_OUTLINE,
                icon_color=ft.Colors.RED_400,
                style=ft.ButtonStyle(color=ft.Colors.RED_400),
                on_click=lambda _: on_remove_custom(folder.path),
            ),
            padding=ft.Padding.only(left=12, top=2),
        )
        items.append(remove_btn)

    grid = ft.Container(
        padding=ft.Padding.only(left=2, right=2, top=10, bottom=4),
        content=ft.ResponsiveRow(
            controls=[
                ft.Container(
                    col=_VIDEO_CARD_COL,
                    content=VideoCard(
                        v,
                        on_play=on_play,
                        on_long_press=on_long_press_video,
                        on_delete=on_delete_video,
                        on_menu=on_video_menu,
                        mode=mode,
                    ),
                )
                for v in visible_videos
            ],
            spacing=12,
            run_spacing=12,
        ),
    )
    items.append(grid)

    if count < total:
        remaining = total - count
        items.append(
            ft.Container(
                content=ft.OutlinedButton(
                    content=ft.Text(f"Load more ({remaining} remaining)"),
                    on_click=_load_more,
                ),
                alignment=ft.Alignment.CENTER,
                padding=10,
            )
        )

    return ft.Container(
        content=ft.Column(items, spacing=2),
        padding=ft.Padding.symmetric(vertical=4),
    )
