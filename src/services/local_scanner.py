import logging
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from core.constants import LOCAL_SCAN_MAX_DEPTH

logger = logging.getLogger(__name__)

VIDEO_EXTENSIONS = {
    ".mp4",
    ".mkv",
    ".webm",
    ".mov",
    ".m4v",
    ".3gp",
    ".mpeg",
    ".mpg",
    ".avi",
    ".flv",
    ".wmv",
    ".ts",
    ".ogv",
    ".m2ts",
}

# Directories we should never waste time scanning (Protected Android/System folders)
_EXCLUDED_DIRS = {
    "Android",
    "LOST.DIR",
    "data",
    "obb",
    "System Volume Information",
    "$RECYCLE.BIN",
}

_SKIP_ATTR = 0x0004


def _is_system_dir(dir_path: Path) -> bool:
    if os.name != "nt":
        return False
    try:
        attrs = os.stat(str(dir_path)).st_file_attributes
        return bool(attrs & _SKIP_ATTR)
    except (OSError, AttributeError):
        return False


@dataclass
class LocalVideo:
    name: str
    path: str
    size: int = 0
    duration: str = ""
    width: int = 0
    height: int = 0
    modified: float = 0.0
    thumbnail: str = ""
    content_uri: str = ""
    """MediaStore content URI (Android) — the only reliable delete handle."""


@dataclass
class VideoFolder:
    name: str
    path: str
    videos: list[LocalVideo] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.videos)


def _has_nomedia(dir_path: Path) -> bool:
    return (dir_path / ".nomedia").exists()


def _is_video_file(filepath: Path) -> bool:
    return filepath.suffix.lower() in VIDEO_EXTENSIONS


def _format_size(size_bytes: int) -> str:
    if size_bytes < 0:
        return "0 B"
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


def _format_modified(mtime: float) -> str:
    try:
        dt = datetime.fromtimestamp(mtime, tz=UTC)
        return dt.strftime("%b %d, %Y")
    except Exception:
        return ""


def scan_videos(
    root_paths: list[str],
    max_depth: int = LOCAL_SCAN_MAX_DEPTH,
) -> list[VideoFolder]:
    folder_map: dict[str, VideoFolder] = {}

    for root_str in root_paths:
        root = Path(root_str)

        # Fallback to direct os.listdir if root.exists() fails due to Android permissions
        filenames_list = []
        try:
            if root.exists() and root.is_dir():
                walk_iter = os.walk(root, followlinks=False)
            else:
                walk_iter = []
                if os.path.exists(root_str):
                    filenames_list = os.listdir(root_str)
        except Exception:
            walk_iter = []

        if filenames_list:
            v_files = []
            for fname in filenames_list:
                fpath = root / fname
                if _is_video_file(fpath):
                    try:
                        stat = fpath.stat()
                        v_files.append(
                            LocalVideo(
                                name=fname,
                                path=str(fpath),
                                size=stat.st_size,
                                modified=stat.st_mtime,
                            )
                        )
                    except (OSError, PermissionError):
                        continue
            folder_key = str(root)
            folder_name = root.name or str(root)
            if folder_key not in folder_map:
                folder_map[folder_key] = VideoFolder(
                    name=folder_name,
                    path=folder_key,
                )
            for vf in v_files:
                if not any(v.path == vf.path for v in folder_map[folder_key].videos):
                    folder_map[folder_key].videos.append(vf)

        for dirpath, dirnames, filenames in walk_iter:
            current = Path(dirpath)

            # Depth calculation
            try:
                depth = len(current.relative_to(root).parts)
            except ValueError:
                depth = 0

            if depth > max_depth:
                dirnames.clear()
                continue

            if _has_nomedia(current):
                dirnames.clear()
                continue

            if _is_system_dir(current):
                dirnames.clear()
                continue

            # Skip hidden and system folders
            dirnames[:] = [
                d for d in dirnames if not d.startswith(".") and d not in _EXCLUDED_DIRS
            ]

            video_files = []
            for fname in filenames:
                fpath = current / fname
                if _is_video_file(fpath):
                    try:
                        stat = fpath.stat()
                        video_files.append(
                            LocalVideo(
                                name=fname,
                                path=str(fpath),
                                size=stat.st_size,
                                modified=stat.st_mtime,
                            ),
                        )
                    except (OSError, PermissionError):
                        continue

            if video_files or str(current) == root_str:
                folder_name = current.name or str(current)
                folder_key = str(current)
                if folder_key not in folder_map:
                    folder_map[folder_key] = VideoFolder(
                        name=folder_name,
                        path=folder_key,
                    )
                for vf in video_files:
                    if not any(
                        v.path == vf.path for v in folder_map[folder_key].videos
                    ):
                        folder_map[folder_key].videos.append(vf)

    # Integrate Android MediaStore native discovery via PyJNIus on Android
    mediastore_videos = scan_android_mediastore()
    for vid in mediastore_videos:
        folder_key = str(Path(vid.path).parent)
        folder_name = Path(folder_key).name or folder_key
        if folder_key not in folder_map:
            folder_map[folder_key] = VideoFolder(
                name=folder_name,
                path=folder_key,
            )
        # Avoid duplicate video paths — but the duplicate is the one with the
        # delete handle, so keep its content_uri on the entry we keep,
        # otherwise deleting a merged row falls back to a blocked file delete.
        existing = next(
            (v for v in folder_map[folder_key].videos if v.path == vid.path), None
        )
        if existing is None:
            folder_map[folder_key].videos.append(vid)
        else:
            if vid.content_uri and not existing.content_uri:
                existing.content_uri = vid.content_uri
            if vid.width and not existing.width:
                existing.width = vid.width
            if vid.height and not existing.height:
                existing.height = vid.height

    valid_folders = [f for f in folder_map.values() if len(f.videos) > 0]
    result = sorted(valid_folders, key=lambda f: f.name.lower())
    for folder in result:
        folder.videos.sort(key=lambda v: v.name.lower())
    return result


