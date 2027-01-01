"""KTV Player — main entry point and AppController."""

import asyncio
import contextlib
import logging
import os
import urllib.parse

import flet as ft

import core.logger_handler  # noqa: F401
from components.player.immersive_player import ImmersivePlayer
from core.constants import (
    APP_NAME,
    CDN_HEADER_OVERRIDES,
    ERR_NETWORK,
    MSG_OFFLINE,
    MSG_ONLINE,
)
from core.logging_config import setup_logging
from core.state import state
from core.theme import AppTheme
from database.manager import db_manager
from hooks.use_focus_scope import FocusScope
from services.ad_service import AdService
from services.hls_proxy import HLSProxy
from services.liveliness_checker import LivelinessChecker
from services.premium_service import PremiumService

logger = logging.getLogger(__name__)

from core.url_validator import _is_valid_play_url, is_local_media_url

# Android ACTION_VIEW file opens arrive in three shapes: content://,
# file://, and (observed on Android 17) a bare /storage/... path. Only the
# first two match urlparse().scheme; the bare path must be recognised too,
# or the app simply renders the dashboard/onboarding and never plays.
_LOCAL_MEDIA_ROOTS = ("/storage/", "/sdcard/", "/mnt/", "/media/", "/home/", "/tmp/")
_MEDIA_EXTENSIONS = (
    ".mp4",
    ".mkv",
    ".webm",
    ".avi",
    ".mov",
    ".m4v",
    ".ts",
    ".m3u8",
    ".mp3",
    ".m4a",
    ".aac",
    ".flac",
    ".wav",
    ".ogg",
)
# Direct files bypass KTV's HLS rewriter; HLS/extensionless endpoints keep
# the old header/referer proxy behavior.
_DIRECT_MEDIA_EXTENSIONS = (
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
    ".flv",
    ".mpd",
    ".ts",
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


def _is_loopback_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return host in ("127.0.0.1", "localhost", "::1")


def _is_external_local_route(route: str, parsed) -> bool:
    """True for an Android ACTION_VIEW media target, whichever shape it has."""
    if parsed.scheme in ("file", "content"):
        return True
    if not route.startswith("/") or route in ("/", "/play", "/blank"):
        return False
    path = urllib.parse.unquote(route).lower()
    return path.startswith(_LOCAL_MEDIA_ROOTS) or path.endswith(_MEDIA_EXTENSIONS)


class AppController:
    def __init__(self, page: ft.Page):
        self.page = page
        self.ad_service: AdService | None = None
        self.premium: PremiumService | None = None
        # Which playlist tier the grid was last loaded under (None until
        # the first premium listener event records it).
        self._playlist_tier: str | None = None
        self.liveliness: LivelinessChecker | None = None
        self._loading_lock: asyncio.Lock | None = None
        # Separate from _loading_lock: channel loading must never block or
        # drop a playback request. v2.0.2 (549503a) made play_stream share
        # the loading lock, so a cold-start deep link was silently dropped
        # while the loader fetched remote playlists — a permanent blank
        # screen. This lock only suppresses duplicate concurrent plays.
        self._play_lock: asyncio.Lock | None = None
        self._is_player_closing: bool = False
        # True while a deep-linked video is the only view — closing it exits
        # to the calling app instead of popping to a cleared view stack.
        self._deep_link_open: bool = False
        # The player that owns the current deep-link close path. Scoping the
        # exit decision to this player stops a stale close-save from a
        # replaced player finishing/exiting the newly opened one.
        self._deep_link_player: object | None = None
        self.hls_proxy: HLSProxy | None = None
        # Explicit modal name stack so _handle_back can pop the
        # topmost dialog before popping a view.
        self._modal_stack: list[str] = []
        self._shutdown_done = False
        self._shutdown_lock: asyncio.Lock | None = None

    async def init(self):
        import sys

        from core.constants import APP_VERSION

        logger.info(
            "Starting %s v%s on Python %s (Flet %s)",
            APP_NAME,
            APP_VERSION,
            sys.version.split()[0],
            ft.__version__,
        )

        self.hls_proxy = HLSProxy()
        await self.hls_proxy.start()

        self.page.title = APP_NAME
        self.page.padding = 0
        self.page.spacing = 0

        self.page.fonts = {"Outfit": "assets/outfit.css"}
        self.page.theme = AppTheme.get_light_theme()
        self.page.dark_theme = AppTheme.get_dark_theme()
        self.page.theme.font_family = "Outfit"
        self.page.dark_theme.font_family = "Outfit"
        self.page.theme_mode = ft.ThemeMode.SYSTEM

        self.page.on_error = self._on_global_error

        # One FilePicker per page. Flet 1.2 auto-registers a Service when it
        # is constructed; the page attribute keeps a strong reference so the
        # session's service GC does not unregister it.
        file_picker = ft.FilePicker()
        self.page.file_picker = file_picker

        # Init services
        await db_manager.init_db()
        logger.info("Database storage initialized successfully")

        self.ad_service = AdService(self.page)
        self.page.ad_service = self.ad_service
        self.liveliness = LivelinessChecker(self.page)
        from services.update_service import UpdateService

        self.update_service = UpdateService()
        self._loading_lock = asyncio.Lock()

        # Premium (remove-ads): the signed license token is verified here
        # (offline, instant), but the Worker reconciliation is deferred to
        # _post_render_startup so a slow network cannot hold the first frame
        # hostage. page.premium mirrors the page.file_picker
        # pattern so SettingsScreen can reach the service.
        self.premium = PremiumService(self.page)
        self.page.premium = self.premium
        # Records the current tier (None -> first value never reloads) and
        # forces a channel reload whenever premium flips free<->premium.
        self.premium.add_listener(self._on_premium_tier_change)
        await self.premium.load_local()

        # Load saved state
        saved_country = await db_manager.get_setting("user_country")
        if saved_country:
            state.user_country = saved_country
        saved_terms = await db_manager.get_setting("accepted_terms")
        if saved_terms == "true":
            state.has_accepted_terms = True
            state.is_first_launch = False
        saved_theme = await db_manager.get_setting("theme_mode")
        if saved_theme == "dark":
            self.page.theme_mode = ft.ThemeMode.DARK
        elif saved_theme == "light":
            self.page.theme_mode = ft.ThemeMode.LIGHT

        # Load favorites into state — convert set from DB to list for ObservableList support
        urls = await db_manager.get_favorite_urls()
        state.favorites = list(urls)

        # Load history
        state.history = await db_manager.get_history()
        logger.info(
            "State loaded: region=%s, terms=%s, favorites=%d, history=%d",
            state.user_country or "default",
            state.has_accepted_terms,
            len(state.favorites),
            len(state.history),
        )

        # Restore liveliness verdicts (cache-dir store; a legacy DB copy is
        # migrated on first load)
        from services.liveliness import liveliness_cache
        from services.liveliness_store import load_cache

        cached_entries = await load_cache()
        liveliness_cache.load_from_db(cached_entries)

        # Lifecycle safety net: when the app is hidden (minimize, home),
        # persist the top player's position best-effort. Covers the exits
        # flet doesn't hook with an event (Android killing the app while
        # hidden) — pairs with the 10s in-play checkpoints.
        page = self.page
        self._previous_lifecycle = page.on_app_lifecycle_state_change
        page.on_app_lifecycle_state_change = self._on_lifecycle_save

        # Mount component frontend — AppShell manages routing, theme, nav.
        from app_shell import AppShell
        from state.controller_ctx import (
            ControllerMethods,
            ControllerMethodsCtx,
        )

        methods = ControllerMethods(
            refresh_channels=self.load_channels,
            play_stream=self.play_stream,
            pop_views=self._handle_back,
            push_modal=self.push_modal,
            pop_modal=self.pop_modal,
            close_modal=self.close_modal,
            check_for_updates=self.check_for_updates,
            open_version_dialog=self.open_version_dialog,
        )
        self._controller_methods = methods
        self.page.render(lambda: ControllerMethodsCtx(methods, lambda: AppShell()))
        logger.info("AppShell frontend mounted successfully")
        self.page.run_task(self._post_render_startup)

        # Connectivity service — replaces DNS-probe polling with native listener
        connectivity = ft.Connectivity()
        connectivity.on_change = self._on_connectivity_change
        self.connectivity = connectivity

        async def _init_connectivity():
            from flet import ConnectivityType

            try:
                result = await connectivity.get_connectivity()
                state.is_online = ConnectivityType.NONE not in result
            except Exception:
                pass

        self.page.run_task(_init_connectivity)

        # Update check in the background — pure GET + observable flip, so
        # it can never delay the deep-link fast path. Mandatory updates
        # open the version dialog on arrival.
        self.page.run_task(self.check_for_updates)

    async def check_for_updates(self, notify_if_latest: bool = False) -> None:
        """Check version.json on main for a newer build or announcement.
        Silent on failure; only a mandatory update auto-opens the dialog."""
        if not getattr(self, "update_service", None):
            return
        update_info = await self.update_service.check_for_update()
        if update_info:
            state.update_available = True
            state.update_data = update_info
            logger.info(
                "Update available: v%s (build %s, type=%s)",
                update_info.get("version"),
                update_info.get("build_number"),
                update_info.get("type"),
            )
            if update_info.get("mandatory"):
                self.open_version_dialog()
        elif notify_if_latest:
            from core.constants import APP_VERSION
            from utils.notifications import notify

            notify(f"✓ {APP_VERSION} is up to date")

    def open_version_dialog(self) -> None:
        """Open the version dialog (changelog when up to date, update UI
        when a newer build was found)."""
        from components.version_dialog import show_version_dialog

        show_version_dialog(self.page)

    def _on_foreground(self) -> None:
        """Refresh premium, ad consent and the update feed on foreground return."""
        premium = getattr(self, "premium", None)
        if premium is not None:
            self.page.run_task(premium.reconcile_if_due)
        ad_service = getattr(self, "ad_service", None)
        if ad_service is not None and not state.is_premium:
            self.page.run_task(ad_service.refresh_consent_on_resume)
        self.page.run_task(self.check_for_updates)

    def _on_lifecycle_save(self, e) -> None:
        """Checkpoint on hide, refresh + check updates on foreground return."""
        if getattr(e, "data", None) == "hidden":
            logger.info("close-path: lifecycle hidden -> checkpoint save")
            self._save_top_player_position()
        # Coming back to the foreground is the moment that matters: the
        # user often returns from the browser mid-checkout or after a
        # renewal. Typed state — the event carries e.state, not data
        # (data == "hidden" above matches nothing on flet 1.0.1; kept
        # for the original intent, untouched).
        if getattr(e, "state", None) in (
            ft.AppLifecycleState.RESUME,
            ft.AppLifecycleState.SHOW,
        ):
            self._on_foreground()
        previous = getattr(self, "_previous_lifecycle", None)
        if previous is not None:
            result = previous(e)
            if hasattr(result, "__await__"):
                # run_task takes a coroutine FUNCTION; handing it the
                # already-created coroutine raised TypeError and leaked
                # an un-awaited coroutine.
                async def _await_previous():
                    with contextlib.suppress(Exception):
                        await result

                self.page.run_task(_await_previous)

    def _on_connectivity_change(self, e):
        from flet import ConnectivityType

        was_online = state.is_online
        state.is_online = ConnectivityType.NONE not in e.connectivity
        if was_online and not state.is_online:
            logger.warning("Connectivity lost")
            # Reset liveliness to neutral — failed probes while offline would
            # paint every dot red. Checks resume on reconnect.
            from services.liveliness import liveliness_cache

            liveliness_cache.clear()
            try:
                from utils.notifications import notify_warning

                notify_warning(MSG_OFFLINE, persist=True)
            except Exception:
                pass
        elif not was_online and state.is_online:
            logger.info("Connectivity restored")
            try:
                from utils.notifications import notify

                notify(MSG_ONLINE)
            except Exception:
                pass
            self.page.run_task(self.check_for_updates)

    def _on_global_error(self, e):
        err_data = e.data if hasattr(e, "data") else str(e)
        # Suppress errors from the video player stopping (e.g., during back press)
        if self._is_player_closing:
            logger.debug("Global error during player close (suppressed): %s", err_data)
            self._is_player_closing = False
            return
        if self.page.views and any(v.route == "/play" for v in self.page.views):
            logger.debug("Global error during playback (suppressed): %s", err_data)
            return
        logger.error("Global error: %s", err_data)
        try:
            from utils.notifications import notify_warning

            notify_warning(ERR_NETWORK)
        except Exception:
            pass

    async def push_modal(self, name: str) -> None:
        """Push a named modal onto the stack. Call from
        AddCustomContentDialog (or future dialogs) on open."""
        self._modal_stack.append(name)
        self.page.update()

    async def close_modal(self) -> None:
        """Pop the top modal from the stack. Call from
        AddCustomContentDialog on_dismiss and _dismiss."""
        if self._modal_stack:
            self._modal_stack.pop()
        self.page.update()

    async def pop_modal(self, name: str) -> None:
        """Remove a specific named modal (not necessarily the top).

        Useful when a dialog is dismissed via a non-standard path
        and the caller knows exactly which modal to remove."""
        if name in self._modal_stack:
            self._modal_stack.remove(name)
        self.page.update()

    def _handle_back(self):
        """Back / Esc from a control (not the Android system back, which
        arrives as `view_pop`).

        Order: open modals, then a playing video (with the awaited position
        save), then the shell — where a non-Home tab returns Home and Home
        exits the app.
        """
        if self._modal_stack:
            self._modal_stack.pop()
            # Popping the tracker alone left the dialog on screen (it is a
            # real page dialog, not a view), so the next back press would
            # exit the app with a dialog still up.
            with contextlib.suppress(Exception):
                self.page.pop_dialog()
            self.page.update()
            return

        player = self._player_in_top_view()
        if player is not None:
            self._begin_player_close(player)
            return

        if self._deep_link_open:
            if len(self.page.views) > 1:
                self.page.views.pop()
                self.page.update()
            else:
                self.page.run_task(self._exit_to_caller)
            return

        self._handle_shell_back()

    async def _confirm_shell_pop(self, e) -> None:
        """Flet 1.1.4 system Back: block the framework pop, then decide.

        The old `/blank` underlay + `page.on_view_pop` hack is what made a
        deep-linked close look like a crash. The shell owns the decision:
        dialog -> player -> non-Home tab -> OS exit at the tabs root.
        """
        should_pop = False
        try:
            if self._modal_stack or self._player_in_top_view() or self._deep_link_open:
                self._handle_back()
            else:
                methods = getattr(self, "_controller_methods", None)
                on_non_home_tab = (
                    getattr(methods, "on_non_home_tab", None) if methods else None
                )
                if callable(on_non_home_tab) and on_non_home_tab():
                    self._handle_shell_back()
                else:
                    should_pop = True
        except Exception:
            logger.debug("system-back handling failed", exc_info=True)
        finally:
            with contextlib.suppress(Exception):
                await e.control.confirm_pop(should_pop)

    @staticmethod
    def _view_children(view) -> list:
        """The view's children as a list.

        `View.controls` is typed as a list, but Flet hands back a bare
        `Component` when a view holds exactly one child (the dashboard does).
        Iterating that directly raises `TypeError: 'Component' object is not
        iterable` — which is a crash on every back press.
        """
        children = getattr(view, "controls", None)
        if children is None:
            return []
        if isinstance(children, (list, tuple)):
            return list(children)
        return [children]

    def _player_in_top_view(self) -> ImmersivePlayer | None:
        """The ImmersivePlayer in the topmost view, if any."""
        if not self.page.views:
            return None
        for control in self._view_children(self.page.views[-1]):
            player = self._find_immersive_player(control)
            if player:
                return player
        return None

    def _begin_player_close(self, player: ImmersivePlayer) -> None:
        """Run the awaited close-save once, no matter how many paths ask.

        `_is_closing` alone is the in-progress flag: `_position_saved` is
        False for live streams and short playback, so gating on it let a
        second back press schedule a second close — and the second one
        popped whatever view was underneath.
        """
        if getattr(player, "_is_closing", False):
            logger.info("close-path: close already in flight, skipping duplicate")
            return
        logger.info("close-path: scheduling close-save")
        player._is_closing = True
        self.page.run_task(self._close_player_with_save, player)

    def _handle_shell_back(self) -> None:
        """Back on the dashboard: a non-Home tab returns Home, Home exits.

        The dashboard sits on a `/blank` underlay (see _ensure_back_underlay)
        so this handler — not the Android framework — owns the outcome.
        """
        methods = getattr(self, "_controller_methods", None)
        on_non_home_tab = getattr(methods, "on_non_home_tab", None) if methods else None
        if not callable(on_non_home_tab):
            # Shell state unknown (not mounted / mid-teardown). Exiting on a
            # guess would kill the app from a stray keypress.
            logger.info("Back on shell with unknown tab state — ignoring")
            return
        try:
            if on_non_home_tab():
                logger.info("Back on a non-Home tab -> Home")
                methods.go_home()
                return
        except Exception:
            logger.debug("Tab probe failed; leaving the shell alone", exc_info=True)
            return
        # On Home the pop would otherwise strand the user on the blank
        # underlay, so the exit is explicit.
        logger.info("Back on Home -> exit app")
        self.page.run_task(self._exit_app)

    def _ensure_back_underlay(self) -> None:
        """Put a view beneath the dashboard so Android back reaches Python.

        Flet's Dart system-back handler bails out when the top view is the
        only one (`page.dart` `_handleSystemPopRoute`: `views.length <= 1`),
        and the framework pops the route itself — the activity finishes
        without emitting `on_view_pop`, so no handler can save state or
        change tabs. This is the same underlay the deep-link path installs.
        """
        try:
            if not self.page.views:
                return
            if any(v.route == "/blank" for v in self.page.views):
                return
            self.page.views.insert(
                0, ft.View(route="/blank", bgcolor=ft.Colors.BLACK, padding=0)
            )
            self.page.update()
            logger.info("Back underlay installed beneath the dashboard")
        except Exception:
            logger.debug("Could not install the back underlay", exc_info=True)

    async def _post_render_startup(self) -> None:
        """Startup work that must not block the first frame."""
        # UMP consent + interstitial preload first (runs on every launch,
        # including deep-link launches) so ads can serve as soon as allowed.
        if state.is_premium:
            state.ads_ready = True
        else:
            try:
                await self.ad_service.gather_consent()
            except Exception:
                logger.warning("Ad startup failed", exc_info=True)

        try:
            await self.premium.reconcile()
        except Exception:
            logger.warning("Premium reconciliation failed", exc_info=True)
        # Steady-state check: renewals re-arm the token, revokes land, and
        # expiry is noticed even in a session left open for weeks. Hourly —
        # see premium_service for why not more often.
        self.premium.start_reconcile_loop()

    # --- Channel Loading ---

    async def load_channels(self, force=False):
        from core.app_loader import load_all_channels

        # force must survive this hop: it is the only way a tier flip
        # refetches instead of short-circuiting on the in-memory list
        # (it was silently dropped here before).
        await load_all_channels(self.page, self._loading_lock, force=force)

    def _on_premium_tier_change(self) -> None:
        """Refetch the base playlist the moment the tier flips.

        Premium unlocks swap the playlist source and its cache file;
        without this the grid keeps serving the free list until restart,
        because the provider's in-memory list short-circuits every fetch.
        """
        tier = "premium" if state.is_premium else "free"
        previous, self._playlist_tier = self._playlist_tier, tier
        if previous is None or previous == tier or not state.channels:
            return
        logger.info("Playlist tier %s -> %s: forcing channel reload", previous, tier)
        self.page.run_task(self.load_channels, True)

    # --- Playback ---

    async def play_stream(
        self,
        url: str,
        title: str | None = None,
        referer: str | None = None,
        headers: dict | None = None,
        from_deep_link: bool = False,
        extras: dict | None = None,
        player_only: bool = False,
    ):
        if not self._play_lock:
            self._play_lock = asyncio.Lock()

        if self._play_lock.locked():
            logger.info("play_stream locked, ignoring duplicate request")
            return

        player = None
        async with self._play_lock:
            # Entry + failure logging: the first statements in the play
            # path, so a click can never produce zero output again.
            logger.info("play_stream: %s", url)
            try:
                player = await self._do_play_stream(
                    url, title, referer, headers, from_deep_link, extras, player_only
                )
            except Exception:
                logger.exception("play_stream failed for %s", url)
                raise

        # start_playback can await native platform replies / YouTube
        # resolution. Do it outside the play lock so a slow or abandoned
        # start can never wedge every later channel tap behind the lock.
        if player is not None:
            await self._safe_start_playback(player)

    async def _do_play_stream(
        self,
        url: str,
        title: str | None = None,
        referer: str | None = None,
        headers: dict | None = None,
        from_deep_link: bool = False,
        extras: dict | None = None,
        player_only: bool = False,
    ) -> ImmersivePlayer | None:
        if not _is_valid_play_url(url):
            logger.warning("play_stream called with invalid URL: %s", url)
            from utils.notifications import notify_error

            notify_error("Invalid or blocked URL.")
            return

        # Determine title
        if not title or title.strip() == "Stream":
            channel = next((c for c in state.channels if c.get("url") == url), None)
            if channel and channel.get("name"):
                title = channel.get("name")
            else:
                parsed_url = urllib.parse.urlparse(url)
                path_segment = parsed_url.path or ""
                base_name = (
                    os.path.splitext(os.path.basename(path_segment))[0]
                    if path_segment
                    else ""
                )
                if base_name and base_name.lower() not in (
                    "playlist",
                    "index",
                    "manifest",
                    "master",
                    "live",
                    "stream",
                    "uwu",
                ):
                    title = urllib.parse.unquote(base_name)
                elif parsed_url.netloc:
                    title = parsed_url.netloc
                else:
                    title = "Stream"

        # Deep-link sessions from a loopback proxy carry a one-run port/token;
        # persisting that URL makes dead Recent rows. Caller controls resume
        # for these via the deep link's position/control API instead.
        ephemeral_deep_link = from_deep_link and _is_loopback_url(url)
        if not ephemeral_deep_link:
            state.add_to_history(url, title)
            with contextlib.suppress(Exception):
                await db_manager.save_history(url, title)

        headers = headers or {}
        referer_header = referer or headers.get("Referer")

        for pattern, hdrs in CDN_HEADER_OVERRIDES.items():
            if pattern in url:
                if not headers:
                    headers = hdrs
                if not referer_header:
                    referer_header = hdrs.get("Referer")
                break

        # KTV's HLS rewriter is for remote HLS/extensionless endpoints that
        # need headers. Direct media files and loopback proxy URLs (e.g.
        # /segment, our own proxy) must pass through; wrapping a direct file
        # made the proxy read it as a manifest and fail.
        parsed_url = urllib.parse.urlparse(url)
        host = (parsed_url.hostname or "").lower()
        path = parsed_url.path.lower()
        is_loopback = host in ("127.0.0.1", "localhost", "::1")
        is_direct_media = path.endswith(_DIRECT_MEDIA_EXTENSIONS)
        resource_url = url
        if (
            self.hls_proxy
            and not is_loopback
            and not is_direct_media
            and (
                referer_header or headers or any(p in url for p in CDN_HEADER_OVERRIDES)
            )
        ):
            resource_url = self.hls_proxy.get_proxy_url(
                target_url=url,
                referer=referer_header,
                headers=headers,
            )

        # A new play can arrive while an old player is still alive (warm
        # deep link, Open With, replaced view). Close the old native player
        # before building the new one so media_kit never owns two native
        # players; flet-video 1.1.4 corrupts the live player when a second
        # one starts.
        await self._close_existing_players()

        # Create player view immediately so the screen isn't blank.
        # Wrap ImmersivePlayer in a FocusScope so Escape/Back while
        # the player is active closes it natively (no parallel
        # page.on_keyboard_event handler). handle_close() runs
        # ImmersivePlayer cleanup (will_unmount) before the view pop.
        async def _player_on_back(e):
            await player.handle_close()
            self._close_player()

        # Favorite star only for in-app channel plays — deep links AND local
        # videos open the player without it (history is saved for both).
        # Source metadata lets the player re-pin quality/audio via the proxy.
        is_channel_play = not (from_deep_link or is_local_media_url(url))
        if from_deep_link:
            is_live = bool((extras or {}).get("live"))
        else:
            is_live = is_channel_play
        player = ImmersivePlayer(
            resource=resource_url,
            title=title,
            http_headers=headers,
            on_close=lambda: self._close_player(),
            ad_service=self.ad_service,
            show_favorite=is_channel_play,
            is_live=is_live,
            hls_proxy=self.hls_proxy,
            source_url=url,
            source_referer=referer_header,
            source_headers=headers or None,
            source_proxied=resource_url != url,
            subtitles=(extras or {}).get("subtitles") or [],
            resume_position=(extras or {}).get("position"),
            control_url=(extras or {}).get("control"),
            control_session=(extras or {}).get("session"),
            from_deep_link=from_deep_link,
            preferred_variant=(extras or {}).get("variant"),
            source_id=(extras or {}).get("source_id"),
        )

        player_view = ft.View(
            route="/play",
            controls=[
                FocusScope(child=player, on_back=_player_on_back),
            ],
            padding=0,
            can_pop=False,
            on_confirm_pop=lambda e: _confirm_player_pop(e, player),
        )

        async def _confirm_player_pop(e, player_inst):
            # Block the framework pop and run the same awaited close-save
            # funnel as the player's own Back button. Resolve the gesture even
            # if the close funnel throws, or Flet waits on it for minutes.
            try:
                await e.control.confirm_pop(False)
            except Exception:
                logger.debug("player confirm_pop failed", exc_info=True)
                return
            try:
                self._begin_player_close(player_inst)
            except Exception:
                logger.debug("player close funnel failed", exc_info=True)

        if player_only:
            # External ACTION_VIEW open: only now that the player view is
            # constructed is it safe to drop the shell. A duplicate/locked
            # play or a constructor failure leaves the dashboard intact
            # instead of an empty view stack.
            state.is_deep_link_launch = True
            self.page.views.clear()

        # Deep-linked players are the only view (the shell was cleared at
        # the deep-link launch) — closing them exits to the caller app.
        self._deep_link_open = from_deep_link
        self._deep_link_player = player if from_deep_link else None

        self.page.views.append(player_view)
        self.page.update()
        return player

    async def _close_existing_players(self) -> None:
        """Stop every ImmersivePlayer still present in the view tree.

        Called before a new player is built/replaces the view stack. A warm
        deep link or Open With can arrive while another player is alive;
        leaving both native players running corrupts playback."""
        seen: set[int] = set()
        for view in list(self.page.views):
            for ctrl in self._view_children(view):
                old_player = self._find_immersive_player(ctrl)
                if old_player is None or id(old_player) in seen:
                    continue
                seen.add(id(old_player))
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(old_player.handle_close(), timeout=3.0)

    def _view_for_player(self, player):
        """The page view currently owning ``player`` (None once replaced)."""
        for view in self.page.views:
            for ctrl in self._view_children(view):
                if ctrl is player or self._find_immersive_player(ctrl) is player:
                    return view
        return None

    def _close_player(self):
        if not self.page.views:
            return
        if self._deep_link_open and self.page.views[-1].route == "/play":
            # Closing a deep-linked player returns to the caller app.
            player = self._player_in_top_view()
            if player and getattr(player, "_close_cleanup_done", False):
                # handle_close() already saved/notified/stopped this player.
                self.page.run_task(self._exit_to_caller)
                return
            if player and not (
                getattr(player, "_is_closing", False)
                and getattr(player, "_position_saved", False)
            ):
                # Closing but not yet saved (e.g. a close raced in) — still
                # run the awaited close-save so the position is persisted.
                self._begin_player_close(player)
                return
            self.page.run_task(self._exit_to_caller)
        elif (
            len(self.page.views) > 1
            and getattr(self.page.views[-1], "route", None) == "/play"
        ):
            self._is_player_closing = True
            self.page.views.pop()
            self.page.update()

    async def _exit_to_caller(self):
        """Finish the app after a deep-linked video closes. The deep-link
        launch cleared the shell, so there is no in-app screen to return
        to — MX-Player-style back-to-caller."""
        self._deep_link_open = False
        self._deep_link_player = None
        await self._exit_app()

    async def shutdown(self) -> None:
        """Idempotent teardown shared by desktop close, page close and Android exit."""
        if self._shutdown_lock is None:
            self._shutdown_lock = asyncio.Lock()
        async with self._shutdown_lock:
            if self._shutdown_done:
                return
            self._shutdown_done = True

            from services.liveliness_checker import (
                shutdown_workers as shutdown_liveliness,
            )
            from services.logo_cache import shutdown_workers as shutdown_logos

            # Close active players: save position, send /ended, stop native video.
            if self.page and getattr(self.page, "views", None):
                seen: set[int] = set()
                for view in list(self.page.views):
                    for ctrl in self._view_children(view):
                        player = self._find_immersive_player(ctrl)
                        if player is None or id(player) in seen:
                            continue
                        seen.add(id(player))
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(player.handle_close(), timeout=4.0)

            shutdown_liveliness()
            shutdown_logos()
            with contextlib.suppress(Exception):
                if self.premium:
                    self.premium.shutdown()
            with contextlib.suppress(Exception):
                if self.ad_service:
                    await self.ad_service.close()

            try:
                from components.player.immersive_player import _orphan_tasks

                if _orphan_tasks:
                    await asyncio.wait_for(
                        asyncio.gather(*list(_orphan_tasks), return_exceptions=True),
                        timeout=2.0,
                    )
            except Exception:
                logger.debug(
                    "Pending position writes could not be awaited", exc_info=True
                )

            try:
                if getattr(self, "hls_proxy", None) is not None:
                    await self.hls_proxy.stop()
            except Exception:
                logger.debug("HLS proxy shutdown failed", exc_info=True)
            with contextlib.suppress(Exception):
                from services.http_client import close_http_client

                await close_http_client()
            with contextlib.suppress(Exception):
                await db_manager.close()

    async def _exit_app(self):
        """Finish the activity.

        Flet's window.close() is a desktop-only no-op on Android (its Dart
        closeWindow() guards isDesktopPlatform()), so the exit is
        activity.finish() via jnius.
        """
        from services import pip_service

        # Reset PiP auto-enter before finishing so the activity can never
        # re-enter PiP once the app is gone.
        await asyncio.to_thread(pip_service.set_auto_pip, False)
        exited = await asyncio.to_thread(pip_service.exit_app)
        if not exited:
            # The activity may still be settling after a Dart VM restart;
            # one fresh retry is cheap and avoids a stuck player view.
            await asyncio.sleep(0.2)
            exited = await asyncio.to_thread(pip_service.exit_app)
        if not exited:
            await self.shutdown()
            try:
                platform = getattr(self.page, "platform", None)
                if platform in (
                    ft.PagePlatform.LINUX,
                    ft.PagePlatform.WINDOWS,
                    ft.PagePlatform.MACOS,
                ):
                    await self.page.window.destroy()
                else:
                    await self.page.window.close()
            except Exception:
                pass

    async def open_external_media(self, uri: str, title: str | None = None) -> None:
        """Open an Android file/content/path intent as a player-only launch.

        Android 17 hands Flet a bare ``/storage/...`` path, while other
        providers use ``content://`` or ``file://``. Normalise all three,
        clear the shell, and reuse the deep-link close semantics so Back
        returns to the calling app instead of the dashboard/onboarding.
        """
        candidate = (uri or "").strip()
        if candidate.startswith("file://"):
            candidate = urllib.parse.unquote(urllib.parse.urlparse(candidate).path)
        elif candidate.startswith("content://"):
            from services.local_scanner import resolve_content_uri

            resolved = resolve_content_uri(candidate)
            if resolved:
                candidate = urllib.parse.unquote(resolved)
        else:
            candidate = urllib.parse.unquote(candidate)

        if not _is_valid_play_url(candidate):
            logger.warning("External media open rejected: %s", candidate[:120])
            from utils.notifications import notify_error

            notify_error("This file cannot be played.")
            return

        # A warm Open With can arrive while a player is still alive. Close it
        # before replacing the view stack so media_kit never owns two native
        # players; the flet-video 1.1.4 teardown bug is far more likely to
        # corrupt a live player when a second one starts.
        await self._close_existing_players()

        logger.info("External media open: %s", candidate)
        await self.play_stream(
            candidate,
            title,
            None,
            None,
            True,
            None,
            player_only=True,
        )

    # --- Deep Link ---

    def _handle_deep_link(self, route: str):
        from core.deeplink import parse_deep_link, parse_playback_extras

        url, title, referer, headers = parse_deep_link(route)
        extras = parse_playback_extras(route)
        if url:
            logger.info("Deep link URL valid, launching play_stream")
            # player_only: the shell is cleared inside _do_play_stream only
            # after the player view exists, so a locked/duplicate launch or a
            # constructor failure cannot leave an empty view stack.
            self.page.run_task(
                self.play_stream, url, title, referer, headers, True, extras, True
            )

    # --- Routing ---

    async def route_change(self, e=None):
        route = self.page.route
        logger.info("Route changed: %s", route)
        parsed = urllib.parse.urlparse(route)
        query_deeplink = (
            parsed.path in ("/", "")
            and bool(parsed.query)
            and "url" in urllib.parse.parse_qs(parsed.query)
        )
        launch_route = (
            parsed.scheme == "ktv"
            or _is_external_local_route(route, parsed)
            or query_deeplink
        )

        # Stop any active player when navigating away from /play. A deep-link
        # / external-open route is excluded: it replaces the player itself,
        # and scheduling an async close-save here races the new player's view
        # (the stale close-save could pop or exit the newly opened player).
        # _do_play_stream / open_external_media close the old player first.
        if route != "/play" and not launch_route and self.page.views:
            for v in self.page.views:
                if v.route == "/play":
                    for ctrl in self._view_children(v):
                        player = self._find_immersive_player(ctrl)
                        if player and not (
                            getattr(player, "_is_closing", False)
                            and getattr(player, "_position_saved", False)
                        ):
                            logger.info(
                                "close-path: route_change away from /play -> close-save"
                            )
                            player._is_closing = True
                            player._is_final_error = True
                            # Route through the awaited close-save so the
                            # position is persisted BEFORE playback stops.
                            # The old bare stop marked _is_closing without
                            # saving, which made view_pop's "already
                            # closing" guard skip its save whenever this
                            # event won the back-press race.
                            self.page.run_task(self._close_player_with_save, player)
                    break

        # 1. Deep Link from external apps or web browsers (ktv://)
        if parsed.scheme == "ktv":
            from core.deeplink import parse_deep_link

            url, _title, _referer, _headers = parse_deep_link(route)
            if not url:
                # Never clear the shell for a link that cannot play: the old
                # path left the user on a blank screen with no way back.
                from utils.notifications import notify_error

                notify_error("This link is invalid or has no playable URL.")
                return
            logger.info("KTV deep link detected, preparing player")
            # Deep link: player-only flow. The shell is cleared only once the
            # player view is constructed (player_only in _handle_deep_link),
            # so a locked/duplicate launch cannot strand an empty stack.
            self._handle_deep_link(route)
            return

        # 2. "Open With" local media (Android ACTION_VIEW)
        if _is_external_local_route(route, parsed):
            # Bare /storage/... paths are the shape Android 17 delivers; the
            # helper normalises content:// and file:// too, clears the shell
            # and enters the player-only close-to-caller flow.
            self.page.run_task(self.open_external_media, route)
            return

        # 2b. Deep Link fallback: Flet strips custom scheme → route is /?url=<base64>
        if query_deeplink:
            from core.deeplink import parse_deep_link

            candidate = f"ktv://play?{parsed.query}"
            url, _title, _referer, _headers = parse_deep_link(candidate)
            if not url:
                from utils.notifications import notify_error

                notify_error("This link is invalid or has no playable URL.")
                return
            logger.info("Deep link fallback detected via query parameter")
            # Keep every parameter (headers/subtitles/control/position),
            # not just url/title: the stripped-scheme path used to drop
            # exactly the fields the player needs. player_only defers the
            # shell clear until the player view exists.
            self._handle_deep_link(candidate)
            return

        # 3. AppShell handles all dashboard routing via the component tree.
        # Legacy /dashboard route handler was removed with the old views/ tree.
        # Player views (/play) are pushed by play_stream() above the shell.

    @staticmethod
    def _find_immersive_player(control) -> ImmersivePlayer | None:
        """Recursively walk `.content` and `.controls` to find an ImmersivePlayer
        nested inside FocusScope (KeyboardListener) or other wrappers."""
        if isinstance(control, ImmersivePlayer):
            return control
        if hasattr(control, "content") and control.content is not None:
            found = AppController._find_immersive_player(control.content)
            if found:
                return found
        children = getattr(control, "controls", None)
        if children is not None:
            for child in (
                children if isinstance(children, (list, tuple)) else [children]
            ):
                found = AppController._find_immersive_player(child)
                if found:
                    return found
        return None

    def view_pop(self, e):
        if not self.page.views:
            logger.info("close-path: view_pop ignored (no views)")
            return
        player = self._player_in_top_view()

        if player:
            if getattr(player, "_is_closing", False) and getattr(
                player, "_position_saved", False
            ):
                # A close already ran and saved this position.
                logger.info("close-path: view_pop skipped (already closing+saved)")
                return
            logger.info(
                "close-path: view_pop -> close-save (was_closing=%s)",
                getattr(player, "_is_closing", False),
            )
            self._begin_player_close(player)
            return

        top_route = getattr(self.page.views[-1], "route", "")
        if (
            top_route
            and top_route not in ("/", "", "/play", "/blank")
            # A pushed overlay (recently-watched, ...): back closes it, the
            # way 2.1.0 did, rather than exiting from underneath it.
            and len(self.page.views) > 1
        ):
            logger.info("close-path: view_pop on overlay %s", top_route)
            self.page.views.pop()
            self.page.update()
            return

        logger.info("close-path: view_pop on a shell view")
        if self._deep_link_open:
            if len(self.page.views) > 1:
                self.page.views.pop()
                self.page.update()
            return
        self._handle_shell_back()

    async def _close_player_with_save(self, player):
        """Persist position (awaited), then stop playback and pop/exit."""
        await self._persist_player_position(player)

        # Tell the calling app the session is over: it saves its own position and
        # stops the foreground service/proxy. Fire before teardown so the
        # loopback request can still use the player's last position.
        notify_ended = getattr(player, "_notify_ended", None)
        if callable(notify_ended):
            with contextlib.suppress(Exception):
                await notify_ended()

        # Release any native resources the player owns while the control
        # tree is still attached: a popped view detaches its controls, and a
        # detached control cannot invoke methods on the Dart side.
        teardown = getattr(player, "teardown", None)
        if callable(teardown):
            with contextlib.suppress(Exception):
                await teardown()

        # Stop the native player, then hide it. Never assign an empty
        # playlist: flet-video 1.1.4's NativePlayer.remove raises RangeError
        # on an empty list and can corrupt native playback (SIGSEGV).
        try:
            video = getattr(player, "video", None)
            if video is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(video.stop(), timeout=2.0)
                video.visible = False
                video.update()
        except Exception:
            pass

        player_view = self._view_for_player(player)
        deep_link_player = getattr(self, "_deep_link_player", None)
        owns_deep_link = bool(self._deep_link_open) and deep_link_player in (
            None,
            player,
        )
        if owns_deep_link and player_view is not None:
            # Deep-linked player: back exits to the caller app. Checked
            # before the plain pop — the blank underlay keeps a second view
            # beneath the player, so len(views) > 1 is true here too.
            self._deep_link_open = False
            self._deep_link_player = None
            logger.info("close-path: close-save -> exit to caller")
            await self._exit_to_caller()
        elif player_view is not None and len(self.page.views) > 1:
            logger.info("close-path: close-save -> pop view")
            self._is_player_closing = True
            if self.page.views[-1] is player_view:
                self.page.views.pop()
            else:
                # The player was replaced while this close-save was awaiting
                # (warm deep link / Open With): remove only its own view,
                # never pop the newer player that is now on top.
                self.page.views.remove(player_view)
            self.page.update()
        elif player_view is None:
            logger.info("close-path: close-save -> player already replaced")

    def _save_top_player_position(self):
        """Best-effort checkpoint save for the top-most player (lifecycle
        'hidden'). Fire-and-forget: the app is being hidden, so the loop
        may only have a moment — better a late checkpoint than none."""
        if not self.page.views:
            return
        for ctrl in self._view_children(self.page.views[-1]):
            player = self._find_immersive_player(ctrl)
            if player and not getattr(player, "_is_closing", False):
                try:
                    self.page.run_task(self._persist_player_position, player)
                except Exception:
                    logger.debug("Lifecycle checkpoint save failed", exc_info=True)
                return

    async def _persist_player_position(self, player) -> None:
        """VOD-only position save, awaited so it completes before teardown."""
        try:
            pos_sec = player._last_position
            dur_sec = player._last_duration
            if getattr(player, "is_live", False):
                logger.debug("close-path: live stream position save skipped")
                return
            if player.source_url and dur_sec > 0 and pos_sec > 3:
                if pos_sec >= (dur_sec - 5):
                    pos_sec = 0.0
                await db_manager.update_history_position(
                    player.source_url, pos_sec, dur_sec
                )
                player._position_saved = True
                logger.info(
                    "close-path: position saved (%s at %.1fs of %.1fs)",
                    str(player.source_url)[:80],
                    pos_sec,
                    dur_sec,
                )
            else:
                logger.info(
                    "close-path: position save skipped (has_url=%s dur=%.1f pos=%.1f)",
                    bool(player.source_url),
                    dur_sec,
                    pos_sec,
                )
        except Exception:
            logger.debug("Persisting position on close failed", exc_info=True)

    async def _safe_start_playback(self, player):
        try:
            await player.start_playback()
        except Exception:
            logger.exception("Failed to start playback")
            try:
                from utils.notifications import notify_error

                notify_error("Playback failed")
            except Exception:
                pass


async def main(page: ft.Page):
    setup_logging()
    controller = AppController(page)
    await controller.init()

    page.on_route_change = controller.route_change
    # Root-shell system Back: the controller decides (dialog -> player ->
    # tab -> OS exit).
    if page.views:
        page.views[0].can_pop = False
        page.views[0].on_confirm_pop = controller._confirm_shell_pop
        page.update()

    async def _on_close(e=None):
        await controller.shutdown()

    page.on_close = _on_close

    # Desktop close runs cleanup before the process exits (Flet terminates
    # immediately on window close without prevent_close).
    try:
        is_desktop = page.platform in (
            ft.PagePlatform.LINUX,
            ft.PagePlatform.WINDOWS,
            ft.PagePlatform.MACOS,
        )
    except Exception:
        is_desktop = False
    if is_desktop:
        page.window.prevent_close = True

        async def _on_window_event(e):
            if getattr(e, "type", None) == ft.WindowEventType.CLOSE:
                await controller.shutdown()
                with contextlib.suppress(Exception):
                    await page.window.destroy()

        page.window.on_event = _on_window_event

    await controller.route_change()


if __name__ == "__main__":
    ft.run(main, assets_dir="assets")
