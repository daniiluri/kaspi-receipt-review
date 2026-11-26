from __future__ import annotations

import html
import logging
from dataclasses import replace

import yaml
from aiogram import Bot, F, Router
from aiogram.exceptions import ClientDecodeError, TelegramAPIError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.config import AppContent, ContentManager, Settings, format_kzt
from bot.db import Database, ReviewRequest
from bot.keyboards import admin_pending_list_kb, admin_reject_kb, admin_request_kb
from bot.states import AdminFlowStates

logger = logging.getLogger(__name__)
TELEGRAM_REQUEST_ERRORS = (TelegramAPIError, ClientDecodeError, OSError)


def build_admin_router() -> Router:
    router = Router(name="admin")
    router.message.register(cmd_reload_content, Command("reload"))
    router.message.register(cmd_pending_requests, Command("pending"))
    router.message.register(
        handle_rejection_reason, AdminFlowStates.waiting_reject_reason, ~Command("start", "lang")
    )
    request_id = r"[1-9][0-9]{0,17}"
    router.callback_query.register(cb_pending_page, F.data.regexp(rf"^adm:pending:{request_id}$"))
    router.callback_query.register(cb_open_request, F.data.regexp(rf"^adm:open:{request_id}$"))
    router.callback_query.register(cb_ask_approval, F.data.regexp(rf"^adm:approve:{request_id}$"))
    router.callback_query.register(cb_approve_request, F.data.regexp(rf"^adm:confirm:{request_id}$"))
    router.callback_query.register(cb_cancel_approval, F.data.regexp(rf"^adm:back:{request_id}$"))
    router.callback_query.register(cb_ask_rejection, F.data.regexp(rf"^adm:reject:{request_id}$"))
    router.callback_query.register(cb_reject_default, F.data.regexp(rf"^adm:reject_default:{request_id}$"))
    router.callback_query.register(cb_cancel_rejection, F.data == "adm:cancel")
    router.callback_query.register(
        cb_reconcile_review, F.data.regexp(rf"^adm:(?:delivered|undelivered):{request_id}$")
    )
    return router


def _is_admin(user_id: int | None, chat_id: int, settings: Settings) -> bool:
    return user_id is not None and chat_id in settings.admin_ids and (chat_id == user_id or chat_id < 0)


async def _admin_message(callback: CallbackQuery, settings: Settings) -> Message | None:
    message = callback.message
    if not isinstance(message, Message) or not _is_admin(callback.from_user.id, message.chat.id, settings):
        await callback.answer("Unauthorized", show_alert=True)
        return None
    return message


def _request_id(callback: CallbackQuery) -> int:
    return int(callback.data.rsplit(":", 1)[1])


def format_request_caption(request: ReviewRequest) -> str:
    badge = {
        "auto_verified": "📄 <b>PDF CHECKS PASSED</b>",
        "test": "🧪 <b>TEST REQUEST</b>",
    }.get(request.verification_mode, "⚠️ <b>MANUAL REVIEW REQUESTED</b>")

    username = f" @{html.escape(request.username)}" if request.username else ""
    sender = "Test sender"
    if request.verification_mode != "test":
        name = html.escape(request.full_name)
        sender = f'<a href="tg://user?id={request.user_id}">{name}</a>{username}'
    status = "needs reconciliation" if request.status == "delivery_unknown" else request.status
    lines = [badge, f"<b>Request #{request.id}</b> · {html.escape(status)}", f"Sender: {sender}"]
    if request.expected_amount_kzt is not None:
        lines.append(f"Expected amount: <b>{format_kzt(request.expected_amount_kzt)} ₸</b>")
    if request.parsed_summary:
        lines.append(html.escape(request.parsed_summary))
    if request.status == "pending" and request.verification_mode != "test":
        lines.append("Verify the incoming transfer in Kaspi before approving.")
    if request.status == "rejected" and request.admin_response:
        lines.append(f"Reason: {html.escape(request.admin_response[:120])}")
    if request.status == "delivery_unknown":
        lines.append("Check the previous review outcome, then record it here.")
    return "\n".join(lines)


def _media_caption(request: ReviewRequest, details: str) -> str:
    # Telegram limits media captions. The sender delivers long details separately.
    if len(details) <= 1024:
        return details
    return f"<b>Request #{request.id}</b>"


async def send_request_card(bot: Bot, chat_id: int, request: ReviewRequest) -> None:
    details = format_request_caption(request)
    caption = _media_caption(request, details)
    keyboard = None
    if request.status == "pending":
        keyboard = admin_request_kb(request.id)
    elif request.status == "delivery_unknown":
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Record as approved", callback_data=f"adm:delivered:{request.id}")],
            [InlineKeyboardButton(text="Reopen request", callback_data=f"adm:undelivered:{request.id}")],
        ])

    # Older versions accepted screenshots through manual review.
    if request.file_type == "photo":
        await bot.send_photo(chat_id=chat_id, photo=request.telegram_file_id, caption=caption, reply_markup=keyboard)
    else:
        await bot.send_document(
            chat_id=chat_id, document=request.telegram_file_id, caption=caption, reply_markup=keyboard,
        )
    if caption != details:
        await bot.send_message(chat_id=chat_id, text=details)


async def broadcast_request(bot: Bot, settings: Settings, request: ReviewRequest) -> None:
    for chat_id in settings.admin_ids:
        try:
            await send_request_card(bot, chat_id, request)
        except TELEGRAM_REQUEST_ERRORS as exc:
            logger.warning("Could not send request #%s to an admin chat (%s)", request.id, type(exc).__name__)


async def cmd_reload_content(
    message: Message, settings: Settings, content_manager: ContentManager,
) -> None:
    user_id = message.from_user.id if message.from_user else None
    if not _is_admin(user_id, message.chat.id, settings):
        return

    try:
        rules = content_manager.reload().kaspi
    except (OSError, ValueError, yaml.YAMLError) as exc:
        await message.answer(
            "❌ <b>Configuration reload failed.</b> The previous settings are active.\n"
            f"<code>{html.escape(str(exc))}</code>"
        )
        return
    amount = f"{format_kzt(rules.expected_amount_kzt)} ₸" if rules.expected_amount_kzt is not None else "any positive amount"
    recipient = html.escape(rules.expected_recipient) or "any recipient"
    await message.answer(
        f"✅ <b>Settings reloaded.</b>\nExpected amount {amount}\n"
        f"Recipient {recipient}\nMaximum receipt age {rules.max_receipt_age_hours} h"
    )


async def cmd_pending_requests(message: Message, settings: Settings, db: Database) -> None:
    user_id = message.from_user.id if message.from_user else None
    if _is_admin(user_id, message.chat.id, settings):
        await _send_pending_page(message, db, after_id=0)


async def _send_pending_page(message: Message, db: Database, after_id: int) -> None:
    page_size = 25
    requests = await db.list_pending_requests(limit=page_size + 1, after_id=after_id)
    if not requests:
        await message.answer("No more pending requests." if after_id else "No pending requests right now.")
        return
    await message.answer(
        "📋 <b>Receipt review queue</b>\nOpen a request to view the receipt.",
        reply_markup=admin_pending_list_kb(requests[:page_size], has_more=len(requests) > page_size),
    )


async def cb_pending_page(callback: CallbackQuery, settings: Settings, db: Database) -> None:
    message = await _admin_message(callback, settings)
    if message is not None:
        await _send_pending_page(message, db, _request_id(callback))
        await callback.answer()


async def cb_open_request(callback: CallbackQuery, bot: Bot, settings: Settings, db: Database) -> None:
    message = await _admin_message(callback, settings)
    if message is None:
        return
    request = await db.get_request(_request_id(callback))
    if request is None:
        await callback.answer("Request not found.", show_alert=True)
        return
    await send_request_card(bot, message.chat.id, request)
    await callback.answer()


