"""Ads: UMP consent, AdMob native cards and preloaded interstitials.

- UMP resolves consent on every launch (including deep-link launches). Ads
  are requested once UMP's can_request_ads() allows them: after a completed
  form that is true whether the user accepted or declined (the SDK serves
  non-personalized ads after a decline). A pending required form keeps it
  false until answered.
- Interstitials use AdPreloader (buffer 2) with the global 30s cooldown
  armed only when an ad opens.
- Native cards use NativeAd styled with the app's card/text colors.
"""

import asyncio
import logging
import time
from collections.abc import Callable

import flet as ft

from core.shared_services import get_shared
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
    # One global cooldown, armed only by a successful show.
    INTERSTITIAL_MIN_INTERVAL_SEC = 30.0
    _last_interstitial_at: float = 0.0

    @classmethod
    def _mark_shown(cls) -> None:
        cls._last_interstitial_at = time.monotonic()

    @classmethod
    def _cooldown_ready(cls) -> bool:
        if cls._last_interstitial_at <= 0.0:
            return True
        return (
            time.monotonic() - cls._last_interstitial_at
            >= cls.INTERSTITIAL_MIN_INTERVAL_SEC
        )

    def __init__(self, page: ft.Page):
        self.page = page
        self._consent_manager = None
        self._preloader = None
        self._on_interstitial_close: Callable | None = None
        self._can_request_ads: bool = True
        self._is_shutting_down: bool = False
        self.privacy_options_required: bool = False

    def get_banner_unit_id(self) -> str:
        return self.BANNER_ID

    def get_interstitial_unit_id(self) -> str:
        return self.INTERSTITIAL_ID

    def get_native_unit_id(self) -> str:
        return self.NATIVE_ID

    def _is_mobile(self) -> bool:
        try:
            return bool(self.page.platform.is_mobile())
        except Exception:
            return False

    def _ads_allowed(self) -> bool:
        return (
            _HAS_FLET_ADS
            and not self._is_shutting_down
            and not state.is_premium
            and self._is_mobile()
            and self._can_request_ads
            and bool(getattr(state, "ads_ready", False))
        )

    def _log_ad_error(self, e, context: str = "ad") -> None:
        message = getattr(e, "message", None) or getattr(e, "data", None) or str(e)
        code = getattr(e, "code", None)
        domain = getattr(e, "domain", None)
        logger.debug("%s error: %s (code=%s domain=%s)", context, message, code, domain)

    def _on_paid(self, e) -> None:
        try:
            logger.debug(
                "ad paid: value=%s %s precision=%s",
                getattr(e, "value", None),
                getattr(e, "currency_code", ""),
                getattr(e, "precision", None),
            )
        except Exception:
            pass

    # ── Consent Management (UMP) ──────────────────────────────────────────────

    async def gather_consent(self):
        """Run UMP consent flow; always runs on every launch (incl. deep links)."""
        if not _HAS_FLET_ADS:
            logger.info("flet_ads not available — ads disabled this build")
            self._can_request_ads = False
            state.ads_ready = True
            return
        if not self._is_mobile():
            self._can_request_ads = True
            state.ads_ready = True
            return
        try:
            cm = get_shared(self.page, "consent_manager", fta.ConsentManager)
            self._consent_manager = cm
            await cm.request_consent_info_update()
            await cm.load_and_show_consent_form_if_required()
            # can_request_ads() is true after a completed decision whether
            # the user accepted or declined (SDK serves non-personalized
            # after decline). It is false only while a required form is
            # unanswered or request info failed.
            self._can_request_ads = bool(await cm.can_request_ads())
            try:
                status = await cm.get_privacy_options_requirement_status()
                self.privacy_options_required = (
                    status == fta.PrivacyOptionsRequirementStatus.REQUIRED
                )
            except Exception:
                self.privacy_options_required = False
        except Exception as e:
            # Failed UMP request is not a refusal; keep requesting ads.
            logger.warning("UMP consent flow failed, allowing ad requests: %s", e)
            self._can_request_ads = True
        state.ads_ready = True
        if self._can_request_ads and not state.is_premium:
            await self.preload_interstitial()

    async def refresh_consent_on_resume(self) -> None:
        """Re-check UMP on foreground resume (re-prompts when required)."""
        if not _HAS_FLET_ADS or not self._is_mobile() or self._consent_manager is None:
            return
        try:
            await self._consent_manager.request_consent_info_update()
            await self._consent_manager.load_and_show_consent_form_if_required()
            self._can_request_ads = bool(await self._consent_manager.can_request_ads())
            state.ads_ready = True
        except Exception as e:
            logger.debug("UMP resume refresh failed: %s", e)

    async def show_privacy_options(self) -> str:
        """UMP privacy options form (UI entry only shown if UMP requires it)."""
        if not self._consent_manager:
            return "no_manager"
        try:
            await self._consent_manager.show_privacy_options_form()
            return "form_shown"
        except Exception as e:
            logger.warning("Privacy options form failed: %s", e)
            return f"error:{e}"

    # ── Native ads ────────────────────────────────────────────────────────────

    def build_native_ad(
        self,
        page: ft.Page | None,
        *,
        variant: str = "medium",
        slot_key: str = "",
    ):
        """Build a styled NativeAd card for a surface, or None when ineligible."""
        if (
            not _HAS_FLET_ADS
            or page is None
            or self._is_shutting_down
            or state.is_premium
            or not self._can_request_ads
            or not getattr(state, "ads_ready", False)
        ):
            return None
        try:
            is_mobile = bool(page.platform.is_mobile())
        except Exception:
            is_mobile = False
        if not is_mobile:
            return None
        try:
            from core.theme import AppColors

            is_dark = AppColors._is_dark(page)
            bg = AppColors.get_card_bg(page)
            text = AppColors.get_text(page)
            dim = AppColors.get_text_dim(page)
            small = variant == "small"
            style = fta.NativeAdTemplateStyle(
                template_type=(
                    fta.NativeAdTemplateType.SMALL
                    if small
                    else fta.NativeAdTemplateType.MEDIUM
                ),
                bgcolor=bg,
                corner_radius=12,
                primary_text_style=fta.NativeAdTemplateTextStyle(
                    color=text,
                    font_style=fta.NativeAdTemplateFontStyle.BOLD,
                ),
                secondary_text_style=fta.NativeAdTemplateTextStyle(color=dim),
                tertiary_text_style=fta.NativeAdTemplateTextStyle(
                    color=dim if is_dark else text
                ),
                call_to_action_text_style=fta.NativeAdTemplateTextStyle(
                    color="#FFFFFF",
                    bgcolor=AppColors.PRIMARY,
                    font_style=fta.NativeAdTemplateFontStyle.BOLD,
                ),
            )
            return fta.NativeAd(
                key=ft.ValueKey(f"native-ad-{slot_key}") if slot_key else None,
                unit_id=self.get_native_unit_id(),
                template_style=style,
                media_aspect_ratio=(
                    None if small else fta.NativeAdMediaAspectRatio.LANDSCAPE
                ),
                on_error=lambda e: self._log_ad_error(e, "NativeAd"),
                on_paid=self._on_paid,
            )
        except Exception:
            logger.debug("NativeAd build failed", exc_info=True)
            return None

    # ── Interstitials (AdPreloader) ───────────────────────────────────────────

    def _on_fullscreen_open(self, e=None) -> None:
        self._mark_shown()

    def _on_fullscreen_close(self, e=None) -> None:
        if self._is_shutting_down:
            return
        callback = self._on_interstitial_close
        if callback:
            if asyncio.iscoroutinefunction(callback):
                try:
                    self.page.run_task(callback)
                except Exception:
                    pass
            else:
                try:
                    callback()
                except Exception:
                    pass

    def _ensure_preloader(self):
        if self._preloader is not None or not _HAS_FLET_ADS:
            return self._preloader
        if not self._ads_allowed():
            return None
        try:
            preloader = fta.AdPreloader(
                ad_format=fta.PreloadAdFormat.INTERSTITIAL,
                unit_id=self.get_interstitial_unit_id(),
                buffer_size=2,
                on_load=lambda e: logger.debug("Interstitial preloaded"),
                on_error=lambda e: self._log_ad_error(e, "AdPreloader"),
                on_open=self._on_fullscreen_open,
                on_close=self._on_fullscreen_close,
                on_exhausted=lambda e: logger.debug("Interstitial preloader empty"),
                on_paid=self._on_paid,
            )
            self._preloader = preloader
            return preloader
        except Exception:
            logger.exception("Failed to create AdPreloader")
            return None

    async def preload_interstitial(self, on_close: Callable | None = None):
        if self._is_shutting_down:
            return
        self._on_interstitial_close = on_close
        if not _HAS_FLET_ADS or not self._is_mobile() or state.is_premium:
            return
        if not self._can_request_ads:
            return
        self._ensure_preloader()

    async def show_interstitial(self) -> bool:
        """Show a preloaded interstitial if gates and 30s cooldown allow."""
        if self._is_shutting_down:
            return False
        if not _HAS_FLET_ADS or state.is_premium or not self._is_mobile():
            return False
        if not self._can_request_ads:
            logger.info("Interstitial skipped: consent gate closed")
            return False
        if not self._cooldown_ready():
            logger.info(
                "Interstitial skipped: %.0fs cooldown active",
                time.monotonic() - self._last_interstitial_at,
            )
            return False
        preloader = self._preloader or self._ensure_preloader()
        if preloader is None:
            return False
        try:
            available = await preloader.get_available_count()
        except Exception:
            available = 1
        if available <= 0:
            logger.info("Interstitial skipped: no preloaded ad ready")
            return False
        try:
            await preloader.show()
            return True
        except Exception as ex:
            logger.debug("Interstitial show failed: %s", ex)
            return False

    async def close(self):
        self._is_shutting_down = True
        self._preloader = None
        self._consent_manager = None
        self._on_interstitial_close = None
