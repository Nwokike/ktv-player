"""AddCustomContentDialog — modal for adding M3U playlist or single channel."""

import asyncio
import time
from collections.abc import Awaitable, Callable

import flet as ft
from flet import Control, use_dialog

from core.constants import (
    ADD_CONTENT_COOLDOWN,
    LBL_NAME,
    LBL_NAME_HINT,
    LBL_PLAYLIST,
    LBL_SINGLE_CHANNEL,
    LBL_TYPE,
    LBL_URL,
    LBL_URL_HINT,
    MAX_NAME_LENGTH,
)
from hooks.use_storage import use_storage
from state.controller_ctx import ControllerMethodsCtx
from utils.notifications import notify, notify_warning


def _is_valid_url(url: str) -> bool:
    stripped = url.strip()
    return (
        stripped.startswith(("http://", "https://", "HTTP://", "HTTPS://"))
        and len(stripped) > 7
    )


def _can_add(
    url: str, last_add_time: float, name: str = "", add_type: str = "playlist"
) -> bool:
    if add_type == "channel" and not name.strip():
        return False
    if not _is_valid_url(url):
        return False
    if last_add_time > 0:
        return (time.time() - last_add_time) >= ADD_CONTENT_COOLDOWN
    return True


def _selected_add_type(selected, fallback: str) -> str:
    """Read SegmentedButton.selected across Flet versions (list or set)."""
    if isinstance(selected, str):
        return selected or fallback
    try:
        return next(iter(selected), fallback)
    except TypeError:
        return fallback


@ft.component
def AddCustomContentDialog(
    open: bool,
    on_close: Callable[[], None],
    on_added: Callable[[], Awaitable[None] | None],
) -> Control:
    add_type, set_add_type = ft.use_state("playlist")
    name, set_name = ft.use_state("")
    url, set_url = ft.use_state("")
    last_add, set_last_add = ft.use_state(0.0)
    is_adding, set_is_adding = ft.use_state(False)
    storage = use_storage()
    controller = ft.use_context(ControllerMethodsCtx)

    def _reset():
        set_name("")
        set_url("")
        set_add_type("playlist")
        set_last_add(0.0)

    async def _handle_add(e):
        if is_adding or not _can_add(url, last_add, name, add_type):
            return
        set_is_adding(True)
        try:
            final_url = url.strip()
            if add_type == "playlist":
                await storage.add_playlist("Playlist", final_url)
                _notify_success(
                    "✅ Playlist added! Select 'Custom' in the filter bar to view your channels."
                )
            else:
                final_name = name.strip() or "Channel"
                await storage.add_custom_channel(final_name, final_url)
                _notify_success(
                    "✅ Channel added! Select 'Custom' in the filter bar to view it."
                )
            set_last_add(time.time())
            _reset()
            on_close()
            result = on_added()
            if hasattr(result, "__await__"):
                asyncio.create_task(result)
        except Exception:
            _notify_warning("Failed to add content.")
        finally:
            set_is_adding(False)

    async def _handle_cancel(e):
        _reset()
        on_close()

    dialog: Control | None = None
    if open:
        # URL field — Enter submits the dialog
        url_field = ft.TextField(
            label=LBL_URL,
            hint_text=LBL_URL_HINT,
            value=url,
            on_change=lambda e: set_url(e.control.value),
            on_submit=_handle_add,
        )

        # Name field — only for single channels; Enter moves focus to URL field
        name_field = None
        if add_type == "channel":

            async def _on_name_submit(e):
                await url_field.focus()

            name_field = ft.TextField(
                label=LBL_NAME,
                hint_text=LBL_NAME_HINT,
                value=name,
                on_change=lambda e: set_name(e.control.value),
                on_submit=_on_name_submit,
                max_length=MAX_NAME_LENGTH,
            )

        dialog = ft.AlertDialog(
            modal=True,
            title=ft.Text("Add Custom Content"),
            content=ft.Column(
                controls=[
                    ft.Text(LBL_TYPE, size=14, weight=ft.FontWeight.W_600),
                    ft.SegmentedButton(
                        selected=[add_type],
                        on_change=lambda e: set_add_type(
                            _selected_add_type(e.control.selected, add_type)
                        ),
                        segments=[
                            ft.Segment(value="playlist", label=ft.Text(LBL_PLAYLIST)),
                            ft.Segment(
                                value="channel", label=ft.Text(LBL_SINGLE_CHANNEL)
                            ),
                        ],
                    ),
                    *([name_field] if name_field else []),
                    url_field,
                ],
                width=350,
                spacing=8,
                scroll=ft.ScrollMode.AUTO,
            ),
            actions=[
                ft.TextButton("Cancel", on_click=_handle_cancel),
                ft.FilledButton(
                    content=ft.Text("Add Content"),
                    on_click=_handle_add,
                    disabled=not _can_add(url, last_add, name, add_type) or is_adding,
                ),
            ],
            on_dismiss=lambda: on_close(),
        )

    use_dialog(dialog)

    has_pushed, set_has_pushed = ft.use_state(False)

    async def _sync_modal_stack():
        if open and not has_pushed and controller is not None:
            set_has_pushed(True)
            await controller.push_modal("add_content")
        elif (not open) and has_pushed and controller is not None:
            set_has_pushed(False)
            await controller.close_modal()

    ft.use_effect(_sync_modal_stack, [open])

    return ft.Container(height=0, visible=False)


_notify_success = notify
_notify_warning = notify_warning
