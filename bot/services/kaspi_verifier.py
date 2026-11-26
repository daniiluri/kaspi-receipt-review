from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from pypdf import PdfReader

from bot.config import format_kzt
from bot.services.kaspi_ocr import read_kaspi_image_receipt

KASPI_BRAND_RE = re.compile(
    r'^(?:(?:откуда|қайдан|from|source) *:? *|(?:ао|jsc) )?'
    r'[«"]?kaspi(?:\.kz| (?:gold|bank|pay))[»"]?$',
    re.IGNORECASE | re.MULTILINE,
)
KASPI_RECEIPT_MARKERS = (
    "чек",
    "квитанц",
    "перевод",
    "покупк",
    "оплат",
    "сумма",
    "түбіртек",
    "аударым",
    "төлем",
    "сома",
    "receipt",
    "transfer",
    "payment",
    "amount",
    "₸",
    "тенге",
    "теңге",
    "kzt",
)

COMMISSION_WORDS = ("комисс", "fee", "commission", "бонус", "кэшбэк", "bonus", "cashback")

UNSETTLED_STATUS_RE = re.compile(
    r"^(?:(?:status|статус|мәртебесі) *: *\n?)?"
    r"(?:(?:payment|transfer|transaction|плат[её]ж|перевод|операция|төлем|аударым) +)?"
    r"(?:failed|declined|cancelled|canceled|pending|не выполнен[а]?|отклон[её]н[а]?|отмен[её]н[а]?"
    r"|в обработке|орындалмады|қабылданбады|күші жойылды|өңделуде)[.!]?$",
    re.IGNORECASE | re.MULTILINE,
)

CURRENCY_UNIT_PATTERN = r"(?:₸|(?:тг\.?|тенге|теңге|kzt)(?!\w))"

AMOUNT_LABEL_RE = re.compile(
    r"^(?:сумма(?: перевода| платежа| покупки)?|итого|(?:аударым |төлем )?сомасы|сома"
    r"|(?:transfer |payment |purchase |total )?amount|total)\b *:? *",
    re.IGNORECASE,
)

KZT_AMOUNT_RE = re.compile(
    r"(?P<whole>[0-9]+|[0-9]{1,3}(?P<group>[ .,])[0-9]{3}(?:(?P=group)[0-9]{3})*)"
    r"(?:(?P<decimal>[.,])(?P<tiyn>[0-9]{1,2}))? *" + CURRENCY_UNIT_PATTERN,
    re.IGNORECASE,
)

RECIPIENT_RE = re.compile(
    r"^(?:получатель(?: перевода| платежа)?|имя получателя|(?:төлем |аударым )?алушы(?:сы)?"
    r"|recipient(?:'s name| name)?|payee|beneficiary)\b *:? *\n?([^\n]+)$",
    re.IGNORECASE | re.MULTILINE,
)

STANDALONE_CURRENCY_RE = re.compile(
    r"(?<=[0-9])\n(?=" + CURRENCY_UNIT_PATTERN + r"$)",
    re.IGNORECASE | re.MULTILINE,
)

RECEIPT_NO_RE = re.compile(
    r"(?:"
    r"№\s*(?:чека?|квитанци[яи]|операции|транзакции)"
    r"|(?:номер\s+)?(?:чека?|квитанци[яи])\s*№?"
    r"|түбіртек\s*(?:№|нөмірі)"
    r"|receipt\s*(?:№|no\.?|number|#)"
    r"|transaction\s*(?:id|no\.?|#)"
    r")\s*:?\s*\n?\s*([0-9A-Za-zА-Яа-яЁёӘәІіҢңҒғҮүҰұҚқӨөҺһ_-]{5,36})",
    re.IGNORECASE,
)

