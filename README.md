<p align="center">
  <img src="src/assets/icon.svg" alt="KTV Player" width="140" />
</p>

<h1 align="center">KTV Player</h1>

<p align="center">
  A high-performance, cross-platform IPTV rendering engine and local media player built with Python and Flet.
</p>

<p align="center">
  <a href="https://play.google.com/store/apps/details?id=ng.kiri.ktvplayer"><img src="https://img.shields.io/badge/Google_Play-Android-3DDC84?style=for-the-badge&logo=google-play&logoColor=white" alt="Google Play Store" /></a>
  <a href="https://github.com/Nwokike/ktv-player/releases/latest"><img src="https://img.shields.io/badge/Download_Windows-0078D6?style=for-the-badge&logo=windows&logoColor=white" alt="Windows" /></a>
  <a href="https://github.com/Nwokike/ktv-player/releases/latest"><img src="https://img.shields.io/badge/Download_Linux-FCC624?style=for-the-badge&logo=linux&logoColor=black" alt="Linux" /></a>
  <img src="https://img.shields.io/badge/Built_with-Flet_1.2.2-00B0FF?style=for-the-badge&logo=flutter&logoColor=white" alt="Flet" />
  <img src="https://img.shields.io/badge/Python-3.14-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python" />
</p>

---

## Download

