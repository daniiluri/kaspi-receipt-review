from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite


class DuplicateReceiptError(Exception):
    """Raised when a receipt number or PDF SHA-256 has already been used."""


@dataclass(frozen=True)
class UserRecord:
    telegram_id: int
    username: str | None
    full_name: str
    language: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class ReviewRequest:
    id: int
    user_id: int
    username: str | None
    full_name: str
    user_language: str
    expected_amount_kzt: int | None
    verification_mode: str
    receipt_number: str | None
    file_sha256: str | None
    telegram_file_id: str
    file_type: str
    parsed_summary: str | None
    status: str
    admin_response: str | None
    handled_by: int | None
    created_at: str
    updated_at: str


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Database:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._conn: aiosqlite.Connection | None = None
        # All coroutines on this connection share SQLite's transaction.
        self._lock = asyncio.Lock()

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database connection is not initialized. Call connect() first.")
        return self._conn

    async def connect(self) -> None:
        async with self._lock:
            if self._conn is not None:
                raise RuntimeError("Database is already connected.")
            self._db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            conn = await aiosqlite.connect(self._db_path)
            try:
                await self._initialize(conn)
            except BaseException:
                await conn.close()
                raise
            self._conn = conn

    @staticmethod
    async def _initialize(conn: aiosqlite.Connection) -> None:
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL;")
        await conn.execute("PRAGMA foreign_keys=ON;")
        # Reuse the original orders table to preserve older requests and receipt locks.
        await conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                telegram_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT NOT NULL,
                language TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS admin_bindings (
                username TEXT PRIMARY KEY,
                telegram_id INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(telegram_id),
                option_key TEXT NOT NULL,
                price_kzt INTEGER NOT NULL,
                verification_mode TEXT NOT NULL,
                receipt_number TEXT,
                file_sha256 TEXT,
                telegram_file_id TEXT NOT NULL,
                file_type TEXT NOT NULL,
                parsed_summary TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                admin_response TEXT,
                handled_by INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
            CREATE INDEX IF NOT EXISTS idx_orders_user_id ON orders(user_id);

            CREATE TABLE IF NOT EXISTS used_receipts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                receipt_number TEXT UNIQUE,
                file_sha256 TEXT UNIQUE,
                order_id INTEGER NOT NULL REFERENCES orders(id),
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_used_receipts_order_id ON used_receipts(order_id);
            """
        )

    async def close(self) -> None:
        async with self._lock:
            if self._conn is not None:
                await self._conn.close()
                self._conn = None

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        async with self._lock:
            conn = self.conn
            try:
                yield conn
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise

    async def resolve_admin(self, username: str, *, sender_id: int | None = None) -> int | None:
        """Pin the first verified private sender and reuse its numeric ID after restarts."""
        async with self._transaction() as conn:
            if sender_id is not None:
                await conn.execute(
                    "INSERT INTO admin_bindings (username, telegram_id) VALUES (?, ?) "
                    "ON CONFLICT(username) DO NOTHING",
                    (username, sender_id),
                )
            async with conn.execute(
                "SELECT telegram_id FROM admin_bindings WHERE username = ?", (username,)
            ) as cur:
                row = await cur.fetchone()
                return row["telegram_id"] if row else None

    async def get_user(self, telegram_id: int) -> UserRecord | None:
        async with self._lock, self.conn.execute(
            "SELECT * FROM users WHERE telegram_id = ?",
            (telegram_id,),
        ) as cur:
            row = await cur.fetchone()
            return self._row_to_user(row) if row else None

    async def upsert_user(
        self,
        telegram_id: int,
        username: str | None,
        full_name: str,
        language: str,
    ) -> UserRecord:
        now = _utc_now_iso()
        async with self._transaction() as conn, conn.execute(
            """
            INSERT INTO users (telegram_id, username, full_name, language, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                username = excluded.username,
                full_name = excluded.full_name,
                language = excluded.language,
                updated_at = excluded.updated_at
            RETURNING *
            """,
            (telegram_id, username, full_name, language, now, now),
        ) as cur:
            row = await cur.fetchone()
            assert row is not None
            return self._row_to_user(row)

    async def touch_user_profile(
        self,
        telegram_id: int,
        username: str | None,
        full_name: str,
    ) -> None:
        now = _utc_now_iso()
        async with self._transaction() as conn:
            await conn.execute(
                "UPDATE users SET username = ?, full_name = ?, updated_at = ? WHERE telegram_id = ?",
                (username, full_name, now, telegram_id),
            )

    async def is_receipt_used(
        self,
        receipt_number: str | None,
        file_sha256: str | None,
    ) -> bool:
        if not (receipt_number or file_sha256):
            return False

        async with self._lock, self.conn.execute(
            "SELECT 1 FROM used_receipts WHERE receipt_number = ? OR file_sha256 = ? LIMIT 1",
            (receipt_number or None, file_sha256 or None),
        ) as cur:
            return (await cur.fetchone()) is not None

    async def create_request(
        self,
        *,
        user_id: int,
        expected_amount_kzt: int | None,
        verification_mode: str,
        receipt_number: str,
        file_sha256: str,
        telegram_file_id: str,
        parsed_summary: str | None = None,
    ) -> ReviewRequest:
        now = _utc_now_iso()
        async with self._transaction() as conn:
            async with conn.execute(
                """
                INSERT INTO orders (
                    user_id, option_key, price_kzt, verification_mode, receipt_number, file_sha256,
                    telegram_file_id, file_type, parsed_summary, status, created_at, updated_at
                ) VALUES (?, 'receipt_review', ?, ?, ?, ?, ?, 'document', ?, 'pending', ?, ?)
                """,
                (
                    user_id,
                    expected_amount_kzt or 0,
                    verification_mode,
                    receipt_number,
                    file_sha256,
                    telegram_file_id,
                    parsed_summary,
                    now,
                    now,
                ),
            ) as cur:
                request_id = cur.lastrowid
                assert request_id is not None

            async with conn.execute(
                """
                INSERT INTO used_receipts (receipt_number, file_sha256, order_id, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                (receipt_number, file_sha256, request_id, now),
            ) as cur:
                if cur.rowcount == 0:
                    raise DuplicateReceiptError("Receipt has already been submitted.")

            request = await self._fetch_request(conn, request_id)
            assert request is not None
            return request

    async def get_request(self, request_id: int) -> ReviewRequest | None:
        async with self._lock:
            return await self._fetch_request(self.conn, request_id)

    async def _fetch_request(self, conn: aiosqlite.Connection, request_id: int) -> ReviewRequest | None:
        async with conn.execute(
            """
            SELECT o.*, u.username, u.full_name, u.language AS user_language
            FROM orders o
            JOIN users u ON u.telegram_id = o.user_id
            WHERE o.id = ?
            """,
            (request_id,),
        ) as cur:
            row = await cur.fetchone()
            return self._row_to_request(row) if row else None

    async def list_pending_requests(self, limit: int = 25, *, after_id: int = 0) -> list[ReviewRequest]:
        async with self._lock, self.conn.execute(
            """
            SELECT o.*, u.username, u.full_name, u.language AS user_language
            FROM orders o
            JOIN users u ON u.telegram_id = o.user_id
            WHERE o.status IN ('pending', 'delivery_unknown') AND o.id > ?
            ORDER BY o.id ASC
            LIMIT ?
            """,
            (after_id, limit),
        ) as cur:
            rows = await cur.fetchall()
            return [self._row_to_request(row) for row in rows]

    async def approve_request(self, request_id: int, admin_id: int) -> bool:
        async with self._transaction() as conn, conn.execute(
            """
            UPDATE orders
            SET status = 'approved', handled_by = ?, updated_at = ?
            WHERE id = ? AND status = 'pending'
            """,
            (admin_id, _utc_now_iso(), request_id),
        ) as cur:
            return cur.rowcount == 1

    async def recover_interrupted_reviews(self) -> int:
        # Earlier versions wrote this intermediate status before notifying the user.
        async with self._transaction() as conn, conn.execute(
            "UPDATE orders SET status = 'delivery_unknown', updated_at = ? WHERE status = 'delivering'",
            (_utc_now_iso(),),
        ) as cur:
            return cur.rowcount

    async def resolve_uncertain_review(self, request_id: int, *, approved: bool, admin_id: int) -> bool:
        status = "approved" if approved else "pending"
        async with self._transaction() as conn, conn.execute(
            """
            UPDATE orders
            SET status = ?, updated_at = ?, handled_by = ?, admin_response = NULL
            WHERE id = ? AND status = 'delivery_unknown'
            """,
            (status, _utc_now_iso(), admin_id if approved else None, request_id),
        ) as cur:
            return cur.rowcount == 1

    async def reject_request(self, request_id: int, admin_id: int, reason: str) -> bool:
        async with self._transaction() as conn:
            async with conn.execute(
                """
                UPDATE orders
                SET status = 'rejected', admin_response = ?, handled_by = ?, updated_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (reason, admin_id, _utc_now_iso(), request_id),
            ) as cur:
                if cur.rowcount == 0:
                    return False

            await conn.execute("DELETE FROM used_receipts WHERE order_id = ?", (request_id,))
            return True

    @staticmethod
    def _row_to_user(row: aiosqlite.Row) -> UserRecord:
        return UserRecord(
            telegram_id=int(row["telegram_id"]),
            username=row["username"],
            full_name=str(row["full_name"]),
            language=str(row["language"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    @staticmethod
    def _row_to_request(row: aiosqlite.Row) -> ReviewRequest:
        status = "approved" if row["status"] == "completed" else str(row["status"])
        return ReviewRequest(
            id=int(row["id"]),
            user_id=int(row["user_id"]),
            username=row["username"],
            full_name=str(row["full_name"]),
            user_language=str(row["user_language"]),
            expected_amount_kzt=int(row["price_kzt"]) or None,
            verification_mode=str(row["verification_mode"]),
            receipt_number=row["receipt_number"],
            file_sha256=row["file_sha256"],
            telegram_file_id=str(row["telegram_file_id"]),
            file_type=str(row["file_type"]),
            parsed_summary=row["parsed_summary"],
            status=status,
            admin_response=row["admin_response"],
            handled_by=int(row["handled_by"]) if row["handled_by"] is not None else None,
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )
