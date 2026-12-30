"""Control builders for ImmersivePlayer.

IMPORTANT: ``AdaptiveVideoControls`` carries both a mobile (``material``) and a
desktop (``material_desktop``) control tree. Flet Dart recursively converts
each serialized control map into a separate Dart ``Control`` object keyed by
``_i`` and keeps only the last occurrence in ``controlsIndex``. Reusing the
same Python control object in both trees therefore creates duplicate Dart
objects with the same ID: Android renders the mobile duplicate while all later
``.update()`` patches hit the hidden desktop duplicate. Every variant MUST be
built from fresh control instances here.
"""

import flet as ft
import flet_video as fv

from core.state import state
from core.theme import AppColors
from utils.favorites import toggle_favorite


def _title_width(player_inst) -> float:
    width = 140.0
    get_title_width = getattr(player_inst, "_title_slot_width", None)
    if callable(get_title_width):
        try:
            candidate = get_title_width()
            if isinstance(candidate, (int, float)) and candidate > 0:
                width = float(candidate)
        except Exception:
            pass
    return width


def _toggle_favorite_ui(player_inst, clicked_btn) -> None:
    from utils.notifications import notify

    new_fav = not bool(clicked_btn.data)
    if new_fav:
        notify("⭐ Added to Favorites")
    else:
        notify("Removed from Favorites")

    # Audio confirmation: unlike the toast chip, sound survives native
    # fullscreen (Android phone and TV only; desktop is a no-op).
    from utils.sfx import play_click

    play_click()

    # Call the async db save in background
    toggle_favorite(player_inst.resource, state)

    buttons = []
    for variant in getattr(player_inst, "_control_variants", None) or []:
        btn = variant.get("fav_btn")
        if btn is not None:
            buttons.append(btn)
    if not any(btn is clicked_btn for btn in buttons):
        buttons.append(clicked_btn)

    for btn in buttons:
        btn.data = new_fav
        btn.icon = ft.Icons.STAR_ROUNDED if new_fav else ft.Icons.STAR_BORDER_ROUNDED
        btn.icon_color = AppColors.PRIMARY if new_fav else ft.Colors.WHITE
        btn.tooltip = "Remove from Favorites" if new_fav else "Add to Favorites"
        try:
            btn.update()
        except Exception:
            pass


