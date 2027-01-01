"""Always-check updates: start, resume and reconnect trigger the update feed."""

from types import SimpleNamespace
from unittest import mock

import flet as ft
import pytest

import main as main_mod
from core.state import state


@pytest.fixture(autouse=True)
def _reset_state():
    state.reset()
    yield
    state.reset()


def _scheduled_update_check(controller, page) -> bool:
    return any(
        fn == controller.check_for_updates
        for fn, _args, _kwargs in page._run_task_calls
    )


@pytest.mark.parametrize(
    "lifecycle_state",
    [ft.AppLifecycleState.RESUME, ft.AppLifecycleState.SHOW],
)
def test_foreground_lifecycle_schedules_update_check(fake_page, lifecycle_state):
    controller = main_mod.AppController(fake_page)
    controller._on_lifecycle_save(SimpleNamespace(state=lifecycle_state))
    assert _scheduled_update_check(controller, fake_page)


@pytest.mark.parametrize(
    "lifecycle_state",
    [
        ft.AppLifecycleState.PAUSE,
        ft.AppLifecycleState.HIDE,
        ft.AppLifecycleState.DETACH,
        ft.AppLifecycleState.INACTIVE,
    ],
)
def test_background_or_inactive_lifecycle_does_not_check_for_updates(
    fake_page, lifecycle_state
):
    controller = main_mod.AppController(fake_page)
    controller._on_lifecycle_save(SimpleNamespace(state=lifecycle_state))
    assert not _scheduled_update_check(controller, fake_page)


def test_foreground_keeps_premium_and_consent_refreshes(fake_page):
    controller = main_mod.AppController(fake_page)
    premium = mock.MagicMock()
    premium.reconcile_if_due = mock.AsyncMock()
    ad_service = mock.MagicMock()
    ad_service.refresh_consent_on_resume = mock.AsyncMock()
    controller.premium = premium
    controller.ad_service = ad_service
    controller._on_foreground()
    scheduled = [fn for fn, _args, _kwargs in fake_page._run_task_calls]
    assert premium.reconcile_if_due in scheduled
    assert ad_service.refresh_consent_on_resume in scheduled
    assert controller.check_for_updates in scheduled


def test_connectivity_restore_schedules_update_check(fake_page, monkeypatch):
    monkeypatch.setattr("utils.notifications.notify", lambda *a, **k: None)
    controller = main_mod.AppController(fake_page)
    state.is_online = False
    controller._on_connectivity_change(
        SimpleNamespace(connectivity=[ft.ConnectivityType.WIFI])
    )
    assert state.is_online is True
    assert _scheduled_update_check(controller, fake_page)


def test_connectivity_loss_does_not_schedule_update_check(fake_page, monkeypatch):
    monkeypatch.setattr("utils.notifications.notify_warning", lambda *a, **k: None)
    controller = main_mod.AppController(fake_page)
    state.is_online = True
    controller._on_connectivity_change(
        SimpleNamespace(connectivity=[ft.ConnectivityType.NONE])
    )
    assert state.is_online is False
    assert not _scheduled_update_check(controller, fake_page)