import urllib.parse


def resolve_saf_path(path_str: str) -> str:
    """Convert Android SAF content URIs (e.g. content://...tree/primary%3ADownloads) to POSIX paths."""
    if not path_str:
        return ""
    if path_str.startswith("content://"):
        unquoted = urllib.parse.unquote(path_str)
        if "primary:" in unquoted:
            rel_part = unquoted.split("primary:")[-1]
            return os.path.join("/storage/emulated/0", rel_part.lstrip("/"))
    return path_str


def resolve_content_uri(uri: str) -> str:
    """Resolve a content:// URI to a real path when the provider exposes one.

    "Open with" sends MediaStore/SAF content URIs. Flet/media_kit needs a path,
    so query the provider's DATA column first; the primary: SAF mapping is the
    fallback. A provider that exposes neither is left as-is and the player
    reports the honest failure instead of guessing.
    """
    if not uri or not uri.startswith("content://"):
        return uri
    saf = resolve_saf_path(uri)
    if saf != uri:
        return saf
    try:
        from jnius import autoclass  # type: ignore[import-not-found]

        activity = _android_activity(autoclass)
        if not activity:
            return uri
        resolver = activity.getContentResolver()
        parsed = autoclass("android.net.Uri").parse(uri)
        cursor = resolver.query(parsed, ["_data"], None, None, None)
        if cursor is not None:
            try:
                if cursor.moveToFirst():
                    path = cursor.getString(0)
                    if path and os.path.exists(path):
                        return path
            finally:
                cursor.close()
    except Exception as ex:
        logger.debug("content URI path resolution failed: %s", ex)
    return uri


def scan_android_mediastore() -> list[LocalVideo]:
    """Scan Android MediaStore database via PyJNIus if running on Android."""
    videos: list[LocalVideo] = []
    try:
        from jnius import autoclass  # type: ignore[import-not-found]

        activity = _android_activity(autoclass)
        if not activity:
            return videos

        content_resolver = activity.getContentResolver()

        MediaStoreVideo = autoclass("android.provider.MediaStore$Video$Media")
        EXTERNAL_URI = MediaStoreVideo.EXTERNAL_CONTENT_URI
        ContentUris = autoclass("android.content.ContentUris")

        projection = [
            "_id",
            "_data",
            "_display_name",
            "_size",
            "date_modified",
            "width",
            "height",
        ]
        try:
            cursor = content_resolver.query(
                EXTERNAL_URI,
                [*projection, "orientation"],
                None,
                None,
                None,
            )
            orientation_idx = cursor.getColumnIndex("orientation") if cursor else -1
        except Exception:
            cursor = content_resolver.query(EXTERNAL_URI, projection, None, None, None)
            orientation_idx = -1
        if cursor is not None:
            try:
                while cursor.moveToNext():
                    media_id = cursor.getLong(0)
                    path = cursor.getString(1)
                    name = cursor.getString(2) or os.path.basename(path or "")
                    size = cursor.getLong(3)
                    mtime = cursor.getLong(4)
                    try:
                        width = int(cursor.getInt(5))
                        height = int(cursor.getInt(6))
                    except Exception:
                        width = height = 0
                    orientation = 0
                    if orientation_idx >= 0:
                        try:
                            orientation = int(cursor.getInt(orientation_idx)) % 360
                        except Exception:
                            orientation = 0
                    if orientation in (90, 270):
                        width, height = height, width
                    if path and os.path.exists(path):
                        videos.append(
                            LocalVideo(
                                name=name,
                                path=path,
                                size=size,
                                width=max(0, width),
                                height=max(0, height),
                                modified=mtime,
                                # Built through ContentUris so rows on
                                # secondary volumes (SD card) resolve too —
                                # a hand-written .../external/video/media/<id>
                                # only addresses primary storage.
                                content_uri=ContentUris.withAppendedId(
                                    EXTERNAL_URI, media_id
                                ).toString(),
                            )
                        )
            finally:
                cursor.close()
            logger.info("MediaStore via pyjnius returned %d videos", len(videos))
    except Exception as ex:
        logger.debug("MediaStore scan via pyjnius skipped/failed: %s", ex)

    return videos


