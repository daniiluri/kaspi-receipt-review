from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
import yaml
from aiogram import Bot
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageReplyMarkup,
    EditMessageText,
    SendDocument,
    SendMessage,
)
from aiogram.types import Chat, Message
from fpdf import FPDF

from bot.config import ContentManager, Settings
from bot.db import Database
from bot.main import build_dispatcher

ADMIN_ID = 41
SENDER_ID = 42


def _receipt(amount: int = 100, *, number: str = "TEST123456", brand: str = "Kaspi.kz") -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    now = datetime.now(timezone(timedelta(hours=5))) - timedelta(minutes=1)
    text = f"TEST FIXTURE\n{brand}\nAmount: {amount} KZT\nReceipt No: {number}\n{now:%d.%m.%Y %H:%M}"
    pdf.multi_cell(0, 6, text)
    return bytes(pdf.output())


@pytest_asyncio.fixture
async def app(tmp_path, monkeypatch):
    sample = Path(__file__).resolve().parents[1] / "config/content.yaml"
    path = tmp_path / "content.yaml"
    path.write_bytes(sample.read_bytes())
    settings = Settings("123456:test", frozenset({ADMIN_ID}), path, tmp_path / "test.db", 5, preview_mode=False)
    manager = ContentManager(path)
    db = Database(settings.db_path)
    await db.connect()
    failures = set()
    files = {}
    message_id = 100

    async def telegram(_bot, method, **_kwargs):
        nonlocal message_id
        if (type(method), getattr(method, "chat_id", None)) in failures:
            raise TelegramNetworkError(method, "simulated response failure")
        if isinstance(method, SendMessage):
            message_id += 1
            return Message(
                message_id=message_id,
                date=datetime.now(UTC),
                chat=Chat(id=method.chat_id, type="private" if method.chat_id > 0 else "supergroup"),
                text=method.text,
            )
        return True

    async def download(_bot, file_id, destination):
        data = files[file_id]
        if isinstance(data, Exception):
            raise data
        destination.write(data)

    monkeypatch.setattr(Bot, "download", download)
    session = AsyncMock(side_effect=telegram)
    bot = Bot(settings.bot_token, session=session)
    dispatcher = build_dispatcher(settings, manager, db)

    async def send(
        sender_id, *, text=None, button=None, document=None, photo=False, username=None,
        chat_id=None, from_message=1, reply_to=None,
    ):
        chat_id = sender_id if chat_id is None else chat_id
        who = {"id": sender_id, "is_bot": False, "first_name": "User", "username": username}
        chat = {"id": chat_id, "type": "private" if chat_id > 0 else "supergroup"}
        original = {"message_id": from_message, "date": 100, "chat": chat}
        if button is None:
            message = {**original, "from": who, "text": text}
            if document:
                message["document"] = document
            if photo:
                message["photo"] = [
                    {"file_id": "photo", "file_unique_id": "photo", "width": 32, "height": 32},
                ]
            if reply_to is not None:
                message["reply_to_message"] = {**original, "message_id": reply_to}
            update = {"message": message}
        else:
            update = {"callback_query": {
                "id": "test", "from": who, "chat_instance": str(chat_id), "message": original, "data": button,
            }}
        session.reset_mock()
        await dispatcher.feed_raw_update(bot, {"update_id": 1, **update})
        return [call.args[1] for call in session.await_args_list]

    async def upload(sender_id, data, *, file_id="file", filename="receipt.pdf", mime="application/pdf", size=None):
        files[file_id] = data
        return await send(sender_id, document={
            "file_id": file_id, "file_unique_id": file_id, "file_name": filename, "mime_type": mime, "file_size": size,
        })

    def set_rules(**values):
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        raw["kaspi"].update(values)
        path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
        return manager.reload()

    try:
        yield SimpleNamespace(
            send=send, upload=upload, manager=manager, db=db, settings=settings,
            failures=failures, set_rules=set_rules, last_prompt=lambda: message_id,
        )
    finally:
        await db.close()


async def _choose_language(app, user_id, lang="en"):
    await app.send(user_id, text="/start")
    messages = await app.send(user_id, button=f"lang:{lang}")
    return next(method for method in messages if isinstance(method, EditMessageText))


