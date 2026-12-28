"""Event handlers for ImmersivePlayer."""

import logging
import re

import flet as ft

from core.constants import STREAM_RECONNECT_MAX

logger = logging.getLogger(__name__)


def format_subtitle_delay(seconds: float) -> str:
    """Human-readable subtitle delay, e.g. +0.5s / -0.1s / 0.0s."""
    try:
        value = round(float(seconds), 1)
    except (TypeError, ValueError):
        value = 0.0
    if abs(value) < 0.05:
        return "0.0s"
    return f"{value:+.1f}s"


async def cycle_speed(player_inst):
    """Cycle playback speed between 0.5x, 1.0x, 1.25x, 1.5x, 2.0x.

    Refuses on a live stream: playback rate on content with no seekable
    timeline does nothing useful and desyncs a live edge.
    """
    if not getattr(player_inst, "speed_available", True):
        from utils.notifications import notify

        notify("Playback speed isn't available on live channels")
        return
    player_inst._speed_idx = (player_inst._speed_idx + 1) % len(player_inst._speeds)
    rate = player_inst._speeds[player_inst._speed_idx]
    player_inst.video.playback_rate = rate
    texts = []
    variants = getattr(player_inst, "_control_variants", None)
    if isinstance(variants, (list, tuple)):
        for variant in variants:
            text = variant.get("speed_text")
            if text is not None:
                texts.append(text)
    if not texts and hasattr(player_inst, "speed_text"):
        texts.append(player_inst.speed_text)
    try:
        player_inst.video.update()
    except Exception as ex:
        logger.warning("Failed to update speed UI: %s", ex)
    for text in texts:
        text.value = f"{rate}x"
        try:
            text.update()
        except Exception:
            pass