| Platform | Download | Notes |
| :---: | :---: | :--- |
| 🤖 **Android** | [![Play Store](https://img.shields.io/badge/Google_Play-414141?style=flat-square&logo=google-play&logoColor=white)](https://play.google.com/store/apps/details?id=ng.kiri.ktvplayer) [![Uptodown](https://img.shields.io/badge/Uptodown-Download-brightgreen?style=flat-square&logo=uptodown&logoColor=white)](https://ktv-player.en.uptodown.com/android) | Recommended for Android mobile users |
| 🪟 **Windows** | [![Windows Release](https://img.shields.io/badge/Download_Windows_Release-0078D6?style=flat-square&logo=windows&logoColor=white)](https://github.com/Nwokike/ktv-player/releases/latest/download/KTV_Player_Setup.exe) | Automated setup installer with desktop shortcut integration (unsigned; SmartScreen may prompt until the app builds reputation or is signed) |
| 🐧 **Linux (Debian/Ubuntu)** | [![Linux DEB](https://img.shields.io/badge/Download_Linux_DEB-FCC624?style=flat-square&logo=linux&logoColor=black)](https://github.com/Nwokike/ktv-player/releases/latest/download/KTV_Player_amd64.deb) | Desktop package tailored for Ubuntu, Debian, Linux Mint & Pop!_OS |
| 🎩 **Linux (Fedora/RHEL)** | [![Linux RPM](https://img.shields.io/badge/Download_Linux_RPM-E91E63?style=flat-square&logo=redhat&logoColor=white)](https://github.com/Nwokike/ktv-player/releases/latest/download/KTV_Player_x86_64.rpm) | Desktop package tailored for Fedora, openSUSE, RHEL & CentOS |
| 🐧 **Linux runtime** | — | Packages declare their runtime deps; full desktop client needs `libwebkit2gtk-4.1-0` and `zenity` (and `libmpv2`) |
| 📦 **Linux (Universal Portable)** | [![Linux TAR.GZ](https://img.shields.io/badge/Download_Linux_TAR.GZ-9C27B0?style=flat-square&logo=linux&logoColor=white)](https://github.com/Nwokike/ktv-player/releases/latest/download/KTV_Player_linux_x86_64.tar.gz) | Universal standalone portable archive for Arch, Alpine, Steam Deck & all distros |

### Android Architecture Build Splits

| Variant | Download | Notes |
| :--- | :---: | :--- |
| 📱 **ARM64** (most phones/TVs) | [**ktv-arm64-v8a.apk**](https://github.com/Nwokike/ktv-player/releases/latest/download/ktv-arm64-v8a.apk) | Modern 64-bit Android devices — grab this one unless you know otherwise |
| 📱 **ARMv7** (older phones/TV boxes) | [**ktv-armeabi-v7a.apk**](https://github.com/Nwokike/ktv-player/releases/latest/download/ktv-armeabi-v7a.apk) | Legacy 32-bit Android devices |
| 💻 **x86_64** (emulators/ChromeOS) | [**ktv-x86_64.apk**](https://github.com/Nwokike/ktv-player/releases/latest/download/ktv-x86_64.apk) | Android emulators & Chromebooks |


---

## Screenshots

### Desktop & TV Experience

<p align="center">
  <img src="screenshots/dashboard_my_country.png" width="90%" alt="Home Dashboard" />
</p>
<p align="center"><em>Your home country channels load first — live indicators show stream status in real time</em></p>

<p align="center">
  <img src="screenshots/search_al_jazera_dark.png" width="90%" alt="Instant Search in Dark Mode" />
</p>
<p align="center"><em>Instant search across all channels — find Al Jazeera EN and AR feeds in one keystroke</em></p>

<p align="center">
  <img src="screenshots/Custom_add.png" width="90%" alt="Custom Playlists" />
</p>
<p align="center"><em>Add custom playlists or single channels</em></p>

<table>
  <tr>
    <td><img src="screenshots/category_tab.png" width="100%" alt="Browse by Category" /></td>
    <td><img src="screenshots/other_country.png" width="100%" alt="Browse by Region" /></td>
  </tr>
  <tr>
    <td align="center"><em>Browse by category — News, Business, Kids</em></td>
    <td align="center"><em>Explore regional collections worldwide</em></td>
  </tr>
</table>

<table>
  <tr>
    <td><img src="screenshots/custom_list.png" width="100%" alt="Custom Library" /></td>
  </tr>
  <tr>
    <td align="center"><em>Custom library — your personal channel collection</em></td>
  </tr>
</table>

### Mobile Experience

<table>
  <tr>
    <td width="50%"><img src="screenshots/mobile_home_light.png" width="280" alt="Mobile Home" /></td>
    <td width="50%"><img src="screenshots/mobile_search_light.png" width="280" alt="Mobile Search" /></td>
  </tr>
  <tr>
    <td align="center"><em>Home on mobile: your country channels first, live status on every card, paged for fast scrolling</em></td>
    <td align="center"><em>Search in one keystroke across every channel you have</em></td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%"><img src="screenshots/mobile_view.png" width="280" alt="Mobile Light Mode" /></td>
    <td width="50%"><img src="screenshots/mobile_view_dark_mode.png" width="280" alt="Mobile Dark Mode" /></td>
  </tr>
  <tr>
    <td align="center"><em>Compact mobile layout with live stream indicators</em></td>
    <td align="center"><em>Full dark mode for late-night watching</em></td>
  </tr>
</table>

<p align="center">
  <img src="screenshots/mobile_settings_dark.png" width="280" alt="Mobile Settings" />
</p>
<p align="center"><em>Settings: region focus, data controls, and premium status at a glance</em></p>

---

## Features

- **Local Video Library** — Automatically scans your device for all video files organized by folder. Respects `.nomedia`. Supports MKV, MP4, AVI, WebM, MOV, FLV, WMV, and more.
- **Open With KTV Player** — Register as the default video player on Android. Tap any video file and choose KTV Player.
- **Real-Time Stream Indicators** — Green/red dots validate streams in batches. Results cached with TTL eviction.
- **Smart Categorization** — Auto-groups channels by Country and Category from playlist metadata.
- **Custom Playlists** — Add any M3U8 URL or single stream. Stealth shortcodes for curated collections.
- **TV Remote Ready** — D-pad navigation with visible focus highlights and color transitions. Built for Android TV and Fire Stick.
- **Dark/Light Mode** — System-aware theme with Glassmorphism UI and premium color palette.
- **Offline-First** — 24-hour playlist cache. WAL-mode SQLite with NORMAL synchronous for instant history and favorites.
- **Deep Link Support** — Launch directly into any stream via `ktv://play?url=<base64>&title=...` with optional headers, subtitles, resume position, control callbacks and preferred quality from other apps.
- **Auto-Retry** — Failed streams automatically retry up to 3 times.
- **Multi-Format Playback** — MKV, HLS (.m3u8), DASH (.mpd), MP4, and more via libmpv.

## Architecture

| Layer | Technology |
|-------|-----------|
| Frontend | Flet (Python → Flutter) |
| Video | `flet-video` (libmpv) — MKV, HLS, DASH, MP4, AVI, WebM, MOV, FLV, WMV |
| Database | `aiosqlite` (async SQLite, WAL mode, NORMAL sync) |
| Network | `httpx` (async, connection pooling, limits) |
| Liveliness | TTL-bounded cache (500 entries, 5-min expiry) |
| Local Scan | `pathlib` recursive walk with `.nomedia` support |

## Storage layout

The app keeps three separate stores, following Flet's storage contract (documented in `.flet/README.md` when running under `flet run`):

- **`FLET_APP_STORAGE_DATA`** — durable state that survives app updates: the JSON database (favorites, history, settings, license), crash logs. Writes are atomic: a temp file beside the target, then a rename.
- **`FLET_APP_STORAGE_CACHE`** — rebuildable data the OS may purge at any time: playlist caches (free and premium), channel logos, video thumbnails, and liveliness verdicts. Everything here self-heals: a purged playlist refetches on the next launch, a purged logo re-downloads, a missing verdict re-probes within minutes.
- **`FLET_APP_STORAGE_TEMP`** — throwaway scratch (Python's `tempfile` points here automatically). Reserved for staged downloads; nothing durable is ever written there. Atomic-write temp files deliberately live beside their targets instead, because renaming across two directories fails when the locations are on different filesystems.

Snapshots never touch app storage: they go to the system gallery (MediaStore on Android, Pictures on desktop).

## Local Video Playback

KTV Player now plays videos stored on your device. The Local tab automatically discovers all video files across your device storage, grouped by folder — just like MX Player.

**Supported formats:** MKV, MP4, AVI, WebM, MOV, FLV, WMV, M4V, 3GP, MPEG, MPG, TS, M2TS, OGV, RM, RMVB, VOB, F4V, ASF, DIVX, XVID

**Open With:** On Android, you can set KTV Player as the default video player. When you tap a video file in any file manager, KTV Player will appear as an option.

## Deep Link Integration

KTV Player can be launched from other apps via deep links:

```
ktv://play?url=<base64-encoded-stream-url>
```

Example from another Flet app:
```python
encoded = base64.urlsafe_b64encode(stream_url.encode()).decode()
await page.launch_url(f"ktv://play?url={encoded}")
```

## Legal Disclaimer

KTV Player is a network utility and media player. It includes a built-in directory of publicly available, legal, free-to-air broadcasts. It does not contain, host, or distribute any copyrighted premium media. Users are solely responsible for ensuring they have the legal right to access any third-party networks they manually configure via the custom playlist integration.
