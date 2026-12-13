import asyncio
import logging
import time
from collections.abc import Callable

import flet as ft

from core.constants import AD_PRELOAD_MAX_RETRIES, AD_PRELOAD_RETRY_DELAY
from core.state import state

try:
    import flet_ads as fta

    _HAS_FLET_ADS = True
except ImportError:
    _HAS_FLET_ADS = False

logger = logging.getLogger(__name__)


class AdService:
    BANNER_ID = "ca-app-pub-5679949845754640/5591770463"
    INTERSTITIAL_ID = "ca-app-pub-5679949845754640/8701238822"
    NATIVE_ID = "ca-app-pub-5679949845754640/3451279517"
    # One global cooldown, armed only by a successful show. KTV's owner
    # policy is 30 s; rapid starts never stack ads, and an episode that
    # merely ended never triggers one.
    INTERSTITIAL_MIN_INTERVAL_SEC = 30.0
    _last_interstitial_at: float = 0.0

    @classmethod
    def _mark_shown(cls) -> None:
        cls._last_interstitial_at = time.monotonic()

    @classmethod
    def _cooldown_ready(cls) -> bool:
        # 0.0 is the "never shown" sentinel. Comparing it directly against
        # time.monotonic() made the first ad skip for a minute on a freshly
        # booted device/CI runner, where monotonic() can still be < 60.
        if cls._last_interstitial_at <= 0.0:
            return True
        return (
            time.monotonic() - cls._last_interstitial_at
            >= cls.INTERSTITIAL_MIN_INTERVAL_SEC
        )

    def __init__(self, page: ft.Page):
        self.page = page
        self.interstitial: fta.InterstitialAd | None = None
        self._on_interstitial_close: Callable | None = None
        self._preload_retry_count: int = 0
        self._ad_closed_event: asyncio.Event | None = None
        self._ad_loaded_event: asyncio.Event | None = None
        # Sherlock's model (the standard for ads/consent in these apps):
        # open by default, closed only when flet_ads itself is missing, and
        # an error during UMP falls back to allowing ads with a warning —
        # a failed consent call is not a denial.
        self._can_request_ads: bool = True
        self._shown_interstitial = None
        self._fresh_pending = False
        self._fresh_queued_at = 0.0
        self._fresh_ad = None
        self._generation = 0
        self._consent_manager = None
        self._is_shutting_down: bool = False

    def get_banner_unit_id(self) -> str:
        return self.BANNER_ID

    def get_interstitial_unit_id(self) -> str:
        return self.INTERSTITIAL_ID

    def get_native_unit_id(self) -> str:
        return self.NATIVE_ID

    # ── Consent Management (UMP) ──────────────────────────────────────────────

    async def gather_consent(self):
        """Run UMP consent flow. Only shows UI in regulated regions (EEA/UK)."""
        if not _HAS_FLET_ADS:
            logger.info("flet_ads not available — ads disabled this build")
            self._can_request_ads = False
            return
        try:
            if not self.page.platform.is_mobile():
                self._can_request_ads = True
                return
        except Exception:
            self._can_request_ads = True
            return
        try:
            self._consent_manager = fta.ConsentManager()
            if (
                hasattr(self.page, "services")
                and self._consent_manager not in self.page.services
            ):
                self.page.services.append(self._consent_manager)
            await self._consent_manager.request_consent_info_update()
            await self._consent_manager.load_and_show_consent_form_if_required()
            self._can_request_ads = await self._consent_manager.can_request_ads()
        except Exception as e:
            # Sherlock's policy: a failed UMP call is not a refusal, so
            # allow ads and say why. (Only an explicit can_request_ads()
            # answer of False disables them.)
            logger.warning("UMP consent flow failed, defaulting to allow ads: %s", e)
            self._can_request_ads = True

    async def show_privacy_options(self) -> str:
        """Open the UMP privacy options form if regulation requires it.

        Returns an honest outcome the UI can surface — never a silent no-op
        (Sherlock's contract):
          "form_shown" | "not_required" | "no_manager" | "error:<message>"
        """
        if not self._consent_manager:
            logger.warning("Privacy options requested but consent manager is missing")
            return "no_manager"
        try:
            status = (
                await self._consent_manager.get_privacy_options_requirement_status()
            )
        except Exception as e:
            logger.warning("Privacy options status check failed: %s", e)
            return f"error:{e}"
        if status != fta.PrivacyOptionsRequirementStatus.REQUIRED:
            logger.info("Privacy options form not required (status=%s)", status)
            return "not_required"
        try:
            await self._consent_manager.show_privacy_options_form()
            self._can_request_ads = await self._consent_manager.can_request_ads()
            logger.info(
                "Privacy options form shown, can_request_ads=%s", self._can_request_ads
            )
            return "form_shown"
        except Exception as e:
            logger.warning("Privacy options form failed to open: %s", e)
            return f"error:{e}"

    def _create_ad_container(self, ad_control: ft.Control) -> ft.Control:
        return ft.Container(
            content=ft.Column(
                [
                    ad_control,
                    ft.Text(
                        "This app is 100% free. Ads help support the developer.",
                        size=10,
                        color=ft.Colors.with_opacity(0.5, ft.Colors.ON_SURFACE),
                        text_align=ft.TextAlign.CENTER,
                    ),
                ],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=4,
            ),
            alignment=ft.Alignment.CENTER,
            padding=6,
            border_radius=16,
            bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.ON_SURFACE),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.1, ft.Colors.ON_SURFACE)),
            margin=ft.Margin(14, 4, 14, 4),
            expand=True,
        )

    def get_native_style_ad(self) -> ft.Control | None:
        if (
            not _HAS_FLET_ADS
            or state.is_premium
            or not self.page.platform.is_mobile()
            or not self._can_request_ads
        ):
            return None
        try:
            ad = fta.BannerAd(
                unit_id=self.get_banner_unit_id(),
                width=300,
                height=250,
                on_error=lambda e: logger.warning(
                    "BannerAd load error: %s", getattr(e, "data", e)
                ),
            )
            return self._create_ad_container(ad)
        except Exception:
            return None

    def get_standard_banner_ad(self) -> ft.Control | None:
        if (
            not _HAS_FLET_ADS
            or state.is_premium
            or not self.page.platform.is_mobile()
            or not self._can_request_ads
        ):
            return None
        try:
            ad = fta.BannerAd(
                unit_id=self.get_banner_unit_id(),
                width=320,
                height=100,
                on_error=lambda e: logger.warning(
                    "BannerAd load error: %s", getattr(e, "data", e)
                ),
            )
            return self._create_ad_container(ad)
        except Exception:
            return None

    def get_anchor_banner_ad(self) -> ft.Control | None:
        if (
            not _HAS_FLET_ADS
            or state.is_premium
            or not self.page.platform.is_mobile()
            or not self._can_request_ads
        ):
            return None
        try:
            ad = fta.BannerAd(
                unit_id=self.get_banner_unit_id(),
                width=320,
                height=50,
                on_error=lambda e: logger.warning(
                    "BannerAd load error: %s", getattr(e, "data", e)
                ),
            )
            return self._create_ad_container(ad)
        except Exception:
            return None

    async def preload_interstitial(self, on_close: Callable | None = None):
        if self._is_shutting_down:
            logger.debug("Preload skipped: ad service is shutting down")
            return
        self._on_interstitial_close = on_close
        self._ad_loaded_event = asyncio.Event()
        try:
            if (
                not _HAS_FLET_ADS
                or not self.page.platform.is_mobile()
                or state.is_premium
                or not self._can_request_ads
            ):
                self._ad_loaded_event.set()
                return

            logger.info("Preloading new InterstitialAd...")
            ad = fta.InterstitialAd(
                unit_id=self.get_interstitial_unit_id(),
                on_load=lambda e: (
                    logger.info("Interstitial ad preloaded successfully"),
                    self._ad_loaded_event.set(),
                ),
                on_error=lambda e: (
                    self._on_preload_error(e, on_close),
                    self._ad_loaded_event.set(),
                ),
                on_open=lambda e: self._mark_shown(),
                on_close=self._handle_close,
            )
            # Keep-alive: Flet's session drops unreferenced services after
            # every event, which can unregister an ad nobody has displayed
            # yet (the reason preloaded ads could vanish).
            if ad not in self.page.services:
                self.page.services.append(ad)
            self.interstitial = ad
            self._preload_retry_count = 0
        except Exception:
            logger.exception("Failed to preload InterstitialAd")
            if self._ad_loaded_event:
                self._ad_loaded_event.set()
            self._handle_preload_error(on_close)

    def _on_preload_error(self, e, on_close: Callable | None = None):
        logger.error(
            "Interstitial preload error: %s", e.data if hasattr(e, "data") else e
        )
        self._handle_preload_error(on_close)

    def _handle_preload_error(self, on_close: Callable | None = None):
        self.interstitial = None
        if self._preload_retry_count < AD_PRELOAD_MAX_RETRIES:
            self._retry_task = self.page.run_task(self._retry_preload, on_close)

    async def _retry_preload(self, on_close: Callable | None = None):
        self._preload_retry_count += 1
        await asyncio.sleep(AD_PRELOAD_RETRY_DELAY)
        if self.interstitial is None and not self._is_shutting_down:
            await self.preload_interstitial(on_close)

    async def close(self):
        """Cancel pending retries and release resources."""
        self._is_shutting_down = True
        self._generation += 1
        for ad in (self.interstitial, self._shown_interstitial):
            if ad is not None:
                _release_service(self.page.services, ad)
        retry = getattr(self, "_retry_task", None)
        if retry is not None and not retry.done():
            retry.cancel()
        self.interstitial = None
        self._shown_interstitial = None
        self._fresh_pending = False
        self._fresh_ad = None
        self._ad_loaded_event = None
        self._ad_closed_event = None
        self._on_interstitial_close = None

    async def _handle_close(self, e):
        closed = getattr(e, "control", None)
        if closed is None:
            logger.debug("Ignoring interstitial close without an ad identity")
            return
        if self._shown_interstitial is not closed:
            # A stale close from an older ad must not clear a newer ref/gate.
            if self._fresh_ad is closed:
                self._fresh_pending = False
                self._fresh_ad = None
            if self.interstitial is closed:
                self.interstitial = None
            return

        logger.info("Interstitial ad closed by user")
        if self._shown_interstitial is not None:
            _release_service(self.page.services, self._shown_interstitial)
            self._shown_interstitial = None
        if self.interstitial is closed:
            self.interstitial = None
        if self._fresh_ad is closed:
            self._fresh_pending = False
            self._fresh_ad = None

        if self._ad_closed_event is not None:
            self._ad_closed_event.set()
        if self._is_shutting_down:
            return

        if self._on_interstitial_close:
            if asyncio.iscoroutinefunction(self._on_interstitial_close):
                self.page.run_task(self._on_interstitial_close)
            else:
                self._on_interstitial_close()

        # Preload the next interstitial ad immediately for the next playback
        self.page.run_task(
            self.preload_interstitial,
            on_close=self._on_interstitial_close,
        )

    async def show_interstitial(self) -> bool:
        """Show or queue an interstitial; never wait for it to close.

        Same shape as Sherlock/Proot: a preloaded ad shows now, otherwise a
        fresh ad shows itself on load. The 30s cooldown is stamped only from
        the native `on_open` callback, once per successful show.
        """
        if self._is_shutting_down:
            logger.debug("Interstitial skipped: ad service is shutting down")
            return False
        if not _HAS_FLET_ADS or state.is_premium or not self.page.platform.is_mobile():
            return False
        if not self._cooldown_ready():
            logger.info(
                "Interstitial skipped: %.0fs cooldown active",
                time.monotonic() - self._last_interstitial_at,
            )
            return False
        gen = self._generation
        if self._fresh_pending:
            if time.monotonic() - self._fresh_queued_at < 30.0:
                logger.debug("Fresh interstitial still pending; not queuing another")
                return False
            # A load that never reports back must not wedge the gate forever.
            self._fresh_pending = False
            stale = self._fresh_ad
            if stale is not None:
                _release_service(self.page.services, stale)
                if self._shown_interstitial is stale:
                    self._shown_interstitial = None
            self._fresh_ad = None

        if self.interstitial is not None:
            ad_to_show = self.interstitial
            self.interstitial = None
            if self._is_shutting_down or gen != self._generation:
                _release_service(self.page.services, ad_to_show)
                return False
            # Strong ref until on_close: without it Flet's service GC can
            # unregister the ad mid-display.
            if (
                self._shown_interstitial is not None
                and self._shown_interstitial is not ad_to_show
            ):
                _release_service(self.page.services, self._shown_interstitial)
            self._shown_interstitial = ad_to_show
            try:
                if self._is_shutting_down or gen != self._generation:
                    _release_service(self.page.services, ad_to_show)
                    if self._shown_interstitial is ad_to_show:
                        self._shown_interstitial = None
                    return False
                logger.info("Showing preloaded interstitial ad...")
                await ad_to_show.show()
                # The preloaded ad's on_open already stamped the cooldown.
                return True
            except Exception:
                logger.exception("Failed to show preloaded interstitial ad")
                if self._shown_interstitial is ad_to_show:
                    self._shown_interstitial = None
                _release_service(self.page.services, ad_to_show)
                return False
            finally:
                self.page.run_task(self.preload_interstitial)

        async def _show(e):
            ad = e.control
            if self._is_shutting_down or gen != self._generation:
                if self._shown_interstitial is ad:
                    self._shown_interstitial = None
                _release_service(self.page.services, ad)
                if self._fresh_ad is ad:
                    self._fresh_pending = False
                    self._fresh_ad = None
                return
            try:
                logger.info("On-demand interstitial ad loaded. Showing now...")
                await ad.show()
                # The fresh ad's on_open stamps the 30s cooldown.
            except Exception:
                logger.exception("Failed to show on-demand ad")
                if self._shown_interstitial is ad:
                    self._shown_interstitial = None
                _release_service(self.page.services, ad)
            finally:
                if self._fresh_ad is ad:
                    self._fresh_pending = False
                    self._fresh_ad = None

        def _on_error(e):
            err = e.data if hasattr(e, "data") else str(e)
            logger.error("On-demand ad error: %s", err)
            failed = getattr(e, "control", None)
            if failed is None:
                logger.debug("Ignoring ad error without an ad identity")
                return
            _release_service(self.page.services, failed)
            if self._shown_interstitial is failed:
                self._shown_interstitial = None
            if self._fresh_ad is failed:
                self._fresh_pending = False
                self._fresh_ad = None

        if self._is_shutting_down or gen != self._generation:
            return False
        try:
            fresh_ad = fta.InterstitialAd(
                unit_id=self.get_interstitial_unit_id(),
                on_load=lambda e: self.page.run_task(_show, e),
                on_error=_on_error,
                on_open=lambda e: self._mark_shown(),
                on_close=self._handle_close,
            )
        except Exception:
            logger.exception("Failed to create on-demand interstitial ad")
            return False
        if self._is_shutting_down or gen != self._generation:
            _release_service(self.page.services, fresh_ad)
            return False
        if (
            self._shown_interstitial is not None
            and self._shown_interstitial is not fresh_ad
        ):
            _release_service(self.page.services, self._shown_interstitial)
        self._shown_interstitial = fresh_ad
        self._fresh_ad = fresh_ad
        if fresh_ad not in self.page.services:
            self.page.services.append(fresh_ad)
        self._fresh_pending = True
        self._fresh_queued_at = time.monotonic()
        logger.info("On-demand interstitial queued; it will show on load")
        return True


def _release_service(services: list, item) -> None:
    """Drop a spent service from the keep-alive list so Flet's service GC
    can unregister it; harmless if it is already gone (Sherlock pattern)."""
    try:
        services.remove(item)
    except (ValueError, AttributeError):
        pass
