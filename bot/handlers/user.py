from __future__ import annotations

import asyncio
import io
import logging
from dataclasses import asdict, dataclass
from secrets import token_hex

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import ClientDecodeError, TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Document, InlineKeyboardMarkup, Message, User
from aiohttp import ClientError

from bot.config import SUPPORTED_LANGS, AppContent, ContentManager, Settings, format_kzt
from bot.db import Database, DuplicateReceiptError
from bot.handlers.admin import broadcast_request
from bot.keyboards import language_picker_kb, manual_review_kb, receipt_menu_kb
from bot.services.kaspi_verifier import verify_kaspi_pdf
from bot.states import ReceiptFlowStates

MAX_RECEIPT_BYTES = 10 * 1024 * 1024
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReceiptSubmission:
    expected_amount_kzt: int | None
    receipt_number: str
    file_sha256: str
    telegram_file_id: str
    parsed_summary: str


def build_user_router() -> Router:
    router = Router(name="user")
    router.message.filter(F.chat.type == ChatType.PRIVATE)
    router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)
    router.message.register(cmd_start, CommandStart())
    router.message.register(cmd_lang, Command("lang"))
    router.callback_query.register(cb_language_picker, F.data == "menu:lang")
    router.callback_query.register(cb_set_language, F.data.startswith("lang:"))
    router.callback_query.register(cb_request_receipt, F.data == "receipt:submit")
    router.callback_query.register(cb_request_manual_review, F.data.regexp(r"^receipt:manual:[a-f0-9]{16}$"))
    router.message.register(handle_pdf_upload, F.document | F.photo)
    router.message.register(handle_pdf_upload, ReceiptFlowStates.waiting_pdf)
    return router


class _ReceiptTooLarge(ValueError):
    pass


class _ReceiptBuffer(io.BytesIO):
    def write(self, data: bytes, /) -> int:
        if self.tell() + len(data) > MAX_RECEIPT_BYTES:
            raise _ReceiptTooLarge
        return super().write(data)


async def _download_pdf(bot: Bot, document: Document) -> bytes:
    if document.file_size is not None and document.file_size > MAX_RECEIPT_BYTES:
        raise _ReceiptTooLarge
    with _ReceiptBuffer() as buffer:
        await bot.download(document.file_id, destination=buffer)
        return buffer.getvalue()


def _is_pdf(document: Document) -> bool:
    return (
        (document.file_name or "").lower().endswith(".pdf")
        or (document.mime_type or "").lower() == "application/pdf"
    )


def _can_submit(user_id: int, settings: Settings) -> bool:
    return not settings.preview_mode or user_id in settings.admin_ids


async def _language(db: Database, user_id: int) -> str:
    user = await db.get_user(user_id)
    return user.language if user else "ru"


def _home(
    content: AppContent, lang: str, user_id: int, settings: Settings,
) -> tuple[str, InlineKeyboardMarkup]:
    can_submit = _can_submit(user_id, settings)
    if settings.preview_mode:
        key = "preview_available" if can_submit else "preview_restricted"
    else:
        key = "welcome"
    return content.t(lang, key), receipt_menu_kb(content, lang, can_submit=can_submit, preview=settings.preview_mode)


async def _edit_or_send(callback: CallbackQuery, text: str, keyboard: InlineKeyboardMarkup | None = None) -> None:
    if not isinstance(callback.message, Message):
        return
    try:
        await callback.message.edit_text(text, reply_markup=keyboard)
    except TelegramBadRequest:
        await callback.message.answer(text, reply_markup=keyboard)


async def cmd_start(
    message: Message, state: FSMContext, db: Database, content_manager: ContentManager, settings: Settings,
) -> None:
    sender = message.from_user
    if sender is None or sender.id != message.chat.id:
        return
    await state.clear()
    if (
        not sender.is_bot
        and not settings.admin_ids
        and settings.admin_username
        and settings.admin_username == (sender.username or "").lower()
    ):
        admin_id = await db.resolve_admin(settings.admin_username, sender_id=sender.id)
        if admin_id is not None:
            settings.admin_ids = frozenset({admin_id})

    content = content_manager.current
    user = await db.get_user(sender.id)
    if user is None:
        await message.answer(content.language_prompt, reply_markup=language_picker_kb())
        return

    await db.touch_user_profile(sender.id, sender.username, sender.full_name)
    text, keyboard = _home(content, user.language, sender.id, settings)
    await message.answer(text, reply_markup=keyboard)


async def cmd_lang(message: Message, state: FSMContext, content_manager: ContentManager) -> None:
    await state.clear()
    await message.answer(content_manager.current.language_prompt, reply_markup=language_picker_kb())


async def cb_language_picker(
    callback: CallbackQuery, state: FSMContext, content_manager: ContentManager,
) -> None:
    await state.clear()
    await _edit_or_send(callback, content_manager.current.language_prompt, language_picker_kb())
    await callback.answer()


async def cb_set_language(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    content_manager: ContentManager,
    settings: Settings,
) -> None:
    lang = (callback.data or "").split(":", 1)[1]
    if lang not in SUPPORTED_LANGS:
        await callback.answer()
        return
    await state.clear()
    sender = callback.from_user
    await db.upsert_user(sender.id, sender.username, sender.full_name, lang)
    content = content_manager.current
    text, keyboard = _home(content, lang, sender.id, settings)
    await _edit_or_send(callback, text, keyboard)
    await callback.answer(content.t(lang, "language_saved"))