def _build_controls_variant(player_inst, *, desktop: bool) -> dict:
    """Build one independent set of controls for a single platform variant."""
    try:
        speed_label = f"{player_inst._speeds[player_inst._speed_idx]}x"
    except Exception:
        speed_label = "1.0x"
    speed_text = ft.Text(
        speed_label,
        size=11,
        color=ft.Colors.WHITE,
        weight=ft.FontWeight.W_600,
    )
    speed_container = ft.Container(
        content=speed_text,
        padding=ft.Padding(6, 3, 6, 3),
        border_radius=4,
        ink=True,
        on_click=lambda e: player_inst.page.run_task(player_inst._cycle_speed),
        # Hidden until duration metadata arrives: live streams never get a
        # duration, so the chip never appears for a channel.
        visible=getattr(player_inst, "speed_available", True),
    )
    speed_container.tab_index = 0

    btn_style = ft.ButtonStyle(
        padding=ft.Padding(0, 0, 0, 0),
        visual_density=ft.VisualDensity.COMPACT,
    )

    back_btn = ft.IconButton(
        icon=ft.Icons.ARROW_BACK_IOS_NEW_ROUNDED,
        icon_color=ft.Colors.WHITE,
        icon_size=20,
        padding=0,
        visual_density=ft.VisualDensity.COMPACT,
        style=btn_style,
        tooltip="Back",
        on_click=lambda e: player_inst.page.run_task(player_inst._on_back, e),
    )

    title_text = ft.Text(
        player_inst.title or "Now Playing",
        color=ft.Colors.WHITE,
        weight=ft.FontWeight.W_500,
        max_lines=1,
        overflow=ft.TextOverflow.ELLIPSIS,
    )

    # In-player toast chip. It lives INSIDE the video controls because the
    # fullscreen route (pushed by media_kit on the root navigator, above the
    # whole Flet page tree) re-renders these same controls — the only Flet
    # surface visible in fullscreen. Overlays placed next to the Video in a
    # Stack are covered in fullscreen; this chip is not.
    toast_text = ft.Text(
        "",
        color=ft.Colors.WHITE,
        size=13,
        weight=ft.FontWeight.W_500,
        max_lines=1,
        overflow=ft.TextOverflow.ELLIPSIS,
    )
    toast_chip = ft.Container(
        content=toast_text,
        bgcolor=ft.Colors.with_opacity(0.85, ft.Colors.BLACK),
        border_radius=8,
        padding=ft.Padding(12, 6, 12, 6),
        visible=False,
    )

    # Toast overlays the title slot so it needs no extra bar width. The title
    # slot gets a bounded width so TextOverflow.ELLIPSIS actually truncates
    # and reflows when width patches arrive on fullscreen/resize.
    title_slot = ft.Container(
        width=_title_width(player_inst),
        clip_behavior=ft.ClipBehavior.HARD_EDGE,
        alignment=ft.Alignment.CENTER_LEFT,
        content=ft.Stack(
            controls=[title_text, toast_chip],
            alignment=ft.Alignment.CENTER_LEFT,
        ),
    )

    # Quality chip (in bottom controls before speed): appears once stream
    # options are detected. Opening it uses the same Player Settings dialog
    # as the settings button — one quality/audio surface, not a second modal.
    quality_text = ft.Text(
        "Auto",
        size=11,
        color=ft.Colors.WHITE,
        weight=ft.FontWeight.W_600,
        max_lines=1,
        overflow=ft.TextOverflow.ELLIPSIS,
    )
    quality_row = ft.Row(
        controls=[
            ft.Icon(ft.Icons.HIGH_QUALITY, size=14, color=ft.Colors.WHITE),
            quality_text,
        ],
        spacing=2,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
        tight=True,
    )
    quality_btn = ft.Container(
        content=None,
        padding=0,
        border_radius=4,
        ink=True,
        tooltip="Quality",
        on_click=lambda e: player_inst.page.run_task(player_inst._open_player_settings),
    )

    # Audio track chip (before speed, next to quality): appears when the
    # stream has multiple selectable audio renditions. Opens the same
    # Player Settings dialog.
    audio_text = ft.Text(
        "Audio",
        size=11,
        color=ft.Colors.WHITE,
        weight=ft.FontWeight.W_600,
        max_lines=1,
        overflow=ft.TextOverflow.ELLIPSIS,
    )
    audio_row = ft.Row(
        controls=[
            ft.Icon(ft.Icons.AUDIOTRACK_ROUNDED, size=14, color=ft.Colors.WHITE),
            audio_text,
        ],
        spacing=2,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
        tight=True,
    )
    audio_btn = ft.Container(
        content=None,
        padding=0,
        border_radius=4,
        ink=True,
        tooltip="Audio Track",
        on_click=lambda e: player_inst.page.run_task(player_inst._open_player_settings),
    )

    # In-player Favorite Star Button — hidden for deep-link plays
    show_fav = getattr(player_inst, "show_favorite_button", True)
    fav_btn = None
    if show_fav:
        is_fav = player_inst.resource in (state.favorites or [])
        fav_btn = ft.IconButton(
            icon=(ft.Icons.STAR_ROUNDED if is_fav else ft.Icons.STAR_BORDER_ROUNDED),
            icon_color=AppColors.PRIMARY if is_fav else ft.Colors.WHITE,
            icon_size=18,
            padding=0,
            visual_density=ft.VisualDensity.COMPACT,
            style=btn_style,
            tooltip="Remove from Favorites" if is_fav else "Add to Favorites",
            data=is_fav,
        )
        fav_btn.on_click = lambda e, btn=fav_btn: _toggle_favorite_ui(player_inst, btn)

    sub_btn = ft.IconButton(
        icon=ft.Icons.SUBTITLES_ROUNDED,
        icon_color=ft.Colors.WHITE,
        icon_size=18,
        padding=0,
        visual_density=ft.VisualDensity.COMPACT,
        style=btn_style,
        tooltip="Subtitles",
        on_click=lambda e: player_inst.page.run_task(player_inst._pick_subtitles),
    )

    camera_btn = ft.IconButton(
        icon=ft.Icons.CAMERA_ALT_ROUNDED,
        icon_color=ft.Colors.WHITE,
        icon_size=18,
        padding=0,
        visual_density=ft.VisualDensity.COMPACT,
        style=btn_style,
        tooltip="Take Snapshot",
        on_click=lambda e: player_inst.page.run_task(player_inst._take_screenshot),
    )

    settings_btn = ft.IconButton(
        icon=ft.Icons.SETTINGS_ROUNDED,
        icon_color=ft.Colors.WHITE,
        icon_size=18,
        padding=0,
        visual_density=ft.VisualDensity.COMPACT,
        style=btn_style,
        tooltip="Player & Snapshot Settings",
        on_click=lambda e: player_inst.page.run_task(player_inst._open_player_settings),
    )

    # Android Picture-in-Picture (mobile controls only). The slot stays in
    # the bar as an empty zero-size Container until support is confirmed;
    # filling/clearing ``slot.content`` patches the mounted Container in
    # place (same pattern as the quality/audio chips), so a late Android
    # activity check can reveal the button without rebuilding controls.
    pip_btn = None
    pip_slot = None
    if not desktop:
        pip_available = bool(getattr(player_inst, "pip_available", False))
        pip_btn = ft.IconButton(
            icon=ft.Icons.PICTURE_IN_PICTURE,
            icon_color=ft.Colors.WHITE,
            icon_size=18,
            padding=0,
            visual_density=ft.VisualDensity.COMPACT,
            style=btn_style,
            tooltip="Picture-in-Picture",
            disabled=not pip_available,
            on_click=lambda e: player_inst.page.run_task(player_inst.enter_pip),
        )
        pip_slot = ft.Container(
            content=pip_btn if pip_available else None,
            padding=0,
        )

    if desktop:
        bar = fv.MaterialDesktopVideoControls(
            visible_on_mount=True,
            display_seek_bar=True,
            modify_volume_on_scroll=True,
            toggle_fullscreen_on_double_press=False,
            play_and_pause_on_tap=False,
            hide_mouse_on_controls_removal=False,
            button_bar_button_size=18.0,
            primary_button_bar=[
                fv.VideoSpacer(flex=2),
                fv.VideoPlayOrPauseButton(icon_size=32.0),
                fv.VideoSpacer(flex=2),
            ],
            top_button_bar=[
                back_btn,
                title_slot,
                fv.VideoSpacer(),
                *([fav_btn] if fav_btn is not None else []),
                camera_btn,
                settings_btn,
            ],
            bottom_button_bar=[
                fv.VideoVolumeButton(slider_width=80, icon_color=ft.Colors.WHITE),
                fv.VideoSpacer(),
                fv.VideoPositionIndicator(
                    text_style=ft.TextStyle(size=12, color=ft.Colors.WHITE),
                ),
                fv.VideoSpacer(),
                quality_btn,
                audio_btn,
                speed_container,
                sub_btn,
                fv.VideoFullscreenButton(icon_color=ft.Colors.WHITE, icon_size=18.0),
            ],
            seek_bar_position_color=AppColors.PRIMARY,
            seek_bar_buffer_color=ft.Colors.with_opacity(0.5, ft.Colors.WHITE),
            seek_bar_hover_height=8,
            volume_bar_active_color=AppColors.PRIMARY,
            controls_hover_duration=ft.Duration(seconds=4),
        )
    else:
        bar = fv.MaterialVideoControls(
            visible_on_mount=True,
            display_seek_bar=True,
            seek_on_double_tap=True,
            seek_gesture=True,
            volume_gesture=True,
            brightness_gesture=True,
            speed_up_on_long_press=True,
            speed_up_factor=2.0,
            controls_transition_duration=ft.Duration(milliseconds=300),
            seek_bar_position_color=AppColors.PRIMARY,
            button_bar_button_color=ft.Colors.WHITE,
            button_bar_button_size=18.0,
            primary_button_bar=[
                fv.VideoSpacer(flex=2),
                fv.VideoPlayOrPauseButton(icon_size=48.0),
                fv.VideoSpacer(flex=2),
            ],
            top_button_bar_margin=ft.Margin(16, 35, 16, 0),
            top_button_bar=[
                back_btn,
                title_slot,
                fv.VideoSpacer(),
                *([fav_btn] if fav_btn is not None else []),
                camera_btn,
                settings_btn,
            ],
            bottom_button_bar=[
                fv.VideoPositionIndicator(
                    text_style=ft.TextStyle(size=12, color=ft.Colors.WHITE),
                ),
                fv.VideoSpacer(),
                quality_btn,
                audio_btn,
                speed_container,
                sub_btn,
                *([pip_slot] if pip_slot is not None else []),
                fv.VideoFullscreenButton(icon_color=ft.Colors.WHITE, icon_size=18.0),
            ],
        )

    return {
        "desktop": desktop,
        "bar": bar,
        "speed_container": speed_container,
        "speed_text": speed_text,
        "back_btn": back_btn,
        "title_text": title_text,
        "toast_text": toast_text,
        "toast_chip": toast_chip,
        "title_slot": title_slot,
        "quality_btn": quality_btn,
        "quality_row": quality_row,
        "quality_text": quality_text,
        "audio_btn": audio_btn,
        "audio_row": audio_row,
        "audio_text": audio_text,
        "fav_btn": fav_btn,
        "camera_btn": camera_btn,
        "sub_btn": sub_btn,
        "settings_btn": settings_btn,
        "pip_btn": pip_btn,
        "pip_slot": pip_slot,
    }


def build_player_controls(player_inst) -> fv.AdaptiveVideoControls:
    """Build adaptive player controls with distinct control IDs per variant."""
    variants = [
        _build_controls_variant(player_inst, desktop=False),
        _build_controls_variant(player_inst, desktop=True),
    ]
    player_inst._control_variants = variants

    # Keep the established attribute names pointing at the primary (mobile)
    # variant for callers/tests; all updates iterate _control_variants.
    primary = variants[0]
    for attr in (
        "speed_container",
        "speed_text",
        "title_text",
        "toast_chip",
        "toast_text",
        "title_slot",
        "quality_btn",
        "quality_row",
        "quality_text",
        "audio_btn",
        "audio_row",
        "audio_text",
        "fav_btn",
        "camera_btn",
        "sub_btn",
        "settings_btn",
        "pip_btn",
        "pip_slot",
    ):
        setattr(player_inst, attr, primary.get(attr))

    return fv.AdaptiveVideoControls(
        material=variants[0]["bar"],
        material_desktop=variants[1]["bar"],
    )