async def pick_subtitles(player_inst):
    """Open Subtitle Track selection dialog or FilePicker for .srt and .vtt subtitle files."""
    from flet import FilePicker, FilePickerFileType
    from flet_video import VideoSubtitleTrack

    from core.shared_services import get_shared
    from core.theme import AppColors

    if not hasattr(player_inst, "selected_subtitle"):
        player_inst.selected_subtitle = "auto"
    refresh_native = getattr(player_inst, "_refresh_native_tracks", None)
    if callable(refresh_native):
        try:
            await refresh_native()
        except Exception:
            pass

    active_sub = getattr(player_inst, "selected_subtitle", "auto")

    try:
        initial_delay = float(getattr(player_inst, "_subtitle_delay", 0.0) or 0.0)
    except (TypeError, ValueError):
        initial_delay = 0.0
    delay_text = ft.Text(
        f"Delay: {format_subtitle_delay(initial_delay)}",
        size=14,
        weight=ft.FontWeight.W_600,
        color=AppColors.PRIMARY,
    )

    def _compact_button_style():
        return ft.ButtonStyle(
            padding=ft.Padding(4, 0, 4, 0),
            visual_density=ft.VisualDensity.COMPACT,
        )

    def _show_delay(value):
        delay_text.value = f"Delay: {format_subtitle_delay(value)}"
        try:
            delay_text.update()
        except Exception:
            pass

    def _set_delay(value):
        setter = getattr(player_inst, "set_subtitle_delay", None)
        if callable(setter):
            _show_delay(setter(value))

    def _nudge_delay(delta):
        adjuster = getattr(player_inst, "adjust_subtitle_delay", None)
        if callable(adjuster):
            _show_delay(adjuster(delta))

    def _delay_button(label, delta):
        return ft.TextButton(
            label,
            on_click=lambda e, d=delta: _nudge_delay(d),
            style=_compact_button_style(),
        )

    async def _select_auto(e=None):
        apply = getattr(player_inst, "apply_subtitle", None)
        if callable(apply):
            apply("auto")
        else:
            player_inst.selected_subtitle = "auto"
            try:
                player_inst.video.subtitle_track = VideoSubtitleTrack.auto()
                player_inst.video.update()
            except Exception as ex:
                logger.warning("Auto subtitle selection failed: %s", ex)
        _close_dialog()

    async def _select_off(e=None):
        apply = getattr(player_inst, "apply_subtitle", None)
        if callable(apply):
            apply("off")
        else:
            player_inst.selected_subtitle = "off"
            try:
                player_inst.video.subtitle_track = VideoSubtitleTrack.none()
                player_inst.video.update()
            except Exception as ex:
                logger.warning("Disable subtitles failed: %s", ex)
        _close_dialog()

    async def _pick_local(e=None):
        _close_dialog()
        # One registered FilePicker per page (Flet 1.2 Services auto-register
        # on construction; keep one strong reference on the page).
        picker = get_shared(player_inst.page, "file_picker", FilePicker)
        try:
            files = await picker.pick_files(
                dialog_title="Select Subtitle File",
                file_type=FilePickerFileType.CUSTOM,
                allowed_extensions=["srt", "vtt"],
                allow_multiple=False,
            )
            if files and files[0].path:
                player_inst.selected_subtitle = "local"
                player_inst._subtitle_selection = "local"
                if hasattr(player_inst, "_cancel_embedded_subtitle"):
                    player_inst._cancel_embedded_subtitle()
                sub_path = files[0].path
                custom_track = VideoSubtitleTrack(
                    src=sub_path,
                    title=files[0].name,
                )
                player_inst.video.subtitle_track = custom_track
                player_inst.video.update()
        except Exception as ex:
            logger.warning("Local subtitle pick failed: %s", ex)

    def _close_dialog(e=None):
        try:
            dialog.open = False
            player_inst.page.update()
        except Exception:
            pass

    def _check_icon(is_active: bool):
        return (
            ft.Icon(ft.Icons.CHECK_ROUNDED, color=AppColors.PRIMARY)
            if is_active
            else None
        )

    async def _select_source_track(index: int):
        player_inst.apply_subtitle(index)
        _close_dialog()

    async def _select_embedded_track(track_id: str):
        apply = getattr(player_inst, "apply_embedded_subtitle", None)
        if callable(apply):
            try:
                await apply(track_id)
            except Exception as ex:
                logger.warning("Embedded subtitle select failed: %s", ex)
        _close_dialog()

    source_tiles = [
        ft.ListTile(
            leading=ft.Icon(ft.Icons.SUBTITLES_ROUNDED, size=20),
            title=ft.Text(
                track.get("title") or track.get("label") or f"Track {i + 1}",
                size=14,
                weight=ft.FontWeight.W_500,
            ),
            subtitle=ft.Text(
                track.get("language") or "Stream track",
                size=11,
                color=AppColors.grey_dim(),
            ),
            trailing=_check_icon(active_sub == i),
            on_click=lambda e, i=i: player_inst.page.run_task(_select_source_track, i),
        )
        for i, track in enumerate(getattr(player_inst, "subtitles", []) or [])
    ]
    embedded_id = getattr(player_inst, "_embedded_subtitle_id", None)
    embedded_tiles = [
        ft.ListTile(
            leading=ft.Icon(ft.Icons.SUBTITLES_ROUNDED, size=20),
            title=ft.Text(
                getattr(track, "title", None)
                or getattr(track, "language", None)
                or f"Embedded {getattr(track, 'id', '?')}",
                size=14,
                weight=ft.FontWeight.W_500,
            ),
            subtitle=ft.Text(
                getattr(track, "language", None)
                or getattr(track, "codec", None)
                or "Embedded track",
                size=11,
                color=AppColors.grey_dim(),
            ),
            trailing=_check_icon(
                active_sub == "embedded" and embedded_id == getattr(track, "id", None)
            ),
            on_click=lambda e, t=track: player_inst.page.run_task(
                _select_embedded_track, getattr(t, "id", "")
            ),
        )
        for track in (getattr(player_inst, "_native_subtitle_tracks", None) or [])
        if getattr(track, "id", None)
    ]

    dialog = ft.AlertDialog(
        title=ft.Text("Subtitles", size=15, weight=ft.FontWeight.W_700),
        content_padding=ft.Padding(0, 8, 0, 0),
        inset_padding=ft.Padding(20, 24, 20, 16),
        content=ft.Column(
            controls=[
                ft.Text(
                    "Subtitle Sync",
                    size=13,
                    weight=ft.FontWeight.W_600,
                    color=AppColors.PRIMARY,
                ),
                ft.Row(
                    controls=[
                        _delay_button("-0.5s", -0.5),
                        _delay_button("-0.1s", -0.1),
                        _delay_button("+0.1s", 0.1),
                        _delay_button("+0.5s", 0.5),
                    ],
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=0,
                ),
                ft.Row(
                    controls=[
                        delay_text,
                        ft.TextButton(
                            "Reset",
                            on_click=lambda e: _set_delay(0.0),
                            style=_compact_button_style(),
                        ),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    spacing=8,
                ),
                ft.Text(
                    "Negative shows earlier · Positive shows later",
                    size=11,
                    color=AppColors.grey_dim(),
                ),
                ft.Divider(height=8),
                ft.ListTile(
                    leading=ft.Icon(ft.Icons.SUBTITLES_ROUNDED, size=20),
                    title=ft.Text("Auto", size=14, weight=ft.FontWeight.W_500),
                    subtitle=ft.Text(
                        "Detect from stream", size=11, color=AppColors.grey_dim()
                    ),
                    trailing=_check_icon(active_sub == "auto"),
                    on_click=_select_auto,
                ),
                ft.ListTile(
                    leading=ft.Icon(ft.Icons.SUBTITLES_OFF_ROUNDED, size=20),
                    title=ft.Text("Off", size=14, weight=ft.FontWeight.W_500),
                    subtitle=ft.Text("Disabled", size=11, color=AppColors.grey_dim()),
                    trailing=_check_icon(active_sub == "off"),
                    on_click=_select_off,
                ),
                *source_tiles,
                *(
                    [
                        ft.Text(
                            "Embedded",
                            size=12,
                            weight=ft.FontWeight.W_600,
                            color=AppColors.PRIMARY,
                        ),
                        *embedded_tiles,
                    ]
                    if embedded_tiles
                    else []
                ),
                ft.ListTile(
                    leading=ft.Icon(ft.Icons.FOLDER_OPEN_ROUNDED, size=20),
                    title=ft.Text(
                        "Load Local File…", size=14, weight=ft.FontWeight.W_500
                    ),
                    subtitle=ft.Text(
                        "Select .srt or .vtt", size=11, color=AppColors.grey_dim()
                    ),
                    trailing=_check_icon(active_sub == "local"),
                    on_click=_pick_local,
                ),
            ],
            tight=True,
            spacing=2,
            scroll=ft.ScrollMode.AUTO,
        ),
        actions=[
            ft.TextButton("Cancel", on_click=_close_dialog),
        ],
        actions_alignment=ft.MainAxisAlignment.END,
    )

    try:
        player_inst.page.show_dialog(dialog)
    except Exception as ex:
        logger.warning("Failed to show subtitle options dialog: %s", ex)


def _list_attr(obj, name: str) -> list:
    """Read a list-valued player cache without trusting Mock truthiness."""
    value = getattr(obj, name, None)
    return list(value) if isinstance(value, (list, tuple)) else []


def _quality_choice_state(player_inst, variants, native_video):
    """Build (DropdownOption list, selected key) for HLS + native video tracks."""
    from core.utils import compact_label

    options: list[ft.DropdownOption] = []
    if variants:
        options.append(ft.DropdownOption(key="auto", text="Auto (Adaptive)"))
        for v in variants:
            idx = v.get("index")
            if idx is None:
                continue
            label = v.get("label") or v.get("resolution") or f"Quality {idx + 1}"
            options.append(
                ft.DropdownOption(key=f"hls:{idx}", text=compact_label(label, 28))
            )
    label_for = getattr(player_inst, "_video_track_label", None)
    for track in native_video:
        tid = getattr(track, "id", None)
        if not tid:
            continue
        label = (
            label_for(track)
            if callable(label_for)
            else (
                f"{track.height}p"
                if getattr(track, "height", None)
                else getattr(track, "title", None) or str(tid)
            )
        )
        options.append(
            ft.DropdownOption(key=f"native:{tid}", text=compact_label(label, 16))
        )
    if not options:
        return options, None
    keys = {o.key for o in options}
    current_variant = getattr(player_inst, "_current_variant", None)
    if current_variant is not None and f"hls:{current_variant}" in keys:
        return options, f"hls:{current_variant}"
    selected_native = next(
        (t for t in native_video if getattr(t, "selected", False)), None
    )
    if (
        selected_native is not None
        and f"native:{getattr(selected_native, 'id', '')}" in keys
    ):
        return options, f"native:{selected_native.id}"
    if variants:
        return options, "auto"
    first_id = getattr(native_video[0], "id", None)
    if first_id:
        return options, f"native:{first_id}"
    return options, None


def _audio_choice_state(player_inst, hls_audio, native_audio):
    """Build (DropdownOption list, selected key) for HLS + native audio tracks."""
    from core.utils import compact_label

    options: list[ft.DropdownOption] = []
    if hls_audio:
        options.append(ft.DropdownOption(key="default", text="Default"))
        seen_hls: set[str] = set()
        for track in hls_audio:
            name = track.get("name") or track.get("language")
            if not name or name in seen_hls:
                continue
            seen_hls.add(name)
            language = track.get("language")
            label = (
                f"{name} ({language})"
                if language and str(language).lower() != str(name).lower()
                else str(name)
            )
            options.append(
                ft.DropdownOption(key=f"hls:{name}", text=compact_label(label, 24))
            )
    label_for = getattr(player_inst, "_short_track_label", None)
    for track in native_audio:
        tid = getattr(track, "id", None)
        if not tid:
            continue
        label = (
            label_for(track)
            if callable(label_for)
            else (
                getattr(track, "title", None)
                or getattr(track, "language", None)
                or getattr(track, "codec", None)
                or str(tid)
            )
        )
        options.append(
            ft.DropdownOption(key=f"native:{tid}", text=compact_label(label, 24))
        )
    if not options:
        return options, None
    keys = {o.key for o in options}
    current_audio = getattr(player_inst, "_current_audio", None)
    if current_audio is not None and f"hls:{current_audio}" in keys:
        return options, f"hls:{current_audio}"
    selected_native = next(
        (t for t in native_audio if getattr(t, "selected", False)), None
    )
    if (
        selected_native is not None
        and f"native:{getattr(selected_native, 'id', '')}" in keys
    ):
        return options, f"native:{selected_native.id}"
    if hls_audio:
        return options, "default"
    first_id = getattr(native_audio[0], "id", None)
    if first_id:
        return options, f"native:{first_id}"
    return options, None


def _on_quality_select(player_inst, e) -> None:
    value = e.control.value or ""
    if value == "auto":
        player_inst.page.run_task(player_inst.apply_variant, None)
    elif value.startswith("hls:"):
        try:
            index = int(value[4:])
        except ValueError:
            return
        player_inst.page.run_task(player_inst.apply_variant, index)
    elif value.startswith("native:"):
        player_inst.page.run_task(player_inst.apply_native_video_track, value[7:])


def _on_audio_select(player_inst, e) -> None:
    value = e.control.value or ""
    if value == "default":
        player_inst.page.run_task(player_inst.apply_audio, None)
    elif value.startswith("hls:"):
        player_inst.page.run_task(player_inst.apply_audio, value[4:])
    elif value.startswith("native:"):
        player_inst.page.run_task(player_inst.apply_native_audio_track, value[7:])


async def open_player_settings(player_inst):
    """Open Player & Snapshot Settings dialog using page.show_dialog."""
    from core.theme import AppColors

    if not hasattr(player_inst, "include_subtitles_in_snapshot"):
        player_inst.include_subtitles_in_snapshot = True
    if not hasattr(player_inst, "snapshot_format"):
        player_inst.snapshot_format = "image/png"

    def _toggle_subtitles_snapshot(e):
        player_inst.include_subtitles_in_snapshot = e.control.value

    def _change_format(e):
        player_inst.snapshot_format = e.control.value

    def _change_fit(e):
        fit_val = e.control.value.upper()
        if hasattr(ft.BoxFit, fit_val):
            player_inst.video.fit = getattr(ft.BoxFit, fit_val)
            try:
                player_inst.video.update()
            except Exception:
                pass

    # --- Stream (Quality & Audio) ---
    # The same dialog is opened by the settings button and by the in-player
    # quality/audio chips. Options merge HLS variants/renditions with the
    # native flet-video tracks so every source (links, channels, YouTube,
    # local files) uses one consistent picker.
    if not hasattr(player_inst, "_current_variant"):
        player_inst._current_variant = None
    if not hasattr(player_inst, "_current_audio"):
        player_inst._current_audio = None

    variants = _list_attr(player_inst, "_variants_cache")
    audio_tracks = _list_attr(player_inst, "_audio_tracks_cache")
    native_video = _list_attr(player_inst, "_native_video_tracks")
    native_audio = _list_attr(player_inst, "_native_audio_tracks")
    devices = _list_attr(player_inst, "_audio_devices")
    has_variants = bool(variants or native_video)
    has_audio = bool(audio_tracks) or len(native_audio) >= 2
    has_outputs = len(devices) > 1

    quality_options, quality_value = _quality_choice_state(
        player_inst, variants, native_video
    )
    audio_options, audio_value = _audio_choice_state(
        player_inst, audio_tracks, native_audio
    )

    stream_header = ft.Text(
        "Stream (Quality & Audio)",
        size=13,
        weight=ft.FontWeight.W_600,
        color=AppColors.PRIMARY,
        visible=has_variants or has_audio or has_outputs,
    )
    stream_divider = ft.Divider(visible=has_variants or has_audio or has_outputs)

    quality_dd = ft.Dropdown(
        label="Quality",
        value=quality_value,
        options=quality_options,
        width=240,
        visible=has_variants,
        on_select=lambda e: _on_quality_select(player_inst, e),
    )
    audio_dd = ft.Dropdown(
        label="Audio Track",
        value=audio_value,
        options=audio_options,
        width=240,
        visible=has_audio,
        on_select=lambda e: _on_audio_select(player_inst, e),
    )
    selected_device = next(
        (getattr(d, "name", "") for d in devices if getattr(d, "selected", False)),
        getattr(devices[0], "name", "") if devices else "",
    )
    output_dd = ft.Dropdown(
        label="Audio Output",
        value=selected_device or None,
        options=[
            ft.DropdownOption(
                key=getattr(d, "name", ""),
                text=getattr(d, "description", None) or getattr(d, "name", "Output"),
            )
            for d in devices
            if getattr(d, "name", None)
        ],
        width=240,
        visible=has_outputs,
        on_select=lambda e: player_inst.page.run_task(
            player_inst.apply_audio_device, e.control.value
        ),
    )

    async def _refresh_stream_options():
        try:
            variants_fresh = await player_inst.list_variants(refresh=True) or []
            variants_fresh = (
                list(variants_fresh)
                if isinstance(variants_fresh, (list, tuple))
                else []
            )
            tracks_fresh = (
                await player_inst.list_audio_tracks(refresh=True) or []
                if variants_fresh
                else []
            )
            tracks_fresh = (
                list(tracks_fresh) if isinstance(tracks_fresh, (list, tuple)) else []
            )
        except Exception:
            return
        refresh_native = getattr(player_inst, "_refresh_native_tracks", None)
        if callable(refresh_native):
            try:
                await refresh_native()
            except Exception:
                pass
        native_video_fresh = _list_attr(player_inst, "_native_video_tracks")
        native_audio_fresh = _list_attr(player_inst, "_native_audio_tracks")
        devs = _list_attr(player_inst, "_audio_devices")
        has_q = bool(variants_fresh or native_video_fresh)
        has_a = bool(tracks_fresh) or len(native_audio_fresh) >= 2
        has_out = len(devs) > 1
        q_options, q_value = _quality_choice_state(
            player_inst, variants_fresh, native_video_fresh
        )
        a_options, a_value = _audio_choice_state(
            player_inst, tracks_fresh, native_audio_fresh
        )
        quality_dd.visible = has_q
        quality_dd.options = q_options
        quality_dd.value = q_value
        audio_dd.visible = has_a
        audio_dd.options = a_options
        audio_dd.value = a_value
        output_dd.visible = has_out
        if has_out:
            output_dd.options = [
                ft.DropdownOption(
                    key=getattr(d, "name", ""),
                    text=getattr(d, "description", None)
                    or getattr(d, "name", "Output"),
                )
                for d in devs
                if getattr(d, "name", None)
            ]
            output_dd.value = next(
                (
                    getattr(d, "name", None)
                    for d in devs
                    if getattr(d, "selected", False)
                ),
                output_dd.value,
            )
        show_stream = has_q or has_a or has_out
        stream_header.visible = show_stream
        stream_divider.visible = show_stream
        try:
            stream_header.update()
            quality_dd.update()
            audio_dd.update()
            output_dd.update()
            stream_divider.update()
        except Exception:
            pass
        # Late discovery through Settings should also refresh the in-player
        # chips (same controls-rebuild path as automatic probing).
        apply_options = getattr(player_inst, "_apply_probed_stream_options", None)
        if callable(apply_options):
            try:
                apply_options()
            except Exception:
                pass

    def _close_dialog(e=None):
        try:
            dialog.open = False
            player_inst.page.update()
        except Exception:
            pass

    dialog = ft.AlertDialog(
        title=ft.Text(
            "Player & Snapshot Settings",
            size=16,
            weight=ft.FontWeight.BOLD,
        ),
        content=ft.Column(
            controls=[
                stream_header,
                quality_dd,
                audio_dd,
                output_dd,
                stream_divider,
                ft.Text(
                    "Screen Aspect Ratio",
                    size=13,
                    weight=ft.FontWeight.W_600,
                    color=AppColors.PRIMARY,
                ),
                ft.Dropdown(
                    label="Video Fit",
                    value=getattr(player_inst.video.fit, "name", "CONTAIN"),
                    options=[
                        ft.DropdownOption(
                            key="CONTAIN", text="Fit to Screen (Contain)"
                        ),
                        ft.DropdownOption(key="COVER", text="Crop to Fill (Cover)"),
                        ft.DropdownOption(key="FILL", text="Stretch to Fill (Fill)"),
                    ],
                    on_select=_change_fit,
                    width=240,
                ),
                ft.Divider(),
                ft.Text(
                    "Snapshot Preferences",
                    size=13,
                    weight=ft.FontWeight.W_600,
                    color=AppColors.PRIMARY,
                ),
                ft.Switch(
                    label="Include Subtitles in Snapshot",
                    value=player_inst.include_subtitles_in_snapshot,
                    on_change=_toggle_subtitles_snapshot,
                ),
                ft.Dropdown(
                    label="Image Format",
                    value=player_inst.snapshot_format,
                    options=[
                        ft.DropdownOption(key="image/png", text="PNG (High Quality)"),
                        ft.DropdownOption(key="image/jpeg", text="JPEG (Compressed)"),
                    ],
                    on_select=_change_format,
                    width=240,
                ),
            ],
            tight=True,
            spacing=10,
            scroll=ft.ScrollMode.AUTO,
        ),
        actions=[
            ft.TextButton("Done", on_click=_close_dialog),
        ],
        actions_alignment=ft.MainAxisAlignment.END,
    )

    try:
        player_inst.page.show_dialog(dialog)
        player_inst.page.run_task(_refresh_stream_options)
    except Exception as ex:
        logger.warning("Failed to show player settings dialog: %s", ex)


def handle_stream_complete(player_inst, e: ft.ControlEvent):
    """Handle stream completion / reconnection logic."""
    # Finite VOD streams that reach the end should not reconnect. Live
    # streams can report a sliding-window duration that looks like the
    # video just ended — they always reconnect.
    dur = getattr(player_inst, "_last_duration", 0.0)
    pos = getattr(player_inst, "_last_position", 0.0)
    if (
        not getattr(player_inst, "is_live", False)
        and isinstance(dur, (int, float))
        and isinstance(pos, (int, float))
        and dur > 0
        and pos >= max(0.0, dur - 5.0)
    ):
        return

    if re.match(r"https?://", player_inst.resource):
        if player_inst._reconnect_count < STREAM_RECONNECT_MAX:
            player_inst._reconnect_count += 1
            player_inst._show_progress(
                f"Reconnecting stream ({player_inst._reconnect_count}/{STREAM_RECONNECT_MAX})..."
            )
            try:
                if player_inst.page:
                    player_inst.page.run_task(reconnect_stream, player_inst)
            except Exception:
                pass
        else:
            player_inst._show_final_error()


async def reconnect_stream(player_inst):
    """Attempt live stream reconnection with a fresh Video control."""
    if player_inst._is_closing:
        return

    try:
        replace = getattr(player_inst, "_replace_video_control", None)
        if not callable(replace):
            return
        new_video = replace(player_inst.resource, autoplay=True)
        if new_video is None or player_inst._is_closing:
            return
        player_inst._start_watchdog()
        safe_update = getattr(player_inst, "_safe_update", None)
        if callable(safe_update):
            safe_update()
    except Exception as ex:
        logger.debug("Failed to reconnect stream: %s", ex)
        if not player_inst._is_closing:
            player_inst._show_final_error()