async def _pending_request(callback: CallbackQuery, db: Database) -> ReviewRequest | None:
    request = await db.get_request(_request_id(callback))
    if request is None or request.status != "pending":
        await callback.answer("This request has already been handled or is unavailable.", show_alert=True)
        return None
    return request


async def cb_ask_approval(callback: CallbackQuery, settings: Settings, db: Database) -> None:
    message = await _admin_message(callback, settings)
    if message is None:
        return
    request = await _pending_request(callback, db)
    if request is None:
        return
    await message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Confirm approval", callback_data=f"adm:confirm:{request.id}"),
        InlineKeyboardButton(text="Back", callback_data=f"adm:back:{request.id}"),
    ]]))
    prompt = (
        "Confirm approval of this test request."
        if request.verification_mode == "test"
        else "Verify the incoming transfer in Kaspi before confirming approval."
    )
    await callback.answer(prompt, show_alert=True)


async def cb_cancel_approval(callback: CallbackQuery, settings: Settings, db: Database) -> None:
    message = await _admin_message(callback, settings)
    if message is None:
        return
    request = await _pending_request(callback, db)
    if request is not None:
        await message.edit_reply_markup(reply_markup=admin_request_kb(request.id))
        await callback.answer()


async def cb_approve_request(
    callback: CallbackQuery, bot: Bot, settings: Settings, db: Database, content_manager: ContentManager,
) -> None:
    message = await _admin_message(callback, settings)
    if message is None:
        return
    request = await _pending_request(callback, db)
    if request is None:
        return
    if not await db.approve_request(request.id, callback.from_user.id):
        await callback.answer("This request has already been handled.", show_alert=True)
        return

    content = content_manager.current
    text = content.t(request.user_language, "request_approved", request_id=request.id)
    notified = await _notify_sender(bot, request, text)
    await _update_request_card(bot, message.chat.id, message.message_id, replace(request, status="approved"))
    feedback = "Request approved." if notified else "Request approved. Sender notification could not be confirmed."
    await callback.answer(feedback, show_alert=not notified)


async def cb_reconcile_review(callback: CallbackQuery, bot: Bot, settings: Settings, db: Database) -> None:
    message = await _admin_message(callback, settings)
    if message is None:
        return
    request_id = _request_id(callback)
    approved = (callback.data or "").startswith("adm:delivered:")
    if not await db.resolve_uncertain_review(request_id, approved=approved, admin_id=callback.from_user.id):
        await callback.answer("This request has already changed.", show_alert=True)
        return
    request = await db.get_request(request_id)
    if request is not None:
        await _update_request_card(bot, message.chat.id, message.message_id, request)
    feedback = "Recorded as approved." if approved else "Request reopened. Open it from /pending."
    await callback.answer(feedback, show_alert=True)


async def cb_ask_rejection(
    callback: CallbackQuery, state: FSMContext, settings: Settings, db: Database,
) -> None:
    message = await _admin_message(callback, settings)
    if message is None:
        return
    request = await _pending_request(callback, db)
    if request is None:
        return

    # A reply disambiguates prompts in a group or after opening a second request.
    previous = await state.get_data()
    require_reply = message.chat.id < 0 or previous.get("prompt_message_id") is not None
    text = f"Reject request #{request.id}. Send a reason or tap Use default reason."
    if require_reply:
        text += "\n\nReply to this message to identify the request."
    prompt = await message.answer(text, reply_markup=admin_reject_kb(request.id))
    await state.set_data({
        "request_id": request.id,
        "card_chat_id": message.chat.id,
        "card_message_id": message.message_id,
        "prompt_message_id": prompt.message_id,
        "require_reply": require_reply,
    })
    await state.set_state(AdminFlowStates.waiting_reject_reason)
    await callback.answer()


