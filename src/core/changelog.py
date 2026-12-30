"""Bundled changelog shown by the version dialog when the app is up to
date — works fully offline. One line per release; keep the entry for the
current APP_VERSION in sync when bumping (guarded by tests)."""

CHANGELOG: dict[str, str] = {
    "2.4.1": (
        "- Player quality and audio chips now appear only when there is more "
        "than one option to choose; single-quality or single-audio streams "
        "no longer show a misleading chip"
    ),
    "2.4.0": (
        "- Flet 1.2.2 across the stack (Flutter 3.50, Android JDK 21 build, faster transfers)\n"
        "- Native ads styled to match the app replace banners across Home, Local, "
        "Search, History and Settings\n"
        "- Preloaded interstitials with the 30-second global cooldown, plus a "
        "scale-aware Home/History ad layout\n"
        "- Local library redesigned with full-bleed artwork cards, automatic "
        "portrait/landscape layouts, folder previews and a Play/Delete overflow menu\n"
        "- Playback end keeps the final frame and leaves exit to Back — no "
        "blocking finished/Replay overlay, and spurious early completion signals "
        "no longer erase resume checkpoints\n"
        "- Player quality and audio chips sit before speed and open the existing "
        "Player Settings dialog; labels stay compact, native tracks join HLS "
        "variants, and YouTube streams resolve to HLS with selectable qualities\n"
        "- Live channels and live links never resume, save positions, show "
        "completion cards or offer speed; quality switches keep live streams at the live edge\n"
        "- Subtitles list embedded tracks from the stream alongside sidecar "
        "tracks, respect the default track, and keep subtitle sync across track changes\n"
        "- Deep-link sessions report position periodically, send ended on exit, "
        "accept a preferred quality variant, and no longer leave dead loopback rows in history\n"
        "- Desktop window close saves state and exits cleanly; search gains "
        "clear/TV-focus handling, responsive filters, safer keyboard back keys, and updatable SnackBars\n"
        "- Modern Windows installer, Linux packages with declared runtime "
        "dependencies, and a JDK 21 / AGP 9.3 Android build"
    ),
    "2.3.0": (
        "- KTV Player appears in Android's Open with / Play with chooser for "
        "local video files — local playback opens straight in the player and "
        "closes back to the calling app\n"
        "- Deep links from compatible external apps can carry subtitle tracks "
        "and a resume position; playback starts directly in the player\n"
        "- Subtitle sync adjustment in the Subtitles dialog: shift subtitles "
        "earlier or later in 0.1s / 0.5s steps and reset to zero\n"
        "- Picture-in-Picture is back on phones: the manifest flag is "
        "verified in both APK and AAB builds\n"
        "- Interstitials now request after playback starts with a 30-second "
        "global cooldown and never delay the video\n"
        "- Downloaded and local MKV/MP4 playback no longer freezes from "
        "whole-file HLS probing; .m3u8 and .m3u playlists both work\n"
        "- System Back now saves and closes cleanly from deep links and the "
        "player, without the blank-screen/crash path\n"
        "- Flet 1.1.4 across the stack"
    ),
    "2.2.0": (
        "- Premium unlocks the channel pack (10,000+ channels across "
        "177 countries, the top channels in every field), keeps the "
        "YouTube channels from the free lineup, and removes ads on "
        "phones. Bought through your own Flutterwave checkout (APK, "
        "Windows, Linux)\n"
        "- Payments finish themselves: pay in the browser, the app "
        "unlocks on its own, and your receipt email carries the recovery "
        "ID\n"
        "- The Play Store build is free-only: ads on, no purchase UI\n"
        "- Speed control for every video except live channels\n"
        "- Contact the developer, rate 5 stars, and more Kiri apps now "
        "in Settings\n"
        "- A click confirms favorites and snapshots on Android and TV\n"
        "- Back button behaves: a tab returns Home, Home exits, a video "
        "saves its position\n"
        "- Deleting a local video now asks Android for permission and "
        "confirms the file is gone\n"
        "- Local video thumbnails and an always-visible options menu\n"
        "- Shimmer loading skeletons, clearer D-pad focus, fullscreen "
        "controls that fit the mode\n"
        "- Faster boot: the license check no longer delays the first frame\n"
        "- Fixes: crash on back press, empty channel list on Windows, "
        "filters resetting at launch, long video dates showing blank"
    ),
    "2.1.0": (
        "- In-player Quality switching for multi-variant HLS streams\n"
        "- In-player Audio Track selection with language labels\n"
        "- Android Picture-in-Picture (button + auto-enter while playing)\n"
        "- Auto-resume for VOD and local videos, with periodic checkpoints\n"
        "- Resume survives the Android system back gesture\n"
        "- In-player toast notifications work in fullscreen on phones\n"
        "- Rebuilt playback retry system — never a dead-end overlay\n"
        "- Full-title display in the player (no shrinking)\n"
        "- Deep links open fast and exit back to the calling app"
    ),
    "2.0.6": (
        "- Fullscreen notifications inside the video controls\n"
        "- Playback retry watchdog (10s network timeout, 20s stall guard)\n"
        "- Offline liveliness neutrality — no red dots while offline\n"
        "- Local-file subtitle picker fixed on Android"
    ),
}


def notes_for(version: str) -> str:
    """Changelog entry for a version, falling back to the latest entry."""
    return CHANGELOG.get(version) or next(reversed(CHANGELOG.values()), "")