def _android_activity(autoclass):
    import os as _os

    for cls_name in (
        _os.getenv("MAIN_ACTIVITY_HOST_CLASS_NAME"),
        "ng.kiri.ktvplayer.MainActivity",
        "net.flet.MainActivity",
        "com.flet.flet_android.MainActivity",
        "org.kivy.android.PythonActivity",
    ):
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
            continue
    return None


def delete_media_store_video(content_uri: str) -> bool:
    """Delete a video through MediaStore (works without storage permissions
    on Android 11+ where direct file deletes are blocked). True = the row
    was removed."""
    if not content_uri:
        return False
    try:
        from jnius import autoclass  # type: ignore[import-not-found]

        activity = _android_activity(autoclass)
        if not activity:
            return False
        Uri = autoclass("android.net.Uri")
        rows = activity.getContentResolver().delete(Uri.parse(content_uri), None, None)
        return int(rows) > 0
    except Exception as ex:
        logger.debug("MediaStore delete failed for %s: %s", content_uri, ex)
        return False


# Request code for the system delete-consent dialog.
_DELETE_REQUEST_CODE = 0x4B54


def build_delete_request(
    media_store_cls,
    resolver,
    content_uri: str,
    arraylist_cls,
    uri_cls,
):
    """Build the system delete-consent PendingIntent for one MediaStore item.

    ``createDeleteRequest`` is a **static method on ``android.provider.MediaStore``**
    (API 30+). It does not exist on ``MediaStore.Video.Media`` — calling it
    there raises ``has no attribute 'createDeleteRequest'`` and the system
    consent dialog never opens, which is why every delete failed on device.

    Split out from the pyjnius plumbing so it can be unit-tested off Android.
    """
    uris = arraylist_cls()
    uris.add(uri_cls.parse(content_uri))
    return media_store_cls.createDeleteRequest(resolver, uris)


def request_media_store_delete(content_uri: str) -> bool:
    """Ask the user to approve deleting a MediaStore item we don't own.

    Android 11+ raises a RecoverableSecurityException when the app touches
    another app's media. ``MediaStore.createDeleteRequest`` (API 30) shows
    the system consent dialog instead. The answer comes back through the
    activity, not through us, so the caller re-checks the row with
    :func:`media_store_exists`. True = the dialog was launched.
    """
    if not content_uri:
        return False
    try:
        from jnius import autoclass  # type: ignore[import-not-found]

        build_version = autoclass("android.os.Build$VERSION")
        if int(build_version.SDK_INT) < 30:
            return False

        activity = _android_activity(autoclass)
        if not activity:
            return False

        pending_intent = build_delete_request(
            autoclass("android.provider.MediaStore"),
            activity.getContentResolver(),
            content_uri,
            autoclass("java.util.ArrayList"),
            autoclass("android.net.Uri"),
        )
        activity.startIntentSenderForResult(
            pending_intent.getIntentSender(),
            _DELETE_REQUEST_CODE,
            None,
            0,
            0,
            0,
        )
        logger.info("Delete-consent dialog requested for %s", content_uri)
        return True
    except Exception as ex:
        logger.warning("Delete-consent request failed for %s: %s", content_uri, ex)
        return False


def media_store_exists(content_uri: str) -> bool | None:
    """Whether the row is still in MediaStore (confirms a consented delete).

    `None` means "could not ask" — a failed query must never be reported as
    a successful delete, which is what a plain False would do to the caller.
    """
    if not content_uri:
        return False
    try:
        from jnius import autoclass  # type: ignore[import-not-found]

        activity = _android_activity(autoclass)
        if not activity:
            return None
        Uri = autoclass("android.net.Uri")
        cursor = activity.getContentResolver().query(
            Uri.parse(content_uri), None, None, None, None
        )
        if cursor is None:
            return None
        try:
            return bool(cursor.getCount() > 0)
        finally:
            cursor.close()
    except Exception:
        return None


def delete_local_file(path: str) -> bool:
    """Fallback file delete. True when the file is gone afterwards."""
    if not path:
        return False
    try:
        os.remove(path)
        return True
    except FileNotFoundError:
        return True
    except OSError as ex:
        logger.debug("File delete failed for %s: %s", path, ex)
        return False


# --- Platform helpers (extracted from local_tab.py) ---


def get_default_scan_paths() -> list[str]:
    """Fallback paths if Flet StoragePaths service is unavailable."""
    import logging

    logger = logging.getLogger(__name__)
    paths = []

    home = Path.home()

    if os.name == "nt":
        for subdir in ("Videos", "Downloads", "Desktop"):
            p = home / subdir
            if p.exists() and p.is_dir():
                paths.append(str(p))
    else:
        # Desktop POSIX
        if home.exists() and home.name != "0":  # Exclude termux root
            paths.append(str(home))

        # Android Scoped-Storage safe fallback paths
        storage_root = Path("/storage")
        emulated_root = storage_root / "emulated" / "0"

        if emulated_root.exists():
            # Target specific public folders instead of the root
            for safe_folder in ("Movies", "Download", "DCIM", "Pictures", "Video"):
                target = emulated_root / safe_folder
                if target.exists() and target.is_dir():
                    paths.append(str(target))

    logger.info("Scan paths resolved: %s", paths)
    return paths
