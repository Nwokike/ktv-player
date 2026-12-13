"""Bundled changelog shown by the version dialog when the app is up to
date — works fully offline. One line per release; keep the entry for the
current APP_VERSION in sync when bumping (guarded by tests)."""

CHANGELOG: dict[str, str] = {
    "2.3.0": (
        "- KTV Player appears in Android's Open with / Play with chooser for "
        "local video and audio files\n"
        "- Deep links from compatible external apps can carry subtitle tracks, a resume position "
        "and next/previous episode controls; the player applies them and "
        "switches episodes without leaving KTV\n"
        "- Picture-in-Picture is back on phones: the manifest flag is "
        "verified in both APK and AAB builds\n"
        "- Interstitials now respect a 60-second global cooldown, fire on "
        "episode starts and explicit next/previous, and never on endings or "
        "auto-advance\n"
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