DATETIME_RE = re.compile(
    r"\b(\d{2})[./](\d{2})[./](\d{2,4})(?:[,\s]+|\s+в\s+|\s+at\s+|\s*\n\s*)(\d{1,2}):(\d{2})(?::(\d{2}))?\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ReceiptVerificationResult:
    ok: bool
    file_sha256: str
    error_key: str | None = None
    error_params: dict[str, Any] = field(default_factory=dict)
    receipt_number: str | None = None
    amount_kzt: Decimal | None = None
    receipt_dt: datetime | None = None
    recognized_kaspi_pdf: bool = False

    def format_summary(self) -> str:
        dt_str = self.receipt_dt.strftime("%d.%m.%Y %H:%M") if self.receipt_dt else "—"
        amt_str = f"{format_kzt(self.amount_kzt)} ₸" if self.amount_kzt is not None else "—"
        rec_no = self.receipt_number or "—"
        return f"Receipt № {rec_no} | {amt_str} | {dt_str}"


def verify_kaspi_pdf(
    pdf_bytes: bytes,
    *,
    expected_amount_kzt: int | None = None,
    max_age_hours: int = 24,
    expected_recipient: str = "",
    tz_offset_hours: int = 5,
    now: datetime | None = None,
) -> ReceiptVerificationResult:
    """Check PDF receipt fields without asserting bank provenance."""
    file_sha256 = hashlib.sha256(pdf_bytes).hexdigest()
    unreadable = ReceiptVerificationResult(False, file_sha256, error_key="err_unreadable_pdf")
    if not pdf_bytes.startswith(b"%PDF-"):
        return unreadable

    try:
        with io.BytesIO(pdf_bytes) as stream, PdfReader(stream) as reader:
            if reader.is_encrypted:
                return unreadable
            raw_text = "\n".join(page.extract_text() or "" for page in reader.pages)
            can_read_image = len(reader.pages) == 1
    except Exception:  # noqa: BLE001 -- PDF content can trigger both pypdf and built-in decoder errors.
        return unreadable

    normalized = _normalize_spaces(raw_text)
    if not normalized and can_read_image:
        normalized = read_kaspi_image_receipt(pdf_bytes) or ""
    if len(normalized) < 15:
        return unreadable

    lowered = normalized.casefold()
    if not KASPI_BRAND_RE.search(normalized) or not any(marker in lowered for marker in KASPI_RECEIPT_MARKERS):
        return replace(unreadable, error_key="err_not_kaspi")

    receipt_number = _extract_receipt_number(normalized)
    amount = _extract_amount_kzt(normalized)
    tz = timezone(timedelta(hours=tz_offset_hours))
    receipt_dt = _extract_datetime(normalized, tz)
    receipt = ReceiptVerificationResult(
        ok=False,
        file_sha256=file_sha256,
        receipt_number=receipt_number,
        amount_kzt=amount,
        receipt_dt=receipt_dt,
        recognized_kaspi_pdf=bool(receipt_number and amount is not None and receipt_dt is not None),
    )
    if UNSETTLED_STATUS_RE.search(normalized):
        return replace(receipt, error_key="err_unsettled_payment")

    if amount is None:
        return replace(receipt, error_key="err_missing_amount")

    if expected_amount_kzt is not None and amount != expected_amount_kzt:
        return replace(
            receipt,
            error_key="err_amount_mismatch",
            error_params={
                "found": format_kzt(amount),
                "expected": format_kzt(expected_amount_kzt),
            },
        )

    if amount <= 0:
        return replace(receipt, error_key="err_invalid_amount")

    if receipt_dt is None:
        return replace(receipt, error_key="err_missing_date")

    current_time = now.astimezone(tz) if now is not None else datetime.now(tz)
    if receipt_dt > current_time + timedelta(minutes=15):
        return replace(
            receipt,
            error_key="err_future_receipt",
            error_params={"receipt_date": receipt_dt.strftime("%d.%m.%Y %H:%M")},
        )

    if current_time - receipt_dt > timedelta(hours=max_age_hours):
        return replace(
            receipt,
            error_key="err_expired_receipt",
            error_params={
                "receipt_date": receipt_dt.strftime("%d.%m.%Y %H:%M"),
                "max_hours": max_age_hours,
            },
        )

    if not receipt_number:
        return replace(receipt, error_key="err_missing_receipt_no")

    if expected_recipient.strip():
        recipients = {_fold_text(value) for value in RECIPIENT_RE.findall(normalized)}
        if recipients != {_fold_text(expected_recipient)}:
            return replace(receipt, error_key="err_recipient_mismatch")

    return replace(receipt, ok=True)


def _normalize_spaces(text: str) -> str:
    cleaned = text.replace("\u00a0", " ").replace("\u202f", " ").replace("\u2009", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in cleaned.splitlines()]
    return "\n".join(line for line in lines if line)


def _fold_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold().replace("ё", "е")


def _parse_kzt_amount(value: str) -> Decimal | None:
    if len(value) > 64:
        return None
    match = KZT_AMOUNT_RE.fullmatch(value)
    if not match:
        return None
    whole = match["whole"]
    if separator := match["group"]:
        if separator == match["decimal"]:
            return None
        whole = whole.replace(separator, "")
    return Decimal(f"{whole}.{match['tiyn']}") if match["tiyn"] else Decimal(whole)


def _extract_amount_kzt(text: str) -> Decimal | None:
    lines = STANDALONE_CURRENCY_RE.sub(" ", text).splitlines()
    labeled: set[Decimal | None] = set()
    standalone: set[Decimal] = set()
    for idx, line in enumerate(lines):
        lowered = line.casefold()
        if any(word in lowered for word in COMMISSION_WORDS):
            continue
        if label := AMOUNT_LABEL_RE.match(line):
            value = line[label.end():]
            if not value and idx + 1 < len(lines):
                value = lines[idx + 1]
            labeled.add(_parse_kzt_amount(value))
        elif (amount := _parse_kzt_amount(line)) is not None:
            previous = lines[idx - 1].casefold() if idx else ""
            if any(word in previous for word in COMMISSION_WORDS) and not re.search(r"\d", previous):
                continue
            standalone.add(amount)

    candidates = labeled or standalone
    return next(iter(candidates)) if len(candidates) == 1 else None


def _extract_datetime(text: str, tz: timezone) -> datetime | None:
    for match in DATETIME_RE.finditer(text):
        day = int(match.group(1))
        month = int(match.group(2))
        year = int(match.group(3))
        if year < 100:
            year += 2000
        hour = int(match.group(4))
        minute = int(match.group(5))
        second = int(match.group(6) or 0)
        try:
            return datetime(year, month, day, hour, minute, second, tzinfo=tz)
        except ValueError:
            continue
    return None


def _extract_receipt_number(text: str) -> str | None:
    for match in RECEIPT_NO_RE.finditer(text):
        candidate = match.group(1).strip(" .,:;")
        if sum(ch.isdigit() for ch in candidate) >= 4:
            return candidate
    return None
