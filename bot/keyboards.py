from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.config import AppContent
from bot.db import ReviewRequest


def language_picker_kb() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="🇷🇺 Русский", callback_data="lang:ru"),
        InlineKeyboardButton(text="🇰🇿 Қазақша", callback_data="lang:kz"),
        InlineKeyboardButton(text="🇬🇧 English", callback_data="lang:en"),
    )
    return builder.as_markup()


def receipt_menu_kb(
    content: AppContent, lang: str, *, can_submit: bool, preview: bool,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if can_submit:
        label = "btn_check_pdf" if preview else "btn_submit"
        builder.row(InlineKeyboardButton(text=content.t(lang, label), callback_data="receipt:submit"))
    builder.row(InlineKeyboardButton(text=content.t(lang, "btn_change_lang"), callback_data="menu:lang"))
    return builder.as_markup()


def manual_review_kb(content: AppContent, lang: str, review_key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text=content.t(lang, "btn_manual_review"), callback_data=f"receipt:manual:{review_key}",
        ),
    ]])


def admin_request_kb(request_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Approve", callback_data=f"adm:approve:{request_id}"),
        InlineKeyboardButton(text="❌ Reject", callback_data=f"adm:reject:{request_id}"),
    ]])


def admin_reject_kb(request_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Use default reason", callback_data=f"adm:reject_default:{request_id}")],
        [InlineKeyboardButton(text="Cancel", callback_data="adm:cancel")],
    ])


def admin_pending_list_kb(requests: list[ReviewRequest], *, has_more: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for request in requests:
        icon = {"auto_verified": "📄", "test": "🧪"}.get(request.verification_mode, "⚠️")
        sender = "Test sender" if request.verification_mode == "test" else request.full_name[:20]
        builder.row(
            InlineKeyboardButton(
                text=f"{icon} Request #{request.id} · {sender}",
                callback_data=f"adm:open:{request.id}",
            ),
        )
    if has_more:
        builder.row(InlineKeyboardButton(text="Next →", callback_data=f"adm:pending:{requests[-1].id}"))
    return builder.as_markup()
