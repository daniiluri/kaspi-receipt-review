import asyncio
import os
import sqlite3
import stat
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio

from bot.db import Database, DuplicateReceiptError, ReviewRequest


@pytest_asyncio.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = Database(tmp_path / "bot.db")
    await database.connect()
    try:
        await database.upsert_user(101, None, "Customer", "en")
        yield database
    finally:
        await database.close()


async def submit(db: Database, receipt: str, *, user_id: int = 101) -> ReviewRequest:
    return await db.create_request(
        user_id=user_id,
        expected_amount_kzt=None,
        verification_mode="auto_verified",
        receipt_number=receipt,
        file_sha256=f"hash-{receipt}",
        telegram_file_id="file",
    )


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="Checks POSIX directory permissions")
async def test_new_data_directory_is_private_and_existing_permissions_are_preserved(tmp_path: Path) -> None:
    data = tmp_path / "data"
    database = Database(data / "bot.db")
    await database.connect()
    await database.close()
    assert stat.S_IMODE(data.stat().st_mode) & 0o077 == 0

    data.chmod(0o750)
    await database.connect()
    await database.close()
    assert stat.S_IMODE(data.stat().st_mode) == 0o750


@pytest.mark.asyncio
async def test_concurrent_duplicate_submissions_leave_only_valid_requests(db: Database) -> None:
    submissions = ["shared"] * 5 + ["first", "second"]
    results = await asyncio.gather(
        *(submit(db, receipt) for receipt in submissions), return_exceptions=True
    )
    assert sum(isinstance(result, DuplicateReceiptError) for result in results) == 4
    assert sum(isinstance(result, ReviewRequest) for result in results) == 3
    orders = await db.list_pending_requests()
    assert sorted(order.receipt_number for order in orders) == ["first", "second", "shared"]
    for receipt in set(submissions):
        assert await db.is_receipt_used(receipt, None)


@pytest.mark.asyncio
async def test_missing_customer_is_a_foreign_key_error(db: Database) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        await submit(db, "unused", user_id=999)
    assert not await db.is_receipt_used("unused", None)


@pytest.mark.asyncio
async def test_cancelled_request_rolls_back_its_receipt(db: Database, monkeypatch) -> None:
    waiting_to_return_order = asyncio.Event()

    async def pause_before_commit(conn, order_id):
        waiting_to_return_order.set()
        await asyncio.Future()

    with monkeypatch.context() as patch:
        patch.setattr(db, "_fetch_request", pause_before_commit)
        submission = asyncio.create_task(submit(db, "interrupted"))
        await waiting_to_return_order.wait()
        lookup = asyncio.create_task(db.is_receipt_used("interrupted", None))
        submission.cancel()
        with pytest.raises(asyncio.CancelledError):
            await submission
        assert not await lookup

    assert await db.list_pending_requests() == []
    assert (await submit(db, "interrupted")).status == "pending"


@pytest.mark.asyncio
async def test_concurrent_approvals_record_one_admin_and_keep_the_receipt(db: Database) -> None:
    request = await submit(db, "receipt")
    approvals = await asyncio.gather(db.approve_request(request.id, 1), db.approve_request(request.id, 2))
    assert sorted(approvals) == [False, True]
    assert not await db.reject_request(request.id, 3, "too late")
    saved = await db.get_request(request.id)
    assert saved is not None and saved.status == "approved"
    assert saved.handled_by == (1 if approvals[0] else 2)
    assert await db.is_receipt_used("receipt", None)


@pytest.mark.asyncio
async def test_legacy_reviews_keep_status_history_and_receipt_locks(db: Database) -> None:
    first = await submit(db, "first")
    second = await submit(db, "second")
    third = await submit(db, "third")
    await db.conn.executemany(
        "UPDATE orders SET status = ?, price_kzt = ? WHERE id = ?",
        [("completed", 5000, first.id), ("delivering", 1000, second.id), ("delivery_unknown", 2000, third.id)],
    )
    await db.conn.commit()
    await db.close()
    await db.connect()

    assert await db.recover_interrupted_reviews() == 1
    assert await db.recover_interrupted_reviews() == 0
    approved = await db.get_request(first.id)
    assert approved is not None and (approved.status, approved.expected_amount_kzt) == ("approved", 5000)
    assert [row.id for row in await db.list_pending_requests(limit=2)] == [second.id, third.id]
    assert [row.id for row in await db.list_pending_requests(after_id=second.id)] == [third.id]
    assert not await db.approve_request(second.id, 77)
    assert await db.resolve_uncertain_review(second.id, approved=True, admin_id=77)
    assert await db.resolve_uncertain_review(third.id, approved=False, admin_id=77)
    assert [row.id for row in await db.list_pending_requests()] == [third.id]
    for receipt in ("first", "second", "third"):
        assert await db.is_receipt_used(receipt, None)


@pytest.mark.asyncio
async def test_rejection_releases_both_receipt_identifiers(db: Database) -> None:
    request = await submit(db, "receipt")
    assert await db.reject_request(request.id, 1, "Unable to verify")
    assert not await db.is_receipt_used(None, request.file_sha256)
    assert not await db.is_receipt_used(request.receipt_number, None)
    retry = await submit(db, "receipt")
    assert retry.id != request.id