async def cb_cancel_rejection(callback: CallbackQuery, state: FSMContext, settings: Settings) -> None:
    message = await _admin_message(callback, settings)
    if message is None:
        return
    data = await state.get_data()
    if data.get("prompt_message_id") != message.message_id:
        await callback.answer("This prompt has expired.", show_alert=True)
        return
    await state.clear()
    await _edit_rejection_prompt(message, "Rejection cancelled.")
    await callback.answer()


async def cb_reject_default(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    db: Database,
    content_manager: ContentManager,
) -> None:
    message = await _admin_message(callback, settings)
    if message is None:
        return
    data = await state.get_data()
    if (
        data.get("request_id") != _request_id(callback)
        or data.get("prompt_message_id") != message.message_id
        or await state.get_state() != AdminFlowStates.waiting_reject_reason.state
    ):
        await callback.answer("This prompt has expired.", show_alert=True)
        return
    request = await _pending_request(callback, db)
    await state.clear()
    if request is None:
        return
    content = content_manager.current
    reason = content.t(request.user_language, "default_reject_reason")
    feedback = await _reject_request(bot, db, content, request, callback.from_user.id, reason, data)
    if not await _edit_rejection_prompt(message, feedback):
        await callback.answer(feedback, show_alert=True)
        return
    await callback.answer()


async def handle_rejection_reason(
    message: Message,
    state: FSMContext,
    bot: Bot,
    settings: Settings,
    db: Database,
    content_manager: ContentManager,
) -> None:
    sender = message.from_user
    if sender is None or not _is_admin(sender.id, message.chat.id, settings):
        return
    reason = (message.text or "").strip()
    if not reason or len(reason) > 1000:
        await message.answer("Send a reason of up to 1,000 characters or tap Use default reason.")
        return

    data = await state.get_data()
    reply = message.reply_to_message
    if (reply and reply.message_id != data["prompt_message_id"]) or (not reply and data["require_reply"]):
        await message.answer(f"Reply to the active prompt for request #{data['request_id']}.")
        return
    request = await db.get_request(data["request_id"])
    await state.clear()
    if request is None or request.status != "pending":
        await message.answer("This request has already been handled or is unavailable.")
        return
    feedback = await _reject_request(bot, db, content_manager.current, request, sender.id, reason, data)
    await message.answer(feedback)


async def _edit_rejection_prompt(message: Message, text: str) -> bool:
    try:
        await message.edit_text(text)
    except TELEGRAM_REQUEST_ERRORS as exc:
        logger.warning("Could not update rejection prompt (%s)", type(exc).__name__)
        return False
    return True


async def _reject_request(
    bot: Bot,
    db: Database,
    content: AppContent,
    request: ReviewRequest,
    admin_id: int,
    reason: str,
    prompt_data: dict,
) -> str:
    if not await db.reject_request(request.id, admin_id, reason):
        return "This request has already been handled."

    text = content.t(request.user_language, "request_rejected", request_id=request.id, reason=html.escape(reason))
    notified = await _notify_sender(bot, request, text)
    await _update_request_card(
        bot, prompt_data["card_chat_id"], prompt_data["card_message_id"],
        replace(request, status="rejected", admin_response=reason),
    )
    return "Request rejected." if notified else "Request rejected. Sender notification could not be confirmed."


async def _notify_sender(bot: Bot, request: ReviewRequest, text: str) -> bool:
    try:
        await bot.send_message(chat_id=request.user_id, text=text)
    except TELEGRAM_REQUEST_ERRORS as exc:
        logger.warning("Could not notify sender about request #%s (%s)", request.id, type(exc).__name__)
        return False
    return True


async def _update_request_card(bot: Bot, chat_id: int, message_id: int, request: ReviewRequest) -> None:
    try:
        await bot.edit_message_caption(
            chat_id=chat_id, message_id=message_id,
            caption=_media_caption(request, format_request_caption(request)), reply_markup=None,
        )
    except TELEGRAM_REQUEST_ERRORS as exc:
        logger.warning("Could not update card for request #%s (%s)", request.id, type(exc).__name__)
