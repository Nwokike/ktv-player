import asyncio
import contextlib
import logging
import os
import re
import time
import urllib.parse
from collections.abc import Callable
from typing import Any

import flet as ft
import flet_video as fv

from core.theme import AppColors
from core.utils import compact_label
from database.manager import db_manager
from services.youtube_resolver import is_youtube_url
from utils.notifications import (
    register_fullscreen_toast,
    set_fullscreen_toast_active,
    unregister_fullscreen_toast,
)

logger = logging.getLogger(__name__)

# Absolute backstop: if no load/position/error event arrives within this
# window, the loading/reconnecting overlay is replaced by the retry/back UI.
# mpv's network-timeout (10s) usually errors out first with a real reason.
_WATCHDOG_SECONDS = 20.0

# Never probe these as HLS: even a bounded prefix fetch is pointless for a
# direct media file (and extensionless local files are still excluded by the
# path/host checks in can_switch_quality). Only real playlists are probed.
_NON_HLS_MEDIA_SUFFIXES = (
    ".mp4",
    ".mkv",
    ".webm",
    ".avi",
    ".mov",
    ".m4v",
    ".mp3",
    ".m4a",
    ".aac",
    ".flac",
    ".wav",
    ".ogg",
    ".ts",
    ".m4s",
    ".flv",
    ".mpd",
    ".m2ts",
    ".wmv",
    ".3gp",
    ".mpeg",
    ".mpg",
    ".f4v",
    ".vob",
    ".ogv",
    ".rm",
    ".rmvb",
    ".divx",
    ".xvid",
    ".asf",
)

# Periodic VOD position checkpoint interval (see
# _maybe_save_position_periodically).
_POSITION_SAVE_INTERVAL = 10.0

# Subtitle sync is a native mpv property (sub-delay), so a change rebuilds
# the Video control once. Rapid taps coalesce into a single rebuild.
_SUBTITLE_DELAY_LIMIT = 60.0
_SUBTITLE_DELAY_DEBOUNCE_SEC = 0.25

# Position saves started from will_unmount (a sync hook) can outlive the
# page. They are tracked so app shutdown can await them instead of
# leaving the write to a loop that is about to close.
_orphan_tasks: set = set()

# Every native Video event handler. Detached from a replaced control so late
# events from the old player cannot mutate the fresh session.
_VIDEO_HANDLER_ATTRS = (
    "on_duration_change",
    "on_position_change",
    "on_error",
    "on_complete",
    "on_enter_fullscreen",
    "on_exit_fullscreen",
    "on_media_tracks_change",
    "on_audio_devices_change",
    "on_load",
)


def _short_variant_label(variant: dict) -> str:
    """Compact chip label: '1280x720' → '720p', else bitrate/index."""
    resolution = str(variant.get("resolution") or "").strip()
    match = re.search(r"(\d{3,4})\s*[xX\u00d7]\s*(\d{3,4})", resolution)
    height = match.group(2) if match else ""
    if not height and "x" in resolution.lower():
        tail = resolution.lower().split("x")[-1].strip()
        height = tail if tail.isdigit() else ""
    if height:
        label = f"{height}p"
    else:
        try:
            bandwidth = int(variant.get("bandwidth") or 0)
        except (TypeError, ValueError):
            bandwidth = 0
        if bandwidth >= 1_000_000:
            label = f"{bandwidth / 1_000_000:.0f}M"
        elif bandwidth > 0:
            label = f"{round(bandwidth / 1000)}k"
        else:
            label = f"V{int(variant.get('index') or 0) + 1}"
    return compact_label(label, 7)


def _quality_variants_for_ui(variants: list[dict]) -> list[dict]:
    """One best variant per resolution, highest first, original indices kept.

    YouTube HLS masters list the same resolution more than once for different
    audio groups/codecs; the original manifest index is preserved so proxy
    pinning still addresses the right #EXT-X-STREAM-INF entry.
    """
    buckets: dict[str, dict] = {}
    for variant in variants:
        resolution = str(variant.get("resolution") or "").strip()
        key = resolution or str(variant.get("label") or variant.get("index"))
        current = buckets.get(key)
        try:
            bandwidth = int(variant.get("bandwidth") or 0)
        except (TypeError, ValueError):
            bandwidth = 0
        try:
            current_bandwidth = int((current or {}).get("bandwidth") or 0)
        except (TypeError, ValueError):
            current_bandwidth = 0
        if current is None or bandwidth > current_bandwidth:
            buckets[key] = variant

    def _sort_key(variant: dict) -> tuple[int, int]:
        resolution = str(variant.get("resolution") or "")
        match = re.search(r"[xX\u00d7]\s*(\d{3,4})", resolution) or re.search(
            r"(\d{3,4})", resolution
        )
        height = int(match.group(1)) if match else 0
        try:
            bandwidth = int(variant.get("bandwidth") or 0)
        except (TypeError, ValueError):
            bandwidth = 0
        return height, bandwidth

    return sorted(buckets.values(), key=_sort_key, reverse=True)


def _valid_hls_variants(variants) -> list[dict]:
    if not isinstance(variants, (list, tuple)):
        return []
    return [v for v in variants if isinstance(v, dict) and v.get("index") is not None]


def _native_track_count(tracks) -> int:
    if not isinstance(tracks, (list, tuple)):
        return 0
    return sum(1 for track in tracks if getattr(track, "id", None))


def _distinct_hls_audio_names(tracks) -> set[str]:
    if not isinstance(tracks, (list, tuple)):
        return set()
    names: set[str] = set()
    for track in tracks:
        if not isinstance(track, dict):
            continue
        name = track.get("name") or track.get("language")
        if name:
            names.add(str(name))
    return names


def quality_has_choices(variants, native_video) -> bool:
    """True when more than one real quality choice exists.

    HLS variants and the currently decoded native video track describe the
    same stream on HLS sources, so use the larger count instead of summing
    them. Used for the in-player chip only; Player Settings keeps showing
    any detected quality option.
    """
    return (
        max(len(_valid_hls_variants(variants)), _native_track_count(native_video)) > 1
    )


def audio_has_choices(hls_audio, native_audio) -> bool:
    """True when more than one real audio track choice exists.

    Follows the Settings dedupe (name or language) and ignores the synthetic
    Default entry. Used for the in-player chip only.
    """
    return (
        max(
            len(_distinct_hls_audio_names(hls_audio)), _native_track_count(native_audio)
        )
        > 1
    )


def _android_activity_ref():
    """Resolve the running Android activity, or None off-device."""
    from jnius import autoclass

    candidates = [
        os.getenv("MAIN_ACTIVITY_HOST_CLASS_NAME"),
        "ng.kiri.ktvplayer.MainActivity",
        "net.flet.MainActivity",
        "com.flet.flet_android.MainActivity",
    ]
    for cls_name in candidates:
        if not cls_name:
            continue
        try:
            host = autoclass(cls_name)
            activity = getattr(host, "mActivity", None) or getattr(
                host, "mCurrentActivity", None
            )
            if activity:
                return activity
        except Exception as ex:
            logger.debug("Activity candidate %s unavailable: %s", cls_name, ex)
    return None


def _save_screenshot_android(
    img_bytes: bytes, filename: str, mime_type: str
) -> str | None:
    """Insert the snapshot into MediaStore (API 29+ scoped storage).

    Returns the content URI string on success, or None when the caller
    should fall back to a direct filesystem write.
    """
    try:
        from jnius import autoclass

        activity = _android_activity_ref()
        if activity is None:
            return None
        resolver = activity.getContentResolver()
        ContentValues = autoclass("android.content.ContentValues")
        image_media = autoclass("android.provider.MediaStore$Images$Media")

        values = ContentValues()
        values.put("_display_name", filename)
        values.put("mime_type", mime_type)
        values.put("relative_path", "Pictures/KTVPlayer")
        values.put("is_pending", 1)
        uri = resolver.insert(image_media.EXTERNAL_CONTENT_URI, values)
        if uri is None:
            return None
        try:
            out = resolver.openOutputStream(uri)
            if out is None:
                resolver.delete(uri, None, None)
                return None
            try:
                out.write(img_bytes)
                out.flush()
            finally:
                out.close()
            pending = ContentValues()
            pending.put("is_pending", 0)
            resolver.update(uri, pending, None, None)
        except Exception:
            with contextlib.suppress(Exception):
                resolver.delete(uri, None, None)
            return None
        logger.info("Screenshot saved to MediaStore: %s", filename)
        return str(uri.toString())
    except Exception as ex:
        # Falls through to the legacy direct-write path.
        logger.debug("MediaStore screenshot path unavailable: %s", ex)
        return None


def _scan_for_gallery(filepath: str) -> None:
    """Ask Android to index the file so it shows in Gallery/Photos."""
    try:
        from jnius import autoclass

        activity = _android_activity_ref()
        if activity is None:
            return
        scanner = autoclass("android.media.MediaScannerConnection")
        scanner.scanFile(activity, [filepath], None, None)
    except Exception as ex:
        logger.debug("MediaScannerConnection scan failed: %s", ex)


