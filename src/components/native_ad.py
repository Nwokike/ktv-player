"""NativeAdSlot — reactive, styled native ad placement for app surfaces."""

import flet as ft
from flet import Control

from core.theme import AppColors
from state.app_state import AppStateCtx


@ft.component
def NativeAdSlot(
    slot_key: str,
    variant: str = "medium",
) -> Control:
    """Render one placed native ad once UMP allows ads and the user is free.

    Subscribes to AppStateCtx so slots appear as soon as consent resolves and
    disappear immediately when premium unlocks. Returns a zero-height box when
    ineligible so layout stays stable.
    """
    state = ft.use_context(AppStateCtx)
    if not getattr(state, "ads_ready", False) or state.is_premium:
        return ft.Container(height=0, visible=False)

    try:
        page = ft.context.page
    except Exception:
        return ft.Container(height=0, visible=False)

    service = getattr(page, "ad_service", None)
    if service is None:
        return ft.Container(height=0, visible=False)
    ad = service.build_native_ad(page, variant=variant, slot_key=slot_key)
    if ad is None:
        return ft.Container(height=0, visible=False)

    card_bg = AppColors.get_card_bg(page)
    return ft.Container(
        content=ad,
        padding=ft.Padding.symmetric(horizontal=4, vertical=4),
        margin=ft.Margin.symmetric(horizontal=8, vertical=6),
        border_radius=16,
        bgcolor=card_bg,
        border=ft.Border.all(1, AppColors.get_border_color(page)),
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
    )