@pytest.mark.asyncio
@pytest.mark.parametrize("lang", ["en", "ru", "kz"])
async def test_live_user_sees_one_receipt_action(app, lang):
    menu = await _choose_language(app, SENDER_ID, lang)
    content = app.set_rules(expected_amount_kzt=100)
    buttons = [button for row in menu.reply_markup.inline_keyboard for button in row]
    assert [button.callback_data for button in buttons] == ["receipt:submit", "menu:lang"]
    assert buttons[0].text == content.t(lang, "btn_submit")
    (prompt, _) = await app.send(SENDER_ID, button="receipt:submit")
    assert content.t(lang, "receipt_prompt") in prompt.text
    assert content.t(lang, "expected_amount", amount="100") in prompt.text
    (instruction,) = await app.send(SENDER_ID, text="Extra customer details")
    assert instruction.text == content.t(lang, "not_pdf")
    assert await app.db.list_pending_requests() == []


@pytest.mark.asyncio
async def test_receipt_goes_to_admin_and_only_one_approval_notifies_sender(app):
    content = app.manager.current
    await _choose_language(app, SENDER_ID)
    card, response = await app.upload(SENDER_ID, _receipt(172))
    assert isinstance(card, SendDocument) and card.chat_id == ADMIN_ID
    assert "172 ₸" in card.caption and "Expected amount" not in card.caption
    (request,) = await app.db.list_pending_requests()
    assert response.text == content.t("en", "request_submitted", request_id=request.id)
    assert request.expected_amount_kzt is None and request.status == "pending"

    (denied,) = await app.send(SENDER_ID, button=f"adm:confirm:{request.id}")
    assert isinstance(denied, AnswerCallbackQuery) and denied.show_alert
    actions, prompt = await app.send(ADMIN_ID, button=f"adm:approve:{request.id}")
    assert isinstance(actions, EditMessageReplyMarkup)
    assert "Verify the incoming transfer" in prompt.text
    notice, updated_card, _ = await app.send(ADMIN_ID, button=f"adm:confirm:{request.id}")
    assert notice.chat_id == SENDER_ID and notice.text == content.t("en", "request_approved", request_id=request.id)
    assert "approved" in updated_card.caption
    assert (await app.db.get_request(request.id)).status == "approved"
    assert await app.db.list_pending_requests() == []
    assert await app.db.is_receipt_used("TEST123456", None)
    assert all(isinstance(m, AnswerCallbackQuery) for m in await app.send(ADMIN_ID, button=f"adm:confirm:{request.id}"))


@pytest.mark.asyncio
async def test_approval_survives_failed_notification(app):
    await app.upload(SENDER_ID, _receipt())
    (request,) = await app.db.list_pending_requests()
    app.failures.add((SendMessage, SENDER_ID))
    result = await app.send(ADMIN_ID, button=f"adm:confirm:{request.id}")
    assert (await app.db.get_request(request.id)).status == "approved"
    assert isinstance(result[-1], AnswerCallbackQuery) and "could not be confirmed" in result[-1].text


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["photo", "wrong_file_type", "renamed_file", "unrelated_pdf", "too_large", "stream_too_large"])
async def test_invalid_uploads_never_create_requests(app, kind, monkeypatch):
    await _choose_language(app, SENDER_ID)
    if kind == "photo":
        messages = await app.send(SENDER_ID, photo=True)
    elif kind == "wrong_file_type":
        messages = await app.upload(SENDER_ID, b"archive", filename="data.zip", mime="application/zip")
    elif kind == "renamed_file":
        messages = await app.upload(SENDER_ID, b"not a PDF at all")
    elif kind == "unrelated_pdf":
        messages = await app.upload(SENDER_ID, _receipt(brand="Other bank"))
    else:
        monkeypatch.setattr("bot.handlers.user.MAX_RECEIPT_BYTES", 2)
        messages = await app.upload(SENDER_ID, b"123", size=3 if kind == "too_large" else None)
    assert len(messages) == 1 and messages[0].chat_id == SENDER_ID
    assert messages[0].reply_markup is None
    assert await app.db.list_pending_requests() == []


@pytest.mark.asyncio
async def test_manual_review_forwards_exact_checked_document_and_deduplicates(app):
    content = app.set_rules(expected_amount_kzt=200)
    await _choose_language(app, SENDER_ID)
    data = _receipt()
    (failure,) = await app.upload(SENDER_ID, data, file_id="first")
    assert "expected amount is 200" in failure.text
    first_button = failure.reply_markup.inline_keyboard[0][0].callback_data
    (failure,) = await app.upload(SENDER_ID, data, file_id="second")
    button = failure.reply_markup.inline_keyboard[0][0].callback_data

    (stale,) = await app.send(SENDER_ID, button=first_button)
    assert stale.text == content.t("en", "manual_review_expired")
    assert await app.db.list_pending_requests() == []

    _, card, response = await app.send(SENDER_ID, button=button)
    (request,) = await app.db.list_pending_requests()
    assert card.chat_id == ADMIN_ID and card.document == "second"
    assert "MANUAL REVIEW" in card.caption and "Review flag" in card.caption
    assert request.verification_mode == "manual_review" and request.expected_amount_kzt == 200
    assert response.text == content.t("en", "manual_request_submitted", request_id=request.id)
    (repeat,) = await app.upload(SENDER_ID, data, file_id="repeat")
    assert repeat.text == content.t("en", "err_duplicate_receipt")