class ImmersivePlayer(ft.Stack):
    def __init__(
        self,
        resource: str,
        on_close: Callable | None = None,
        title: str = "",
        autoplay: bool = True,
        volume: float = 100.0,
        muted: bool = False,
        http_headers: dict | None = None,
        ad_service: Any | None = None,
        show_favorite: bool = True,
        hls_proxy: Any | None = None,
        source_url: str = "",
        source_referer: str | None = None,
        source_headers: dict | None = None,
        source_proxied: bool = False,
        subtitles: list[dict] | None = None,
        resume_position: float | None = None,
        control_url: str | None = None,
        control_session: str | None = None,
        from_deep_link: bool = False,
        preferred_variant: int | None = None,
        source_id: str | None = None,
        is_live: bool = False,
    ):
        super().__init__()
        self.resource = resource
        self._original_resource = resource
        self.on_close = on_close
        self.title = title
        self.http_headers = http_headers or {}
        self.ad_service = ad_service
        # Deep-link plays (ktv://) hide the in-player favorite star
        self.show_favorite_button = show_favorite
        # Live streams (channels and flagged live links) never resume, save
        # positions, show completion cards, or offer speed changes.
        self.is_live = bool(is_live)
        self.expand = True
        # Separate subtitle tracks supplied with the stream plus embedded
        # tracks reported by the native player.
        self.subtitles = [t for t in (subtitles or []) if isinstance(t, dict)]
        self._subtitle_selection: int | str = "auto"
        self.selected_subtitle: int | str = "auto"
        if self.subtitles:
            default_idx = next(
                (
                    i
                    for i, t in enumerate(self.subtitles)
                    if isinstance(t, dict) and t.get("default")
                ),
                0,
            )
            self._subtitle_selection = default_idx
            self.selected_subtitle = default_idx
        self._embedded_subtitle_id: str | None = None
        self._pending_embedded_subtitle_id: str | None = None
        self._subtitle_applied = False
        self._subtitle_delay: float = 0.0
        self._applied_subtitle_delay: float = 0.0
        self._subtitle_delay_task: asyncio.Task | None = None
        self._subtitle_delay_lock = asyncio.Lock()
        self.control_url = control_url
        self.control_session = control_session
        self.from_deep_link = from_deep_link
        self.source_id = source_id
        self._heartbeat_task: asyncio.Task | None = None
        self._ad_task: asyncio.Task | None = None
        self._close_cleanup_done = False

        # Native media-track/Audio-output state (flet-video 1.2).
        self._native_video_tracks: list = []
        self._native_audio_tracks: list = []
        self._native_subtitle_tracks: list = []
        self._audio_devices: list = []
        self._preferred_variant = preferred_variant
        self._preferred_variant_applied = False

        # Quality / audio-track switching (HLS proxy manifest pinning)
        self.hls_proxy = hls_proxy
        # History/resume stays keyed by source_url; after a resolver swaps
        # the playable resource (e.g. YouTube -> HLS manifest), the media URL
        # used for probes and proxy pinning moves with it.
        self.source_url = source_url or resource
        self._resolved_media_url = ""
        self.source_referer = source_referer
        self.source_headers = source_headers
        self.source_proxied = source_proxied
        self._current_variant: int | None = None
        self._current_audio: str | None = None
        self._variants_cache: list[dict] | None = None
        self._audio_tracks_cache: list[dict] | None = None
        # Resume-from-last-position: one-shot seek consumed by the first
        # position-change tick after playback starts. _pending_seek is set
        # by _swap_media; _initial_resume_position comes from history.
        self._pending_seek: float | None = None
        self._initial_resume_position: float | None = None
        self._last_position: float = 0.0
        self._last_duration: float = 0.0
        self._last_position_save: float = 0.0
        # Set after an awaited close-path save (handle_close /
        # _close_player_with_save) so a racing back-press doesn't skip the
        # position write — see AppController.view_pop.
        self._position_saved: bool = False
        entry = None
        if not self.is_live:
            try:
                entry = db_manager.get_history_entry_sync(self.source_url)
            except Exception:
                entry = None
        if entry and entry.get("position") is not None:
            try:
                saved_pos = float(entry["position"])
                saved_dur = float(entry["duration"]) if entry.get("duration") else None
                # Skip resume if finished (within 5s of end) or < 3s
                if saved_pos > 3 and (
                    saved_dur is None or saved_pos < max(0, saved_dur - 5)
                ):
                    self._initial_resume_position = saved_pos
                    if saved_dur is not None:
                        self._last_duration = saved_dur
            except (TypeError, ValueError):
                self._initial_resume_position = None

        # The deep link's resume position wins over local history: the calling app
        # is the authority for its own sessions. Live streams never resume.
        if resume_position is not None and not self.is_live:
            try:
                explicit = float(resume_position)
            except (TypeError, ValueError):
                explicit = 0.0
            if explicit > 3:
                self._initial_resume_position = explicit

        # Android PiP availability (detected without page context — jnius
        # only resolves on Android)
        self.pip_available = False
        try:
            from services.pip_service import is_pip_supported

            self.pip_available = is_pip_supported()
        except Exception:
            self.pip_available = False

        self._reconnect_count = 0
        self._is_final_error = False
        self._is_closing = False
        # Playback state: flet-video/media_kit emits zero duration/position
        # and a spurious `complete` while the native playlist initializes.
        # Only positive progress marks the session started; overlay hiding,
        # option probing and post-start ads wait for that confirmation.
        self._playback_started = False
        self._video_loaded = False
        self._options_probed = False
        self._post_playback_ad_requested = False
        self._requested_autoplay = bool(autoplay)
        # Auto-PiP is armed (True) only while video is actually playing.
        self._pip_active = False
        self._watchdog_task: asyncio.Task | None = None
        self._title_refresh_task: asyncio.Task | None = None
        self._mount_refresh_task: asyncio.Task | None = None
        self._page_resize_remover = None
        self._page_resize_previous = None
        self._page_resize_handler = None

        # Overlay Controls
        self.status_text = ft.Text(
            "Loading stream...",
            size=15,
            color=ft.Colors.WHITE,
            weight=ft.FontWeight.W_500,
            text_align=ft.TextAlign.CENTER,
        )
        self.loading_ring = ft.ProgressRing(
            width=48,
            height=48,
            stroke_width=4,
            color=AppColors.PRIMARY,
        )

        # Error Overlay Action Buttons
        self.retry_btn = ft.OutlinedButton(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.REFRESH_ROUNDED, size=18),
                    ft.Text("Retry Stream", size=13),
                ],
                spacing=6,
                alignment=ft.MainAxisAlignment.CENTER,
            ),
            on_click=lambda e: self.page.run_task(self._manual_retry),
            visible=False,
        )
        self.back_error_btn = ft.FilledButton(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.ARROW_BACK_ROUNDED, size=18),
                    ft.Text("Go Back", size=13),
                ],
                spacing=6,
                alignment=ft.MainAxisAlignment.CENTER,
            ),
            on_click=lambda e: self.page.run_task(self._on_back),
            visible=False,
        )
        self.error_actions_row = ft.Row(
            controls=[self.retry_btn, self.back_error_btn],
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=16,
            visible=False,
        )

        self.overlay = ft.Container(
            expand=True,
            bgcolor=ft.Colors.with_opacity(0.85, ft.Colors.BLACK),
            alignment=ft.Alignment.CENTER,
            content=ft.Column(
                [
                    self.loading_ring,
                    ft.Container(height=16),
                    self.status_text,
                    ft.Container(height=16),
                    self.error_actions_row,
                ],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                alignment=ft.MainAxisAlignment.CENTER,
            ),
        )
        self._overlay_hidden = False

        # Speed control
        self._speed_idx = 2  # index of 1.0 in speeds list
        self._speeds = [0.25, 0.5, 1.0, 1.25, 1.5, 2.0]
        # The rule is source-based, not metadata-based: speed is for VOD
        # only. Channels (show_favorite) and flagged/detected live streams
        # never get the speed chip; local files and VOD deep links do.
        self.speed_available = not (show_favorite or self.is_live)
        self.speed_container = None
        self.speed_text = ft.Text(
            "1.0x",
            size=11,
            color=ft.Colors.WHITE,
            weight=ft.FontWeight.W_600,
        )

        # Non-YouTube sources are built with their real playlist already in
        # place so Dart performs one `Player.open(media, play: true)` during
        # setup. Assigning a playlist + calling play() right after mount races
        # Dart's initial `_openFuture` and could leave Android blank/paused.
        # YouTube URLs stay empty until resolved, then this control is replaced.
        initial_playlist: list[fv.VideoMedia] = []
        if not is_youtube_url(self.resource):
            initial_playlist = [
                fv.VideoMedia(self.resource, http_headers=self.http_headers)
            ]
        self.video = self._build_video(
            autoplay=bool(autoplay) and bool(initial_playlist),
            volume=volume,
            muted=muted,
            playlist=initial_playlist,
        )

        self.controls = [
            ft.Container(expand=True, bgcolor=ft.Colors.BLACK),
            self.video,
            self.overlay,
        ]

    def _mpv_properties(self, subtitle_delay: float | None = None) -> dict:
        """mpv options fixed when the native player initializes.

        flet-video 1.1.4 applies VideoConfiguration.mpv_properties only in
        the native player's setup path (and exposes no runtime property
        setter), so changing sub-delay requires rebuilding the Video control.
        """
        delay = self._subtitle_delay if subtitle_delay is None else subtitle_delay
        props = {
            "cache": "yes",
            "cache-secs": 5,
            "demuxer-max-bytes": "50M",
            "demuxer-max-back-bytes": "10M",
            "framedrop": "vo",
            "hr-seek-framedrop": "yes",
            # mpv default is 60s — dead hosts would spin the loading
            # overlay for a minute with no error event. 10s makes
            # failure deterministic (verified: mpv DOCS/man/options.rst).
            "network-timeout": 10,
        }
        if abs(delay) >= 0.005:
            # mpv --sub-delay: positive values make subtitles appear later.
            props["sub-delay"] = f"{delay:.2f}"
        return props

    def _build_video(
        self,
        *,
        autoplay: bool,
        volume: float,
        muted: bool,
        playback_rate: float = 1.0,
        fit: ft.BoxFit = ft.BoxFit.CONTAIN,
        fullscreen: bool = False,
        subtitle_track: fv.VideoSubtitleTrack | None = None,
        playlist: list[fv.VideoMedia] | None = None,
        subtitle_delay: float | None = None,
    ) -> fv.Video:
        return fv.Video(
            autoplay=autoplay,
            expand=True,
            volume=volume,
            muted=muted,
            playback_rate=playback_rate,
            wakelock=True,
            filter_quality=ft.FilterQuality.LOW,
            pause_upon_entering_background_mode=True,
            resume_upon_entering_foreground_mode=True,
            playlist_mode=fv.PlaylistMode.NONE,
            playlist=list(playlist) if playlist is not None else [],
            subtitle_track=subtitle_track or fv.VideoSubtitleTrack.auto(),
            subtitle_configuration=fv.VideoSubtitleConfiguration(
                text_style=ft.TextStyle(
                    size=22.0,
                    color=ft.Colors.WHITE,
                    weight=ft.FontWeight.W_600,
                    bgcolor=ft.Colors.BLACK_54,
                ),
                text_align=ft.TextAlign.CENTER,
                visible=True,
            ),
            configuration=fv.VideoConfiguration(
                enable_hardware_acceleration=True,
                # hwdec left at the flet_video platform default (Android:
                # "auto-safe", desktop: "auto"). The previous hard force of
                # "mediacodec" made phone MKVs fail with "Could not open
                # codec" — auto-safe still uses MediaCodec when the device
                # supports the codec, but falls back to software decoding
                # instead of erroring out.
                mpv_properties=self._mpv_properties(subtitle_delay),
            ),
            fill_color=ft.Colors.BLACK,
            fit=fit,
            fullscreen=fullscreen,
            alignment=ft.Alignment.CENTER,
            title=self.title or "KTV Player",
            controls=self._build_controls(),
            on_duration_change=self._on_duration_change,
            on_position_change=self._on_pos_change,
            on_error=self._on_error,
            on_complete=self._on_complete,
            on_enter_fullscreen=self._on_enter_fullscreen,
            on_exit_fullscreen=self._on_exit_fullscreen,
            on_media_tracks_change=self._on_media_tracks_change,
            on_audio_devices_change=self._on_audio_devices_change,
            on_load=self._on_load_event,
        )

    @staticmethod
    def _detach_video_handlers(video) -> None:
        for handler_name in _VIDEO_HANDLER_ATTRS:
            try:
                setattr(video, handler_name, None)
            except Exception:
                pass

    def _replace_video_control(
        self,
        url: str | None = None,
        *,
        autoplay: bool = True,
        playlist: list[fv.VideoMedia] | None = None,
    ) -> fv.Video | None:
        """Replace the Video control with a fresh one carrying its playlist.

        flet-video opens its playlist asynchronously during mount; mutating
        ``video.playlist`` and immediately calling ``play()`` can race that
        opening on Android. Replacing the whole control makes Dart open the
        desired media exactly once, both initially and after resolution /
        quality switches / retries.
        """
        if self._is_closing:
            return None
        old_video = getattr(self, "video", None)
        if url is not None:
            self.resource = url
        if playlist is None:
            playlist = [
                fv.VideoMedia(self.resource, http_headers=self.http_headers),
            ]
        new_video = self._build_video(
            autoplay=autoplay,
            volume=getattr(old_video, "volume", 100.0),
            muted=bool(getattr(old_video, "muted", False)),
            playback_rate=getattr(old_video, "playback_rate", 1.0),
            fit=getattr(old_video, "fit", ft.BoxFit.CONTAIN),
            fullscreen=bool(getattr(old_video, "fullscreen", False)),
            subtitle_track=(
                getattr(old_video, "subtitle_track", None)
                or fv.VideoSubtitleTrack.auto()
            ),
            playlist=list(playlist),
            subtitle_delay=self._subtitle_delay,
        )
        if old_video is not None:
            self._detach_video_handlers(old_video)
        self.video = new_video
        if len(self.controls) > 1:
            self.controls[1] = new_video
        else:
            self.controls = [
                ft.Container(expand=True, bgcolor=ft.Colors.BLACK),
                new_video,
                self.overlay,
            ]
        self._playback_started = False
        self._video_loaded = False
        self._options_probed = False
        if autoplay:
            self._is_final_error = False

        # _build_controls created fresh chips; restore their labels and any
        # already-probed quality/audio options.
        speed_text = getattr(self, "speed_text", None)
        if speed_text is not None:
            try:
                speed_text.value = f"{self._speeds[self._speed_idx]}x"
            except Exception:
                pass
        if self._subtitle_selection == "embedded" and self._embedded_subtitle_id:
            self._pending_embedded_subtitle_id = self._embedded_subtitle_id
        self._apply_probed_stream_options()
        self._register_active_toast()
        return new_video

    # --- Controls ---

    def _title_slot_width(self) -> float:
        """Bounded width for the top-bar title on the current page width.

        The media_kit top bar is a flat Flutter Row whose children get
        unbounded width; the title therefore needs an explicit width for
        TextOverflow.ELLIPSIS/one-line truncation to work. Recomputed when
        controls are rebuilt on resize/fullscreen transitions.
        """
        page = self.safe_page
        width = getattr(page, "width", None)
        if isinstance(width, (int, float)) and width > 0:
            button_slots = 3 if self.show_favorite_button else 2
            # 32 horizontal bar margin + compact icon buttons + spacing.
            reserve = 32 + button_slots * 48 + 24
            return max(72.0, float(width) - reserve)
        return 140.0

    def _iter_control_variants(self) -> list:
        variants = getattr(self, "_control_variants", None)
        if isinstance(variants, list) and variants:
            return variants
        return []

    def _active_control_variant(self):
        """Pick the controls variant Flutter renders for this platform."""
        variants = self._iter_control_variants()
        if not variants:
            return None
        page = self.safe_page
        platform = getattr(page, "platform", None)
        desktop_platform = platform in (
            ft.PagePlatform.MACOS,
            ft.PagePlatform.WINDOWS,
            ft.PagePlatform.LINUX,
        )
        for variant in variants:
            if bool(variant.get("desktop")) == desktop_platform:
                return variant
        return variants[0]

    def _register_active_toast(self) -> None:
        variant = self._active_control_variant()
        if variant is None:
            return
        try:
            register_fullscreen_toast(
                variant.get("toast_chip"), variant.get("toast_text")
            )
        except Exception:
            pass

    def _update_title_width(self) -> None:
        """Patch bounded title-slot widths for the current viewport width."""
        if self._is_closing:
            return
        width = self._title_slot_width()
        for variant in self._iter_control_variants():
            slot = variant.get("title_slot")
            if slot is None:
                continue
            current = getattr(slot, "width", None)
            if isinstance(current, (int, float)) and abs(float(current) - width) < 0.5:
                continue
            slot.width = width
            try:
                slot.update()
            except Exception:
                pass

    def _schedule_mount_refresh(self, delay: float = 0.12) -> None:
        """Defer post-mount patches until the client applies the initial patch.

        ``Session.get_page_patch`` calls ``did_mount`` before the register
        response is queued. Patching controls synchronously here would put
        PATCH_CONTROL frames ahead of REGISTER_CLIENT and drop them on the
        client (empty controlsIndex), leaving stale widths/flags.
        """
        if self._is_closing:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._mount_refresh_task is not None and not self._mount_refresh_task.done():
            self._mount_refresh_task.cancel()

        async def _refresh():
            try:
                await asyncio.sleep(delay)
                if self._is_closing:
                    return
                self._update_title_width()
                self._refresh_pip_availability()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.debug("Mount refresh failed", exc_info=True)

        self._mount_refresh_task = loop.create_task(_refresh())

    def _schedule_title_width_refresh(self, delay: float = 0.12) -> None:
        if self._is_closing or self.video is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._title_refresh_task is not None and not self._title_refresh_task.done():
            self._title_refresh_task.cancel()

        async def _refresh():
            try:
                if delay > 0:
                    await asyncio.sleep(delay)
                if not self._is_closing and self.video is not None:
                    self._update_title_width()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.debug("Title width refresh failed", exc_info=True)

        self._title_refresh_task = loop.create_task(_refresh())

    def _install_page_resize_hook(self) -> None:
        page = self.safe_page
        if page is None or self._page_resize_handler is not None:
            return

        # Prefer Flet's multi-listener hook (same mechanism as
        # use_page_size): it cleans up by identity and never chains/retains
        # previous player handlers across re-opens.
        add_listener = getattr(page, "_add_resize_listener", None)
        if callable(add_listener):

            def _on_resize(size):
                self._schedule_title_width_refresh()

            try:
                remover = add_listener(_on_resize)
            except Exception:
                remover = None
            if callable(remover):
                self._page_resize_remover = remover
                self._page_resize_handler = _on_resize
                return

        try:
            previous = getattr(page, "on_resize", None)
        except Exception:
            previous = None

        def _on_page_resize(e):
            self._schedule_title_width_refresh()
            if previous is not None:
                try:
                    result = previous(e)
                    if result is not None and hasattr(result, "__await__"):
                        loop = asyncio.get_running_loop()
                        loop.create_task(result)
                except Exception:
                    logger.debug("Previous page resize handler failed", exc_info=True)

        try:
            self._page_resize_previous = previous
            self._page_resize_handler = _on_page_resize
            page.on_resize = _on_page_resize
        except Exception:
            self._page_resize_previous = None
            self._page_resize_handler = None

    def _remove_page_resize_hook(self) -> None:
        remover = self._page_resize_remover
        if remover is not None:
            try:
                remover()
            except Exception:
                pass
        elif self._page_resize_handler is not None:
            page = self.safe_page
            if page is not None:
                try:
                    if getattr(page, "on_resize", None) is self._page_resize_handler:
                        page.on_resize = self._page_resize_previous
                except Exception:
                    pass
        self._page_resize_remover = None
        self._page_resize_previous = None
        self._page_resize_handler = None

    def _refresh_pip_availability(self) -> None:
        """Recompute PiP support after the Activity bridge is available."""
        try:
            from services.pip_service import is_pip_supported

            available = is_pip_supported()
            if available != self.pip_available:
                self.pip_available = available
                for variant in self._iter_control_variants():
                    btn = variant.get("pip_btn")
                    slot = variant.get("pip_slot")
                    if btn is None or slot is None:
                        continue
                    btn.disabled = not available
                    desired = btn if available else None
                    if slot.content is desired:
                        self._safe_update_control(btn)
                    else:
                        slot.content = desired
                        self._safe_update_control(slot)
        except Exception:
            logger.debug("PiP availability refresh failed", exc_info=True)

    def did_mount(self):
        super().did_mount()
        self._register_active_toast()
        self._install_page_resize_hook()
        # Controls are built before mount and the register response has not
        # been queued yet; defer width/PiP patches until the client is ready.
        self._schedule_mount_refresh()

    def will_unmount(self):
        super().will_unmount()
        unregister_fullscreen_toast()
        self._cancel_watchdog()
        self._disable_auto_pip()
        self._remove_page_resize_hook()
        if self._title_refresh_task is not None and not self._title_refresh_task.done():
            self._title_refresh_task.cancel()
        self._title_refresh_task = None
        if self._mount_refresh_task is not None and not self._mount_refresh_task.done():
            self._mount_refresh_task.cancel()
        self._mount_refresh_task = None
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
            self._heartbeat_task = None
        if self._ad_task is not None and not self._ad_task.done():
            self._ad_task.cancel()
            self._ad_task = None
        if (
            self._subtitle_delay_task is not None
            and not self._subtitle_delay_task.done()
        ):
            self._subtitle_delay_task.cancel()
        self._subtitle_delay_task = None
        # Save position if not already saved (VOD only).
        if (
            not self.is_live
            and self.source_url
            and self._last_duration > 0
            and self._last_position > 3
        ):
            pos_sec = self._last_position
            if pos_sec >= (self._last_duration - 5):
                pos_sec = 0.0
            try:
                loop = asyncio.get_running_loop()
                task = loop.create_task(
                    db_manager.update_history_position(
                        self.source_url, pos_sec, self._last_duration
                    )
                )
                _orphan_tasks.add(task)
                task.add_done_callback(_orphan_tasks.discard)
            except RuntimeError:
                pass

    @property
    def safe_page(self):
        if hasattr(self, "_mock_page") and self._mock_page is not None:
            return self._mock_page
        try:
            return self.page
        except Exception:
            return None

    # --- Android PiP ---

    def _arm_auto_pip(self):
        """Arm auto-PiP once video is actually playing. Modern auto-PiP:
        Android 12+ enters PiP on swipe-home natively (setAutoEnterEnabled);
        Android 8–11 falls back to entering PiP when the lifecycle reports
        the app is actually leaving the screen."""
        if not self.pip_available or self._pip_active or self._is_closing:
            return
        self._pip_active = True
        from services import pip_service

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        loop.create_task(asyncio.to_thread(pip_service.set_auto_pip, True))

        # Android 8-11 fallback: hook lifecycle 'hidden' (only fires when the
        # app is really leaving the screen — not for the notification shade)
        page = self.safe_page
        if page and pip_service.api_level() < 31:
            previous = page.on_app_lifecycle_state_change
            self._pip_lifecycle_previous = previous

            def _on_lifecycle(e):
                if getattr(e, "data", None) == "hidden" and self._pip_active:
                    loop.create_task(asyncio.to_thread(pip_service.enter_pip))
                if previous is not None:
                    result = previous(e)
                    if hasattr(result, "__await__"):
                        loop.create_task(result)

            page.on_app_lifecycle_state_change = _on_lifecycle

    def _disarm_auto_pip(self):
        """Disarm auto-PiP: playback ended, errored out, or the player is
        closing. Fire-and-forget so it can never block app shutdown."""
        self._pip_active = False
        if not self.pip_available:
            return
        from services import pip_service

        try:
            loop = asyncio.get_running_loop()
            loop.create_task(asyncio.to_thread(pip_service.set_auto_pip, False))
        except RuntimeError:
            pass

        page = self.safe_page
        if hasattr(self, "_pip_lifecycle_previous") and page:
            page.on_app_lifecycle_state_change = self._pip_lifecycle_previous
            del self._pip_lifecycle_previous

    def _disable_auto_pip(self):
        self._disarm_auto_pip()

        # Never assign an empty playlist: flet-video 1.1.4's _updatePlaylist
        # calls NativePlayer.remove on an empty list, throws RangeError, and
        # corrupts the native player (observed SIGSEGV on close). Hiding the
        # surface + stop()/unmount is the safe teardown.
        if self.video and not self._is_closing:
            self._is_closing = True
            try:
                self.video.visible = False
                self.video.update()
            except Exception:
                pass

    async def enter_pip_mode(self):
        """User-triggered PiP (from control bar icon)."""
        if not self.pip_available:
            return
        from services import pip_service

        try:
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, pip_service.enter_pip)
        except Exception as ex:
            logger.debug("Entering PiP failed: %s", ex)

    async def _on_enter_fullscreen(self, e):
        """Track fullscreen and reflow the title for the new size."""
        if self._is_stale_video_event(e):
            return
        set_fullscreen_toast_active(True)
        self._schedule_title_width_refresh()

    async def _on_exit_fullscreen(self, e):
        """Track exiting fullscreen and reflow the title for the new size."""
        if self._is_stale_video_event(e):
            return
        set_fullscreen_toast_active(False)
        self._schedule_title_width_refresh()

    def _build_controls(self) -> fv.AdaptiveVideoControls:
        from components.player.controls import build_player_controls

        return build_player_controls(self)

    async def _pick_subtitles(self):
        from components.player.handlers import pick_subtitles

        await pick_subtitles(self)

    async def _take_screenshot(self):
        import os

        from utils.notifications import notify, notify_warning

        try:
            fmt = getattr(self, "snapshot_format", "image/png")
            inc_subs = getattr(self, "include_subtitles_in_snapshot", True)
            img_bytes = await self.video.take_screenshot(
                format=fmt,
                include_libass_subtitles=inc_subs,
            )
            if img_bytes:
                import datetime
                import re

                raw_title = self.title or "KTV_Player"
                safe_title = re.sub(r"[^\w\s-]", "", raw_title).strip()
                safe_title = re.sub(r"[-\s]+", "_", safe_title) or "KTV_Player"
                timestamp = datetime.datetime.now(tz=datetime.UTC).strftime(
                    "%Y-%m-%d_%H-%M-%S"
                )
                ext = "jpg" if fmt == "image/jpeg" else "png"
                filename = f"{safe_title}_{timestamp}.{ext}"
                mime_type = "image/jpeg" if ext == "jpg" else "image/png"

                # Android scoped storage: writing straight into
                # /storage/emulated/0/Pictures is denied on API 29+, which
                # is why snapshots silently failed there. MediaStore is the
                # supported route; the direct write remains the fallback
                # for desktop and older Android.
                saved_path = await asyncio.to_thread(
                    _save_screenshot_android, img_bytes, filename, mime_type
                )

                if saved_path is None:
                    if os.path.exists("/storage/emulated/0"):
                        pictures_dir = "/storage/emulated/0/Pictures/KTVPlayer"
                    else:
                        user_home = os.path.expanduser("~")
                        pictures_dir = os.path.join(user_home, "Pictures", "KTVPlayer")
                    os.makedirs(pictures_dir, exist_ok=True)
                    filepath = os.path.join(pictures_dir, filename)

                    def _write_and_scan():
                        with open(filepath, "wb") as f:
                            f.write(img_bytes)
                        _scan_for_gallery(filepath)

                    await asyncio.to_thread(_write_and_scan)
                    saved_path = filepath

                notify(f"📸 Snapshot saved to {saved_path}")
                from utils.sfx import play_click

                play_click()
            else:
                notify_warning("Unable to capture video snapshot.")
        except Exception as ex:
            logger.warning("Screenshot capture failed: %s", ex)

    async def _open_player_settings(self):
        from components.player.handlers import open_player_settings

        await open_player_settings(self)

    # --- Playback ---

    # --- Episode control API (external deep links) ---

    async def _control_get(self, action: str) -> dict | None:
        if not self.control_url:
            return None
        from services.http_client import get_http_client

        url = f"{self.control_url}{action}"
        if self.control_session:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}session={urllib.parse.quote(self.control_session)}"
        try:
            response = await get_http_client().get(url, timeout=8.0)
            response.raise_for_status()
            data = response.json()
            return data if isinstance(data, dict) else None
        except Exception as ex:
            logger.warning("control %s failed: %s", action, ex)
            return None

    def _start_heartbeat(self) -> None:
        if not self.control_url or self._heartbeat_task is not None:
            return
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())

    async def _heartbeat_loop(self) -> None:
        while not self._is_closing and self.control_url:
            await asyncio.sleep(20.0)
            if self._is_closing:
                return
            await self._control_get("heartbeat")

    async def _notify_ended(self) -> None:
        if not self.control_url:
            return
        # `ended` saves the final position AND stops the caller's serving
        # session/foreground service in one request. Sending only `position`
        # left the caller's notification alive until its 180s idle timeout.
        await self._control_position_call("ended")
        self.control_url = None
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
            self._heartbeat_task = None

    async def _control_position_call(
        self, action: str, position: float | None = None, duration: float | None = None
    ) -> None:
        if not self.control_url:
            return
        pos = self._last_position if position is None else position
        dur = self._last_duration if duration is None else duration
        query = urllib.parse.urlencode(
            {
                "session": self.control_session or "",
                "position": f"{pos:.3f}",
                "duration": f"{dur:.3f}",
            }
        )
        try:
            from services.http_client import get_http_client

            await get_http_client().get(
                f"{self.control_url}{action}?{query}", timeout=2.0
            )
        except Exception:
            logger.debug("control %s callback failed", action, exc_info=True)

    def _cancel_embedded_subtitle(self) -> None:
        self._embedded_subtitle_id = None
        self._pending_embedded_subtitle_id = None

    def _clear_video_subtitle(self) -> None:
        try:
            self.video.subtitle_track = fv.VideoSubtitleTrack.none()
            self.video.update()
        except Exception:
            pass

    def _apply_source_subtitle(self) -> None:
        selection = self._subtitle_selection
        if selection in ("off", "embedded", "local") or selection is None:
            return
        track = None
        if self.subtitles:
            if isinstance(selection, int) and 0 <= selection < len(self.subtitles):
                track = self.subtitles[selection]
            elif selection == "auto":
                track = next(
                    (t for t in self.subtitles if t.get("default")),
                    self.subtitles[0],
                )
        if not track or not track.get("url"):
            return
        try:
            self.video.subtitle_track = fv.VideoSubtitleTrack(
                src=track["url"],
                title=track.get("title") or track.get("label"),
                language=track.get("language") or None,
            )
            self.video.update()
            self._subtitle_applied = True
            self._cancel_embedded_subtitle()
        except Exception:
            logger.debug("source subtitle apply failed", exc_info=True)

    def apply_subtitle(self, selection) -> None:
        """Select auto/off/source sidecar subtitle (None = off)."""
        if selection is None or selection == "off":
            self._subtitle_selection = "off"
            self.selected_subtitle = "off"
            self._cancel_embedded_subtitle()
            self._clear_video_subtitle()
            return
        self._subtitle_selection = selection
        self.selected_subtitle = selection
        if selection == "auto":
            self._cancel_embedded_subtitle()
            if self.subtitles:
                self._apply_source_subtitle()
            else:
                try:
                    self.video.subtitle_track = fv.VideoSubtitleTrack.auto()
                    self.video.update()
                except Exception:
                    pass
            return
        self._apply_source_subtitle()

    async def apply_embedded_subtitle(self, track_id: str | None) -> bool:
        """Select an embedded subtitle track by native track ID (None=auto/off)."""
        if track_id is None:
            self.apply_subtitle("off")
            return True
        try:
            accepted = await asyncio.wait_for(
                self.video.set_subtitle_track(track_id), timeout=2.0
            )
        except Exception:
            logger.debug("embedded subtitle select failed", exc_info=True)
            return False
        if accepted:
            self._subtitle_selection = "embedded"
            self.selected_subtitle = "embedded"
            self._embedded_subtitle_id = track_id
            self._pending_embedded_subtitle_id = None
            self._subtitle_applied = True
            return True
        return False

    async def apply_native_audio_track(self, track_id: str) -> bool:
        if not self.video:
            return False
        try:
            accepted = await asyncio.wait_for(
                self.video.set_audio_track(track_id), timeout=2.0
            )
            if accepted:
                self._current_audio = None
                self._refresh_audio_label()
            return bool(accepted)
        except Exception:
            logger.debug("native audio select failed", exc_info=True)
            return False

    async def apply_native_video_track(self, track_id: str) -> bool:
        if not self.video:
            return False
        try:
            accepted = await asyncio.wait_for(
                self.video.set_video_track(track_id), timeout=2.0
            )
            if accepted:
                self._refresh_quality_label()
            return bool(accepted)
        except Exception:
            logger.debug("native video select failed", exc_info=True)
            return False

    async def apply_audio_device(self, name: str) -> bool:
        if not self.video:
            return False
        try:
            return bool(await asyncio.wait_for(self.video.set_audio_device(name), 2.0))
        except Exception:
            logger.debug("audio device select failed", exc_info=True)
            return False

    def _on_media_tracks_change(self, e) -> None:
        if self._is_stale_video_event(e):
            return
        self._native_audio_tracks = list(getattr(e, "audio", None) or [])
        self._native_video_tracks = list(getattr(e, "video", None) or [])
        self._native_subtitle_tracks = list(getattr(e, "subtitle", None) or [])
        pending = self._pending_embedded_subtitle_id
        if pending and any(
            getattr(t, "id", None) == pending for t in self._native_subtitle_tracks
        ):
            self._pending_embedded_subtitle_id = None
            self._embedded_subtitle_id = pending
            try:
                self.page.run_task(self.apply_embedded_subtitle, pending)
            except Exception:
                pass
        self._apply_probed_stream_options()

    def _on_audio_devices_change(self, e) -> None:
        if self._is_stale_video_event(e):
            return
        self._audio_devices = list(getattr(e, "devices", None) or [])

    @staticmethod
    def _short_track_label(track) -> str:
        title = getattr(track, "title", None)
        language = getattr(track, "language", None)
        codec = getattr(track, "codec", None)
        if title and language and str(title).lower() != str(language).lower():
            value = f"{title} ({language})"
        else:
            value = title or language or codec or f"Track {getattr(track, 'id', '?')}"
        return compact_label(value, 14)

    @staticmethod
    def _video_track_label(track) -> str:
        height = getattr(track, "height", None)
        width = getattr(track, "width", None)
        if height:
            try:
                return compact_label(f"{int(height)}p", 8)
            except (TypeError, ValueError):
                return compact_label(f"{height}", 8)
        if width and height:
            return compact_label(f"{width}x{height}", 8)
        value = (
            getattr(track, "title", None)
            or getattr(track, "codec", None)
            or f"Track {getattr(track, 'id', '?')}"
        )
        return compact_label(value, 8)

    # --- Subtitle sync (mpv sub-delay) ---

    def set_subtitle_delay(self, seconds: float) -> float:
        """Set subtitle delay in seconds (positive = subtitles later)."""
        try:
            value = float(seconds)
        except (TypeError, ValueError):
            return self._subtitle_delay
        value = max(
            -_SUBTITLE_DELAY_LIMIT,
            min(_SUBTITLE_DELAY_LIMIT, round(value, 1)),
        )
        if abs(value) < 0.05:
            value = 0.0
        if value == self._subtitle_delay:
            return value
        self._subtitle_delay = value
        self._schedule_subtitle_delay_apply()
        return value

    def adjust_subtitle_delay(self, delta: float) -> float:
        """Nudge subtitle delay by delta seconds (e.g. ±0.1 or ±0.5)."""
        return self.set_subtitle_delay(self._subtitle_delay + delta)

    def _schedule_subtitle_delay_apply(self) -> None:
        if self._is_closing or self.video is None:
            return
        if (
            self._subtitle_delay_task is not None
            and not self._subtitle_delay_task.done()
        ):
            return
        page = self.safe_page
        if page is None:
            return
        try:
            self._subtitle_delay_task = page.run_task(self._apply_subtitle_delay)
        except Exception:
            logger.debug("Failed to schedule subtitle-delay rebuild", exc_info=True)
            self._subtitle_delay_task = None

    async def _apply_subtitle_delay(self) -> None:
        try:
            # Coalesce a burst of taps so the player reinitializes once.
            await asyncio.sleep(_SUBTITLE_DELAY_DEBOUNCE_SEC)
            if self._is_closing:
                return
            async with self._subtitle_delay_lock:
                while not self._is_closing:
                    if self._subtitle_delay == self._applied_subtitle_delay:
                        return
                    try:
                        applied = await self._rebuild_video_for_subtitle_delay()
                    except Exception:
                        logger.warning(
                            "Subtitle-delay player rebuild failed", exc_info=True
                        )
                        try:
                            from utils.notifications import notify_warning

                            notify_warning("Could not update subtitle sync.")
                        except Exception:
                            pass
                        return
                    if applied is None:
                        return
                    self._applied_subtitle_delay = applied
                    if self._subtitle_delay == applied:
                        return
        finally:
            self._subtitle_delay_task = None

    async def _rebuild_video_for_subtitle_delay(self) -> float | None:
        """Reinitialize the native player with the current mpv sub-delay.

        flet-video 1.1.4 only passes mpv_properties to the native player
        during setup, so a delay change replaces the Video control. Position,
        play/pause state, speed, volume, fit and selected subtitle track are
        preserved across the rebuild.
        """
        if self._is_closing:
            return None
        old_video = self.video
        if old_video is None:
            return None

        position = None
        duration = None
        playing = None
        try:
            position = await asyncio.wait_for(
                old_video.get_current_position(), timeout=0.8
            )
        except Exception:
            pass
        try:
            duration = await asyncio.wait_for(old_video.get_duration(), timeout=0.8)
        except Exception:
            pass
        try:
            playing = await asyncio.wait_for(old_video.is_playing(), timeout=0.8)
        except Exception:
            pass
        if self._is_closing:
            return None

        def _duration_seconds(value) -> float:
            raw = getattr(value, "in_seconds", None)
            try:
                return float(raw) if raw is not None else 0.0
            except (TypeError, ValueError):
                return 0.0

        pos_sec = _duration_seconds(position)
        if pos_sec <= 0:
            pos_sec = self._last_position
        # Preserve a pending seek that has not been consumed yet.
        if self._pending_seek is not None and pos_sec <= 3:
            pos_sec = self._pending_seek
        dur_sec = _duration_seconds(duration)
        if dur_sec <= 0:
            dur_sec = self._last_duration
        if not self.is_live and dur_sec > 0:
            self._last_duration = dur_sec

        if playing is None:
            autoplay = not self._is_final_error
        else:
            autoplay = bool(playing) or (
                not self._overlay_hidden and not self._is_final_error
            )

        delay = self._subtitle_delay
        if not self.is_live and dur_sec > 0 and pos_sec > 3:
            self._pending_seek = pos_sec
        new_video = self._replace_video_control(
            self.resource,
            autoplay=autoplay,
            playlist=[fv.VideoMedia(self.resource, http_headers=self.http_headers)],
        )
        if new_video is None or self._is_closing:
            return None
        if autoplay:
            self._show_progress("Applying subtitle sync...")
            self._start_watchdog()
        else:
            self._cancel_watchdog()
            self._safe_update()
        return delay

    async def start_playback(self):
        logger.info(
            "Initializing playback: title='%s', resource='%s', headers=%s",
            self.title,
            self.resource,
            self.http_headers,
        )
        self._reconnect_count = 0
        if self._is_closing:
            return
        if self._playback_started:
            if self.control_url:
                self._start_heartbeat()
            return
        # Go Back is available from the very first moment — the player must
        # never be a dead end, not even during the pre-roll ad.
        self._show_progress("Loading stream...")
        if self._is_closing:
            return

        # Resolve YouTube URLs to direct streams (no yt-dlp binary needed).
        # VOD resolves via InnerTube; lives are best-effort — on failure the
        # original URL is kept, and desktop mpv still falls back to yt-dlp.
        if is_youtube_url(self.resource):
            self._show_progress("Resolving YouTube stream...")
            resolved = None
            try:
                from services.youtube_resolver import resolve_youtube_url

                resolved = await asyncio.wait_for(
                    resolve_youtube_url(self.resource), timeout=25.0
                )
            except Exception as ex:
                logger.warning("YouTube resolution failed: %s", ex)
            if self._is_closing:
                logger.info("Playback cancelled — player closed during preparation")
                return
            if resolved and resolved != self.resource:
                logger.info("YouTube resolved to direct stream")
                self.resource = resolved
                self._original_resource = resolved
                # Probe quality/audio on the resolved manifest instead of
                # the YouTube page URL. source_url MUST stay the original
                # URL: history entries (and their saved positions) are keyed
                # by it — re-keying to the resolved manifest URL makes
                # update_history_position a no-op, silently losing resume
                # positions.
                self._resolved_media_url = resolved
                self.source_proxied = False
            # Clear caches from the unresolved placeholder and replace the
            # empty-playlist control with a fresh one carrying the resolved
            # media. Dart opens this playlist once during its own setup.
            self._variants_cache = None
            self._audio_tracks_cache = None
            self._native_video_tracks = []
            self._native_audio_tracks = []
            self._native_subtitle_tracks = []
            self._audio_devices = []
            try:
                new_video = self._replace_video_control(
                    self.resource, autoplay=self._requested_autoplay
                )
            except Exception:
                logger.exception("YouTube player replacement failed")
                if not self._is_closing:
                    self._show_final_error()
                return
            if new_video is None or self._is_closing:
                return
            # Replace the resolving/possibly-errored overlay state with the
            # normal loading state for the fresh Video control.
            self._show_progress("Loading stream...")
            self._start_watchdog()
            if self.control_url:
                self._start_heartbeat()
            return

        # Non-YouTube: __init__ built the Video with its real playlist and
        # autoplay, so no playlist mutation or explicit play() call is needed.
        # Events (or the watchdog) drive the overlay from here.
        self._start_watchdog()
        if self.control_url:
            self._start_heartbeat()

    def _mark_playback_started(self) -> None:
        """Called on the first positive duration/position event.

        Zero-state events emitted while the Android player initializes must
        not hide the overlay or trigger a probe/ad prematurely.
        """
        if self._playback_started or self._is_closing or self._is_final_error:
            return
        self._playback_started = True
        logger.info("Stream playback started successfully for '%s'", self.title)
        self._hide_overlay()
        # Auto-PiP is armed only now that video is actually playing —
        # mounting the player view is not enough (error/retry overlays used
        # to trigger PiP too).
        self._arm_auto_pip()
        self._refresh_pip_availability()
        self._apply_source_subtitle()
        self._start_post_playback_ad()
        self._schedule_options_probe()
        if self.control_url:
            self._start_heartbeat()

    def _schedule_options_probe(self) -> None:
        if self._options_probed or self._is_closing:
            return
        self._options_probed = True
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._run_stream_probe())
        except RuntimeError:
            self._options_probed = False

    async def _run_stream_probe(self) -> None:
        try:
            await self._probe_stream_options()
        except Exception:
            logger.debug("stream option probe failed", exc_info=True)

    def _start_post_playback_ad(self) -> None:
        """Request the interstitial after the video has started.

        Runs in the background: a preloaded ad appears immediately, an
        on-demand ad appears when it arrives, and the video never waits for
        either. The 30s cooldown and AdService's pending-load guard prevent
        rapid starts from stacking ads. Requested once per player session,
        and only after confirmed playback progress — never while Android is
        still opening the first frame.
        """
        if self._post_playback_ad_requested:
            return
        ad = self.ad_service
        if ad is None or self._is_closing:
            return
        try:
            self._ad_task = self.page.run_task(ad.show_interstitial)
            self._post_playback_ad_requested = True
        except Exception:
            logger.debug("post-playback interstitial not scheduled", exc_info=True)

    async def _cycle_speed(self):
        from components.player.handlers import cycle_speed

        await cycle_speed(self)

    @staticmethod
    def _event_seconds(value) -> float | None:
        """Seconds from an on_position/on_duration event payload.

        flet-video 1.0.1 delivers a `flet.Duration` (flet_video/video.py
        documents it as such), and `Duration` has no __float__ — coercing
        one with float() raised TypeError, which the old bare `except`
        swallowed. That is why position/duration stayed at 0.0 and every
        close logged "position save skipped ... dur=0.0 pos=0.0": resume
        never had a value to save.
        """
        if isinstance(value, ft.Duration):
            # `in_seconds` truncates fractional seconds (0.5s -> 0.0), which
            # would make early playback ticks look like the zero-state events
            # we must ignore. Keep sub-second precision.
            return float(value.in_microseconds) / 1_000_000.0
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            # Older event shapes sent milliseconds or microseconds.
            val = float(value)
            if val > 1_000_000:
                return val / 1_000_000.0
            if val > 1_000:
                return val / 1_000.0
            return val
        return None

    def _is_stale_video_event(self, e) -> bool:
        """True when an event still belongs to a replaced Video control."""
        control = getattr(e, "control", None) if e is not None else None
        return isinstance(control, fv.Video) and control is not self.video

    def _on_load_event(self, e: ft.ControlEvent | None = None):
        """Native player initialized (mpv ready), not media loaded.

        Keep it as readiness diagnostics only — hiding the overlay or probing
        options here would race the actual media open on Android.
        """
        if self._is_stale_video_event(e) or self._is_closing:
            return
        self._video_loaded = True
        logger.debug("Native player initialized for '%s'", self.title)

    def _on_duration_change(self, e: ft.ControlEvent | None = None):
        if self._is_stale_video_event(e) or self._is_closing:
            return
        seconds = None
        if e and getattr(e, "data", None) is not None:
            seconds = self._event_seconds(e.data)
        if seconds is not None:
            if self._playback_started:
                if not self.is_live:
                    self._last_duration = seconds
            elif seconds > 0:
                if not self.is_live:
                    self._last_duration = seconds
                self._mark_playback_started()
        if self._playback_started:
            self._check_and_trigger_seek()

    def _on_pos_change(self, e: ft.ControlEvent | None = None):
        if self._is_stale_video_event(e) or self._is_closing:
            return
        seconds = None
        if e and getattr(e, "data", None) is not None:
            seconds = self._event_seconds(e.data)
        if seconds is not None:
            if seconds > 0:
                self._last_position = seconds
                if not self._playback_started:
                    self._mark_playback_started()
            elif self._playback_started:
                self._last_position = seconds
        if self._playback_started:
            self._check_and_trigger_seek()
            self._maybe_save_position_periodically()

    def _maybe_save_position_periodically(self):
        """Throttled VOD-only checkpoint save (~every 10s). Android can kill
        the app mid-play or while minimized — none of the close paths run
        then, so without periodic checkpoints the resume position is lost
        (desktop survived only because its event loop outlives teardown)."""
        if self.is_live:
            return
        now = time.monotonic()
        if now - self._last_position_save < _POSITION_SAVE_INTERVAL:
            return
        self._last_position_save = now
        if (
            self._is_closing
            or not self.source_url
            or self._last_duration <= 0
            or self._last_position <= 3
        ):
            return
        pos_sec = self._last_position
        if pos_sec >= (self._last_duration - 5):
            pos_sec = 0.0
        try:
            loop = asyncio.get_running_loop()
            task = loop.create_task(
                db_manager.update_history_position(
                    self.source_url, pos_sec, self._last_duration
                )
            )
            _orphan_tasks.add(task)
            task.add_done_callback(_orphan_tasks.discard)
        except RuntimeError:
            pass
        if self.control_url:
            try:
                loop = asyncio.get_running_loop()
                task = loop.create_task(
                    self._control_position_call(
                        "position", pos_sec, self._last_duration
                    )
                )
                _orphan_tasks.add(task)
                task.add_done_callback(_orphan_tasks.discard)
            except RuntimeError:
                pass

    def _check_and_trigger_seek(self):
        # After media is ready / first tick, consume any pending one-shot seek target —
        # either the initial resume position loaded from history, or a position captured
        # before a quality/audio swap. Live streams never seek on resume.
        if self.is_live:
            self._pending_seek = None
            self._initial_resume_position = None
            return
        target = getattr(self, "_pending_seek", None)
        if target is None:
            target = getattr(self, "_initial_resume_position", None)
        if target and target > 3:
            self._pending_seek = None
            self._initial_resume_position = None
            try:
                if self.page:
                    self.page.run_task(self._deferred_seek, target)
            except Exception:
                pass

    async def _deferred_seek(self, seconds: float) -> None:
        try:
            # Poll readiness: mpv discards seek commands sent while the
            # demuxer is still opening network playlists / media tracks.
            for _ in range(40):  # up to 4.0s wait
                if self._is_closing or not self.video:
                    return
                try:
                    dur = await self.video.get_duration()
                    if dur and dur.in_seconds > 0:
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.1)

            if self._is_closing or not self.video:
                return

            await asyncio.sleep(0.05)
            await self.video.seek(ft.Duration(seconds=int(seconds)))
            self._last_position = seconds
            logger.info("Deferred seek succeeded to %s seconds", seconds)
            from utils.notifications import notify

            mins, secs = divmod(int(seconds), 60)
            hrs, mins = divmod(mins, 60)
            time_str = (
                f"{hrs:02d}:{mins:02d}:{secs:02d}"
                if hrs > 0
                else f"{mins:02d}:{secs:02d}"
            )
            notify(f"⏱️ Resumed from {time_str}")
        except Exception as ex:
            logger.debug("Deferred seek failed: %s", ex)

    def _hide_overlay(self):
        if not self._overlay_hidden:
            self._overlay_hidden = True
            self._cancel_watchdog()
            self.overlay.visible = False
            try:
                self.update()
            except Exception as ex:
                logger.debug(
                    "Failed to hide overlay (component might be unmounted): %s", ex
                )

    def _enable_tap_to_close(self):
        # Tapping the loading/error surface runs the same close funnel as Back
        # so it pops/exits the player (handle_close alone leaves the view up).
        def _close(_e=None):
            page = self.safe_page or self.page
            page.run_task(self._on_back)

        self.overlay.on_click = _close

    def _safe_update(self):
        try:
            self.update()
        except Exception:
            pass

    def _show_progress(self, message: str, show_back: bool = True):
        """Overlay state for loading/reconnecting: spinner + status, with Go
        Back always available (visible button + tap-to-close) so a stalling
        stream is never a dead end."""
        self._overlay_hidden = False
        self.status_text.value = message
        self.loading_ring.visible = True
        self.error_actions_row.visible = True
        self.retry_btn.visible = False
        self.back_error_btn.visible = show_back
        self.overlay.visible = True
        self._enable_tap_to_close()
        self._safe_update()

    # --- Quality / audio-track switching (HLS via proxy) ---

    def _probe_source_url(self) -> str:
        """URL used for HLS probing/pinning (resolved media URL after YouTube)."""
        return self._resolved_media_url or self.source_url

    def _resource_url_for(self, variant: int | None, audio: str | None) -> str:
        """Rebuild the playback URL for a (variant, audio) pinning choice."""
        if (
            self.hls_proxy
            and self._probe_source_url()
            and (variant is not None or audio is not None or self.source_proxied)
        ):
            try:
                return self.hls_proxy.get_proxy_url(
                    self._probe_source_url(),
                    referer=self.source_referer,
                    headers=self.source_headers,
                    variant=variant,
                    audio=audio,
                )
            except Exception:
                pass
        return self._original_resource

    @property
    def can_switch_quality(self) -> bool:
        """True for HTTP(S) sources worth a bounded HLS probe.

        `fetch_master()` reads only a bounded prefix, so extensionless
        loopback HLS URLs can be probed safely. Local/downloaded direct media
        and passthrough `/segment` URLs are still skipped by suffix/path.
        """
        if not self.hls_proxy or not self._probe_source_url():
            return False
        parsed = urllib.parse.urlparse(self._probe_source_url())
        if parsed.scheme not in ("http", "https"):
            return False
        path = parsed.path.lower()
        host = (parsed.hostname or "").lower()
        if host in ("127.0.0.1", "localhost", "::1"):
            if path.endswith(_NON_HLS_MEDIA_SUFFIXES):
                return False
            if path.startswith(("/segment", "/file", "/local/")):
                # /local/ may still be a downloaded HLS playlist; we only
                # allow it when a manifest suffix is present.
                return path.endswith((".m3u8", ".m3u"))
            return True
        return not path.endswith(_NON_HLS_MEDIA_SUFFIXES)

    async def list_variants(self, *, refresh: bool = False) -> list[dict]:
        """HLS master variants (cached when non-empty so failures can retry)."""
        if not refresh and self._variants_cache:
            return self._variants_cache
        if not self.can_switch_quality:
            return []
        try:
            variants = await asyncio.wait_for(
                self.hls_proxy.fetch_variants(
                    self._probe_source_url(),
                    headers=self.source_headers,
                    referer=self.source_referer,
                ),
                timeout=8.0,
            )
        except Exception:
            variants = []
        if variants:
            if is_youtube_url(self.source_url):
                variants = _quality_variants_for_ui(variants)
            self._variants_cache = variants
            return variants
        return []

    async def list_audio_tracks(self, *, refresh: bool = False) -> list[dict]:
        """External HLS audio renditions (cached when non-empty)."""
        # YouTube's HLS manifest carries audio renditions named "Default"
        # per audio codec group; variants already select the right group,
        # so a separate audio dropdown would only show duplicate labels.
        if is_youtube_url(self.source_url):
            return []
        if not refresh and self._audio_tracks_cache:
            return self._audio_tracks_cache
        if not self.can_switch_quality:
            return []
        try:
            tracks = await asyncio.wait_for(
                self.hls_proxy.fetch_audio_tracks(
                    self._probe_source_url(),
                    headers=self.source_headers,
                    referer=self.source_referer,
                ),
                timeout=8.0,
            )
        except Exception:
            tracks = []
        if tracks:
            self._audio_tracks_cache = tracks
            return tracks
        return []

    async def _swap_media(self, message: str) -> None:
        """Restart playback on the currently pinned resource, restoring the
        position for seekable streams (live streams stay at the live edge)."""
        if self._is_closing or not self.video:
            return
        new_url = self._resource_url_for(self._current_variant, self._current_audio)
        position = None
        duration = None
        pos_sec = 0.0
        dur_sec = 0.0
        if not self.is_live:
            try:
                pos_task = asyncio.create_task(self.video.get_current_position())
                position = await asyncio.wait_for(pos_task, timeout=0.8)
            except Exception:
                pass
            try:
                dur_task = asyncio.create_task(self.video.get_duration())
                duration = await asyncio.wait_for(dur_task, timeout=0.8)
            except Exception:
                pass
            pos_sec = (
                position.in_seconds
                if (position and position.in_seconds > 0)
                else self._last_position
            )
            dur_sec = (
                duration.in_seconds
                if (duration and duration.in_seconds > 0)
                else self._last_duration
            )
            if dur_sec > 0:
                self._last_duration = dur_sec
            if self._is_closing:
                return

        self.resource = new_url
        self._show_progress(message)
        # Restore position for finite VOD streams only; live streams stay at
        # the live edge and never show a resume seek after quality switches.
        if not self.is_live and dur_sec > 0 and pos_sec > 3:
            self._pending_seek = pos_sec
        else:
            self._pending_seek = None

        try:
            new_video = self._replace_video_control(new_url, autoplay=True)
            if new_video is None or self._is_closing:
                return
            self._safe_update()
            self._start_watchdog()
        except Exception as ex:
            logger.error("Stream switch failed: %s", ex)
            if not self._is_closing:
                self._show_final_error("Switch failed. Stream may be offline.")

    async def apply_variant(self, index: int | None) -> None:
        """Pin a quality variant (None = Auto)."""
        self._current_variant = index
        self._refresh_quality_label()
        await self._swap_media(
            "Auto quality" if index is None else "Switching quality..."
        )

    async def apply_audio(self, name: str | None) -> None:
        """Pin an audio rendition (None = manifest default)."""
        self._current_audio = name
        self._refresh_audio_label()
        await self._swap_media(
            "Default audio" if name is None else "Switching audio..."
        )

    @staticmethod
    def _safe_update_control(control) -> None:
        if control is None:
            return
        try:
            control.update()
        except Exception:
            pass

    def _quality_label_text(self) -> str:
        if self._current_variant is not None:
            current = next(
                (
                    v
                    for v in (self._variants_cache or [])
                    if v.get("index") == self._current_variant
                ),
                None,
            )
            return (
                _short_variant_label(current)
                if current
                else compact_label(f"V{self._current_variant + 1}", 7)
            )
        selected_video = next(
            (t for t in self._native_video_tracks if getattr(t, "selected", False)),
            None,
        )
        return self._video_track_label(selected_video) if selected_video else "Auto"

    def _audio_label_text(self) -> str:
        if self._current_audio is not None:
            return compact_label(self._current_audio, 14)
        selected = next(
            (t for t in self._native_audio_tracks if getattr(t, "selected", False)),
            None,
        )
        return self._short_track_label(selected) if selected else "Default"

    def _refresh_quality_label(self) -> None:
        """Sync all quality chip variants with the current pin/native track."""
        label = self._quality_label_text()
        for variant in self._iter_control_variants():
            text = variant.get("quality_text")
            btn = variant.get("quality_btn")
            if text is not None and text.value != label:
                text.value = label
                self._safe_update_control(text)
            self._safe_update_control(btn)

    def _refresh_audio_label(self) -> None:
        """Sync all audio chip variants with HLS pinning/native selection."""
        label = self._audio_label_text()
        for variant in self._iter_control_variants():
            text = variant.get("audio_text")
            btn = variant.get("audio_btn")
            if text is not None and text.value != label:
                text.value = label
                self._safe_update_control(text)
            self._safe_update_control(btn)

    def _apply_probed_stream_options(self) -> None:
        """Reveal quality/audio chips from probed HLS/native tracks.

        Updates every control variant directly. Do NOT replace
        ``Video.controls``: media_kit's theme inherited-widget comparison is
        inverted and retentive const controls keep rendering the old tree,
        while replaced Python controls drop out of Flet's weak session index.
        """
        variants = self._variants_cache or []
        tracks = self._audio_tracks_cache or []
        # Chips are indicators of an actual choice: hide them when the
        # stream exposes only one quality/audio option (Settings still lists
        # whatever was detected).
        has_quality = quality_has_choices(variants, self._native_video_tracks)
        has_audio = audio_has_choices(tracks, self._native_audio_tracks)
        q_label = self._quality_label_text()
        a_label = self._audio_label_text()
        for variant in self._iter_control_variants():
            q_btn = variant.get("quality_btn")
            q_row = variant.get("quality_row")
            if q_btn is not None and q_row is not None:
                was_visible = q_btn.content is not None
                q_btn.content = q_row if has_quality else None
                q_btn.padding = ft.Padding(6, 3, 6, 3) if has_quality else 0
                q_text = variant.get("quality_text")
                label_changed = q_text is not None and q_text.value != q_label
                if q_text is not None:
                    q_text.value = q_label
                if was_visible != has_quality:
                    self._safe_update_control(q_btn)
                elif has_quality and label_changed:
                    self._safe_update_control(q_text)
                    self._safe_update_control(q_btn)
            a_btn = variant.get("audio_btn")
            a_row = variant.get("audio_row")
            if a_btn is not None and a_row is not None:
                was_visible = a_btn.content is not None
                a_btn.content = a_row if has_audio else None
                a_btn.padding = ft.Padding(6, 3, 6, 3) if has_audio else 0
                a_text = variant.get("audio_text")
                label_changed = a_text is not None and a_text.value != a_label
                if a_text is not None:
                    a_text.value = a_label
                if was_visible != has_audio:
                    self._safe_update_control(a_btn)
                elif has_audio and label_changed:
                    self._safe_update_control(a_text)
                    self._safe_update_control(a_btn)

    async def _refresh_native_tracks(self) -> None:
        """Query native tracks/outputs once (events may be missed on some builds)."""
        video = self.video
        if video is None:
            return
        queries = (
            ("get_audio_tracks", "_native_audio_tracks"),
            ("get_video_tracks", "_native_video_tracks"),
            ("get_subtitle_tracks", "_native_subtitle_tracks"),
            ("get_audio_devices", "_audio_devices"),
        )
        for method_name, attr in queries:
            method = getattr(video, method_name, None)
            if not callable(method):
                continue
            try:
                result = await asyncio.wait_for(method(), timeout=1.5)
            except Exception:
                logger.debug("native track query %s failed", method_name, exc_info=True)
                continue
            if isinstance(result, list) and result:
                setattr(self, attr, list(result))

    async def _probe_stream_options(
        self, *, refresh: bool = False, retries: int = 1
    ) -> None:
        """Fetch HLS variants/audio and native track lists; refresh chips."""
        if self._is_closing:
            return
        variants: list[dict] = []
        if self.can_switch_quality:
            variants = await self.list_variants(refresh=refresh)
            if variants:
                self._variants_cache = variants
                audio_tracks = await self.list_audio_tracks(refresh=refresh)
                if audio_tracks:
                    self._audio_tracks_cache = audio_tracks
        await self._refresh_native_tracks()
        if not self.is_live:
            await self._detect_live_stream()
        if self._is_closing:
            return
        self._apply_probed_stream_options()
        pref = self._preferred_variant
        if (
            pref is not None
            and not self._preferred_variant_applied
            and variants
            and 0 <= pref < len(variants)
            and self._current_variant is None
        ):
            self._preferred_variant_applied = True
            await self.apply_variant(pref)
            return
        # Track lists / HLS master variants can still be loading just after
        # the first positive progress tick on Android. Retry once so chips
        # reflect late options without opening Settings.
        no_tracks_yet = (
            not variants
            and not self._native_video_tracks
            and not self._native_audio_tracks
        )
        no_choice_yet = self.can_switch_quality and (
            not quality_has_choices(
                self._variants_cache or variants, self._native_video_tracks
            )
            or not audio_has_choices(
                self._audio_tracks_cache or [], self._native_audio_tracks
            )
        )
        if retries > 0 and not self._is_closing and (no_tracks_yet or no_choice_yet):
            await asyncio.sleep(0.5)
            if not self._is_closing:
                await self._probe_stream_options(refresh=True, retries=retries - 1)

    def _mark_live(self) -> None:
        """Switch a running player into live-stream mode (no resume/speed)."""
        if self.is_live:
            return
        self.is_live = True
        self._initial_resume_position = None
        self._pending_seek = None
        self._last_duration = 0.0
        self.speed_available = False
        for variant in self._iter_control_variants():
            speed_container = variant.get("speed_container")
            if speed_container is not None:
                speed_container.visible = False
                speed_container.content = None
                speed_container.padding = 0
                self._safe_update_control(speed_container)

    async def _detect_live_stream(self) -> None:
        """Classify an unknown HLS source as live from its manifest."""
        if (
            self.is_live
            or not self.hls_proxy
            or not self._probe_source_url()
            or not self.can_switch_quality
        ):
            return
        detect = getattr(self.hls_proxy, "detect_live", None)
        if not callable(detect):
            return
        try:
            live = await asyncio.wait_for(
                detect(
                    self._probe_source_url(),
                    headers=self.source_headers,
                    referer=self.source_referer,
                ),
                timeout=8.0,
            )
        except Exception:
            live = None
        if live is True and not self._is_closing:
            self._mark_live()

    async def enter_pip(self) -> bool:
        """Enter Android Picture-in-Picture now (button action)."""
        try:
            from services.pip_service import enter_pip

            return await asyncio.to_thread(enter_pip)
        except Exception:
            return False

    # --- Watchdog ---

    def _start_watchdog(self, timeout: float | None = None):
        """Guarantee every loading/reconnecting state resolves: if no load,
        position or error event arrives within `timeout`, swap the spinner
        for the retry/back UI instead of spinning forever."""
        self._cancel_watchdog()
        secs = _WATCHDOG_SECONDS if timeout is None else timeout

        async def _watchdog():
            await asyncio.sleep(secs)
            if self._is_closing or self._is_final_error or self._overlay_hidden:
                return
            logger.warning(
                "Playback watchdog fired after %.1fs — no load/position/error",
                secs,
            )
            self._show_final_error("Stream is not responding. Retry or go back.")

        try:
            loop = asyncio.get_running_loop()
            self._watchdog_task = loop.create_task(_watchdog())
        except RuntimeError:
            pass

    def _cancel_watchdog(self):
        if self._watchdog_task and not self._watchdog_task.done():
            self._watchdog_task.cancel()
        self._watchdog_task = None

    # --- Error handling & retry ---

    def _on_error(self, e: ft.ControlEvent):
        if self._is_stale_video_event(e):
            return
        err_msg = str(e.data) if hasattr(e, "data") and e.data else str(e)
        logger.debug("on_error: %s", err_msg)
        if self._is_closing:
            return
        if "Cannot seek" in err_msg or "force-seekable" in err_msg:
            return
        if self._is_final_error:
            return

        self._show_final_error(
            "Unable to load stream. Please check connection or retry."
        )

    def _show_final_error(self, message: str = "Playback failed."):
        self._cancel_watchdog()
        self._is_final_error = True
        # Playback is dead — minimize must NOT trigger PiP anymore.
        self._disarm_auto_pip()
        self._overlay_hidden = False
        self.status_text.value = message
        self.loading_ring.visible = False
        self.error_actions_row.visible = True
        self.retry_btn.visible = True
        self.back_error_btn.visible = True
        self.overlay.visible = True
        self._enable_tap_to_close()
        self._safe_update()

    async def _manual_retry(self):
        if self._is_closing:
            return
        self._is_final_error = False
        self._reconnect_count = 0
        self._show_progress("Reconnecting stream...")

        try:
            new_video = self._replace_video_control(self.resource, autoplay=True)
            if new_video is None or self._is_closing:
                return
            self._safe_update()
        except Exception as ex:
            logger.error("Manual retry playback failed: %s", ex)
            if not self._is_closing:
                self._show_final_error("Retry failed. Stream may be offline.")
            return
        self._start_watchdog()

    async def _save_current_position(self) -> None:
        """Capture and save playback position on player close for VOD streams."""
        try:
            if self.is_live or not self.video or not self.source_url:
                return
            pos = None
            dur = None
            try:
                pos_task = asyncio.create_task(self.video.get_current_position())
                pos = await asyncio.wait_for(pos_task, timeout=0.8)
            except Exception:
                pos = None
            try:
                dur_task = asyncio.create_task(self.video.get_duration())
                dur = await asyncio.wait_for(dur_task, timeout=0.8)
            except Exception:
                dur = None

            pos_sec = pos.in_seconds if pos else self._last_position
            dur_sec = dur.in_seconds if dur else self._last_duration

            # Only save for finite/VOD streams (duration > 0) with meaningful progress (> 3s)
            if dur_sec > 0 and pos_sec > 3:
                # If near the end (within 5s of completion), reset position to 0
                if pos_sec >= (dur_sec - 5):
                    pos_sec = 0.0
                await db_manager.update_history_position(
                    self.source_url, pos_sec, dur_sec
                )
                self._position_saved = True
                logger.info(
                    "close-path: handle_close saved position (%.1fs of %.1fs)",
                    pos_sec,
                    dur_sec,
                )
        except Exception as ex:
            logger.debug("Saving playback position failed: %s", ex)

    def _on_complete(self, e: ft.ControlEvent):
        if self._is_stale_video_event(e) or self._is_closing:
            return
        # flet-video forwards every completed-stream value, including the
        # `false` emitted by media_kit's stop() inside open(). Only an actual
        # true completion may end/reconnect playback.
        data = getattr(e, "data", None) if e is not None else None
        if data is not None and not data:
            return
        # Ignore zero-state completion pulses until real playback started.
        if not self._playback_started:
            return
        # Video finished — nothing is playing, so PiP auto-enter is disarmed.
        self._disarm_auto_pip()
        from components.player.handlers import handle_stream_complete

        if self.is_live:
            # A live playlist can report a sliding-window duration; it is
            # still live and must reconnect, never clear/overwrite a saved
            # position.
            handle_stream_complete(self, e)
            return
        # VOD reached its natural end: keep the last frame and let the user
        # leave with Back — no blocking "finished" overlay or Replay step.
        # Guard against a spurious completion signal fired while a resume
        # seek is still pending or long before the reported duration ends:
        # clearing the checkpoint there would erase the resume position.
        if self._initial_resume_position is not None or self._pending_seek is not None:
            logger.debug("Ignoring VOD complete while a resume seek is pending")
            return
        if self._last_duration <= 0 or self._last_position < max(
            0.0, self._last_duration - 5.0
        ):
            logger.debug(
                "Ignoring spurious VOD complete (pos=%.1f dur=%.1f)",
                self._last_position,
                self._last_duration,
            )
            return
        # Clear the resume checkpoint and report the end to deep-link controls.
        self._last_position = 0.0
        if self.source_url:
            with contextlib.suppress(Exception):
                loop = asyncio.get_running_loop()
                loop.create_task(
                    db_manager.update_history_position(
                        self.source_url, 0.0, self._last_duration
                    )
                )
        if self.control_url:
            with contextlib.suppress(Exception):
                loop = asyncio.get_running_loop()
                task = loop.create_task(
                    self._control_position_call("position", 0.0, self._last_duration)
                )
                _orphan_tasks.add(task)
                task.add_done_callback(_orphan_tasks.discard)

    # --- Close ---

    async def handle_close(self, e: ft.ControlEvent | None = None):
        if self._is_closing:
            return
        self._is_closing = True
        self._is_final_error = True
        self._cancel_watchdog()
        self._disarm_auto_pip()
        if (
            self._subtitle_delay_task is not None
            and not self._subtitle_delay_task.done()
        ):
            self._subtitle_delay_task.cancel()
        self._subtitle_delay_task = None
        try:
            await self._save_current_position()
            if self.control_url:
                await self._notify_ended()
            try:
                if self.video:
                    # 1. Async stop first — proper player cleanup
                    with contextlib.suppress(Exception):
                        # A wedged native stop must not leave Back stuck forever.
                        await asyncio.wait_for(self.video.stop(), timeout=2.0)
                    # 2. Hide the surface. Do NOT assign an empty playlist:
                    # flet-video 1.1.4's NativePlayer.remove raises RangeError on
                    # an empty list and can corrupt native playback (SIGSEGV).
                    self.video.visible = False
                    self.video.update()
            except Exception as ex:
                logger.debug("Ignored error while stopping video on close: %s", ex)
        finally:
            self._close_cleanup_done = True

    async def _on_back(self, e: ft.ControlEvent | None = None):
        await self.handle_close()
        if self.on_close:
            try:
                result = self.on_close()
                if hasattr(result, "__await__"):
                    await result
            except Exception as ex:
                logger.error("Error executing on_close callback: %s", ex)