async def cb_request_receipt(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    content_manager: ContentManager,
    settings: Settings,
) -> None:
    lang = await _language(db, callback.from_user.id)
    content = content_manager.current
    if not _can_submit(callback.from_user.id, settings):
        await callback.answer(content.t(lang, "preview_restricted"), show_alert=True)
        return

    await state.clear()
    await state.set_state(ReceiptFlowStates.waiting_pdf)
    prompt = content.t(lang, "receipt_prompt")
    amount = content.kaspi.expected_amount_kzt
    if amount is not None:
        prompt += "\n\n" + content.t(lang, "expected_amount", amount=format_kzt(amount))
    await _edit_or_send(callback, prompt)
    await callback.answer()


async def handle_pdf_upload(
    message: Message,
    state: FSMContext,
    bot: Bot,
    db: Database,
    content_manager: ContentManager,
    settings: Settings,
) -> None:
    sender = message.from_user
    if sender is None or sender.id != message.chat.id:
        return
    lang = await _language(db, sender.id)
    content = content_manager.current
    if not _can_submit(sender.id, settings):
        await message.answer(content.t(lang, "preview_restricted"))
        return

    document = message.document
    if document is None or not _is_pdf(document):
        await message.answer(content.t(lang, "not_pdf"))
        return
    if not settings.preview_mode:
        # A new upload supersedes any manual-review button for an earlier PDF.
        await state.set_data({})

    try:
        pdf = await _download_pdf(bot, document)
    except _ReceiptTooLarge:
        await message.answer(content.t(lang, "receipt_too_large"))
        return
    except (TelegramAPIError, ClientDecodeError, ClientError, OSError) as exc:
        logger.warning("Could not download a receipt (%s)", type(exc).__name__)
        await message.answer(content.t(lang, "receipt_download_failed"))
        return

    rules = content.kaspi
    result = await asyncio.to_thread(
        verify_kaspi_pdf,
        pdf,
        expected_amount_kzt=rules.expected_amount_kzt,
        expected_recipient=rules.expected_recipient,
        max_age_hours=rules.max_receipt_age_hours,
        tz_offset_hours=settings.tz_offset_hours,
    )
    if result.recognized_kaspi_pdf and await db.is_receipt_used(result.receipt_number, result.file_sha256):
        await message.answer(content.t(lang, "err_duplicate_receipt"))
        return

    summary = result.format_summary()
    if not result.ok:
        key = result.error_key or "err_unreadable_pdf"
        reason = content.t(lang, key, **result.error_params)
        keyboard = None
        if result.recognized_kaspi_pdf and result.receipt_number and not settings.preview_mode:
            submission = ReceiptSubmission(
                rules.expected_amount_kzt,
                result.receipt_number,
                result.file_sha256,
                document.file_id,
                summary + "\nReview flag: " + content.t("en", key, **result.error_params),
            )
            review_key = token_hex(8)
            await state.set_data({"manual_submission": asdict(submission), "review_key": review_key})
            keyboard = manual_review_kb(content, lang, review_key)
        await message.answer(content.t(lang, "pdf_check_failed", reason=reason), reply_markup=keyboard)
        return

    assert result.receipt_number is not None
    if settings.preview_mode:
        identifiers = {result.file_sha256, result.receipt_number}
        tested = set((await state.get_data()).get("tested_receipts", []))
        if identifiers & tested:
            await message.answer(content.t(lang, "err_duplicate_receipt"))
            return
        await state.update_data(tested_receipts=sorted(tested | identifiers))
        await message.answer(content.t(lang, "preview_passed"))
        return

    submission = ReceiptSubmission(
        rules.expected_amount_kzt, result.receipt_number, result.file_sha256, document.file_id, summary,
    )
    await _queue_request(message, sender, lang, submission, state, bot, db, content, settings)


async def cb_request_manual_review(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    db: Database,
    content_manager: ContentManager,
    settings: Settings,
) -> None:
    sender = callback.from_user
    lang = await _language(db, sender.id)
    content = content_manager.current
    data = await state.get_data()
    review_key = (callback.data or "").rsplit(":", 1)[-1]
    if settings.preview_mode or review_key != data.get("review_key") or not isinstance(callback.message, Message):
        await callback.answer(content.t(lang, "manual_review_expired"), show_alert=True)
        return

    await callback.answer()
    await _queue_request(
        callback.message, sender, lang, ReceiptSubmission(**data["manual_submission"]),
        state, bot, db, content, settings, manual=True,
    )


async def _queue_request(
    message: Message,
    sender: User,
    lang: str,
    submission: ReceiptSubmission,
    state: FSMContext,
    bot: Bot,
    db: Database,
    content: AppContent,
    settings: Settings,
    *,
    manual: bool = False,
) -> None:
    await db.upsert_user(sender.id, sender.username, sender.full_name, lang)
    try:
        request = await db.create_request(
            user_id=sender.id,
            verification_mode="manual_review" if manual else "auto_verified",
            **asdict(submission),
        )
    except DuplicateReceiptError:
        await state.clear()
        await message.answer(content.t(lang, "err_duplicate_receipt"))
        return

    await state.clear()
    await broadcast_request(bot, settings, request)
    key = "manual_request_submitted" if manual else "request_submitted"
    await message.answer(content.t(lang, key, request_id=request.id))
