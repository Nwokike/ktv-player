import time

from services.ad_service import AdService


def test_interstitial_cooldown_is_armed_only_after_a_show():
    assert AdService.INTERSTITIAL_MIN_INTERVAL_SEC == 30.0
    AdService._last_interstitial_at = 0.0
    assert AdService._cooldown_ready()

    AdService._mark_shown()
    assert not AdService._cooldown_ready()

    AdService._last_interstitial_at = time.monotonic() - 61.0
    assert AdService._cooldown_ready()
    AdService._last_interstitial_at = 0.0