@pytest.mark.asyncio
async def test_download_failure_is_retryable_and_failed_admin_send_preserves_queue(app):
    content = app.manager.current
    await _choose_language(app, SENDER_ID)
    (failed,) = await app.upload(SENDER_ID, TimeoutError())
    assert failed.text == content.t("en", "receipt_download_failed")
    app.settings.admin_ids = frozenset({ADMIN_ID, 77})
    app.failures.add((SendDocument, ADMIN_ID))
    methods = await app.upload(SENDER_ID, _receipt())
    assert any(isinstance(m, SendDocument) and m.chat_id == 77 for m in methods)
    (request,) = await app.db.list_pending_requests()
    assert request.status == "pending"
    (pending,) = await app.send(ADMIN_ID, text="/pending")
    assert "Receipt review queue" in pending.text
    assert await app.send(99, text="/pending", chat_id=-100) == []


@pytest.mark.asyncio
async def test_preview_only_checks_admin_upload_and_keeps_ledger_empty(app):
    content = app.set_rules(expected_amount_kzt=100)
    app.settings.preview_mode = True
    menu = await _choose_language(app, SENDER_ID)
    assert [button.callback_data for row in menu.reply_markup.inline_keyboard for button in row] == ["menu:lang"]
    (restricted,) = await app.upload(SENDER_ID, _receipt())
    assert restricted.text == content.t("en", "preview_restricted")
    await _choose_language(app, ADMIN_ID)
    data = _receipt()
    (passed,) = await app.upload(ADMIN_ID, data)
    assert passed.text == content.t("en", "preview_passed")
    (duplicate,) = await app.upload(ADMIN_ID, data)
    assert duplicate.text == content.t("en", "err_duplicate_receipt")
    assert await app.db.list_pending_requests() == []
    assert not await app.db.is_receipt_used("TEST123456", None)


@pytest.mark.asyncio
async def test_private_start_binds_only_the_configured_admin(app):
    app.settings.admin_username = "review_owner"
    app.settings.admin_ids = frozenset()
    app.settings.preview_mode = True
    assert await app.send(SENDER_ID, text="/start", username="review_owner", chat_id=-100) == []
    await app.send(SENDER_ID, text="/start", username="other_person")
    assert not app.settings.admin_ids
    await app.send(ADMIN_ID, text="/start", username="Review_Owner")
    assert app.settings.admin_ids == {ADMIN_ID}
    assert await app.db.resolve_admin("review_owner", sender_id=SENDER_ID) == ADMIN_ID


@pytest.mark.asyncio
async def test_group_rejection_requires_the_current_prompt_and_releases_receipt(app):
    group_id = -100
    app.settings.admin_ids = frozenset({group_id})
    await _choose_language(app, SENDER_ID)
    data = _receipt()
    await app.upload(SENDER_ID, data)
    (request,) = await app.db.list_pending_requests()
    await app.send(ADMIN_ID, button=f"adm:reject:{request.id}", chat_id=group_id)
    earlier = app.last_prompt()
    await app.send(ADMIN_ID, button=f"adm:reject:{request.id}", chat_id=group_id)
    current = app.last_prompt()

    await app.send(ADMIN_ID, button=f"adm:reject_default:{request.id}", chat_id=group_id, from_message=earlier)
    await app.send(ADMIN_ID, text="Unrelated group message", chat_id=group_id)
    assert (await app.db.get_request(request.id)).status == "pending"

    results = await app.send(ADMIN_ID, text="Amount < required", chat_id=group_id, reply_to=current)
    assert any(
        isinstance(method, SendMessage) and method.chat_id == SENDER_ID and "Amount &lt; required" in method.text
        for method in results
    )
    assert (await app.db.get_request(request.id)).status == "rejected"
    assert not await app.db.is_receipt_used(request.receipt_number, request.file_sha256)
    await app.upload(SENDER_ID, data)
    (resubmitted,) = await app.db.list_pending_requests()
    assert resubmitted.id != request.id
