from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from aiogram.fsm.storage.memory import SimpleEventIsolation
from fpdf import FPDF
from yaml import YAMLError

from bot.config import ContentManager, Settings
from bot.db import Database
from bot.main import build_dispatcher
from bot.services.kaspi_verifier import verify_kaspi_pdf

PROJECT_ROOT = Path(__file__).resolve().parents[1]
KZ_TZ = timezone(timedelta(hours=5))
FIXED_NOW = datetime(2026, 11, 25, 17, 0, 0, tzinfo=KZ_TZ)


def _find_unicode_ttf() -> Path:
    candidates = [
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/TTF/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
        Path("/usr/share/fonts/truetype/freefont/FreeSans.ttf"),
    ]
    if windows_directory := os.getenv("WINDIR"):
        fonts = Path(windows_directory) / "Fonts"
        candidates[:0] = [fonts / "segoeui.ttf", fonts / "arial.ttf"]
    for p in candidates:
        if p.exists():
            return p
    for p in Path("/usr/share/fonts").rglob("*.ttf"):
        return p
    raise RuntimeError("PDF tests need a Unicode TrueType font, such as DejaVu Sans or Segoe UI.")


FONT_PATH = _find_unicode_ttf()


def make_pdf_bytes(text: str) -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.add_font("UniFont", style="", fname=str(FONT_PATH))
    pdf.set_font("UniFont", size=12)
    for line in text.splitlines():
        pdf.cell(0, 8, text=line, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def test_content_yaml_loads_and_hot_reloads(tmp_path: Path) -> None:
    src_yaml = PROJECT_ROOT / "config" / "content.yaml"
    test_yaml = tmp_path / "content.yaml"
    test_yaml.write_text(src_yaml.read_text(encoding="utf-8"), encoding="utf-8")

    cm = ContentManager(test_yaml)
    original = cm.current
    assert cm.current.kaspi.expected_amount_kzt is None
    assert cm.current.kaspi.expected_recipient == ""
    for lang in ("ru", "kz", "en"):
        assert cm.current.t(lang, "welcome")

    # Broken YAML on reload must raise while preserving previous valid config
    test_yaml.write_text("kaspi: [broken", encoding="utf-8")
    with pytest.raises(YAMLError):
        cm.reload()
    assert cm.current is original


def test_kaspi_pdf_ru_valid() -> None:
    pdf_bytes = make_pdf_bytes(
        """Kaspi.kz
Перевод клиенту Kaspi
Перевод успешно совершен
5 000 ₸
Комиссия
0 ₸
№ чека 98765432101
Дата и время: 25.11.2026 16:45
Получатель: Иван П.
АО «Kaspi Bank»"""
    )
    res = verify_kaspi_pdf(
        pdf_bytes,
        expected_amount_kzt=5000,
        max_age_hours=24,
        expected_recipient="",
        now=FIXED_NOW,
    )
    assert res.ok is True
    assert res.recognized_kaspi_pdf
    assert res.amount_kzt == 5000
    assert res.receipt_number == "98765432101"


def test_kaspi_pdf_kz_valid() -> None:
    pdf_bytes = make_pdf_bytes(
        """Kaspi Gold
Kaspi клиентіне аударым
Комиссиясы 0 ₸
Сомасы
10 000 ₸
Түбіртек № KZ1122334455
25.11.2026 16:30:15
Алушы: Ержан А."""
    )
    res = verify_kaspi_pdf(
        pdf_bytes,
        expected_amount_kzt=10000,
        max_age_hours=24,
        expected_recipient="",
        now=FIXED_NOW,
    )
    assert res.ok is True
    assert res.amount_kzt == 10000
    assert res.receipt_number == "KZ1122334455"


def test_kaspi_pdf_en_valid() -> None:
    pdf_bytes = make_pdf_bytes(
        """JSC Kaspi Bank
Transfer completed
Fee: 0 KZT
Amount: 5,000.00 KZT
Receipt No: TR99887766
Date: 25.11.26 16:50"""
    )
    res = verify_kaspi_pdf(
        pdf_bytes,
        expected_amount_kzt=5000,
        max_age_hours=24,
        now=FIXED_NOW,
    )
    assert res.ok is True
    assert res.amount_kzt == 5000
    assert res.receipt_number == "TR99887766"


def test_flexible_amount_accepts_positive_tenge_and_displays_tiyn() -> None:
    pdf = make_pdf_bytes("Kaspi.kz\nAmount: 25.50 KZT\nReceipt No: TR99887766\n25.11.26 16:50")
    result = verify_kaspi_pdf(pdf, now=FIXED_NOW)
    assert result.ok
    assert result.amount_kzt == Decimal("25.50")
    assert "25.50 ₸" in result.format_summary()

    zero_amount = make_pdf_bytes("Kaspi.kz\nAmount: 0 KZT\nReceipt No: TR99887766\n25.11.26 16:50")
    assert verify_kaspi_pdf(zero_amount, now=FIXED_NOW).error_key == "err_invalid_amount"


def test_kaspi_pdf_rejects_wrong_amount_expired_and_non_kaspi() -> None:
    wrong_amt_pdf = make_pdf_bytes(
        """Kaspi.kz
Перевод клиенту Kaspi
Сумма: 4 500 ₸
№ чека 1234567890
25.11.2026 16:40"""
    )
    r_amt = verify_kaspi_pdf(wrong_amt_pdf, expected_amount_kzt=5000, now=FIXED_NOW)
    assert r_amt.ok is False
    assert r_amt.recognized_kaspi_pdf
    assert r_amt.receipt_number == "1234567890"
    assert r_amt.error_key == "err_amount_mismatch"
    assert r_amt.error_params == {"found": "4 500", "expected": "5 000"}

    expired_pdf = make_pdf_bytes(
        """Kaspi.kz
Перевод клиенту Kaspi
Сумма: 5 000 ₸
№ чека 1234567890
23.11.2026 12:00"""
    )
    r_exp = verify_kaspi_pdf(expired_pdf, expected_amount_kzt=5000, max_age_hours=24, now=FIXED_NOW)
    assert r_exp.ok is False
    assert r_exp.receipt_number == "1234567890"
    assert r_exp.error_key == "err_expired_receipt"

    non_kaspi_pdf = make_pdf_bytes("Random Bank Invoice\nTotal: 5000 USD\n25.11.2026 16:40")
    r_non = verify_kaspi_pdf(non_kaspi_pdf, expected_amount_kzt=5000, now=FIXED_NOW)
    assert r_non.ok is False
    assert not r_non.recognized_kaspi_pdf
    assert r_non.error_key == "err_not_kaspi"

    r_corrupt = verify_kaspi_pdf(b"\x89PNG\r\n\x1a\nfake image", expected_amount_kzt=5000, now=FIXED_NOW)
    assert r_corrupt.ok is False
    assert not r_corrupt.recognized_kaspi_pdf
    assert r_corrupt.error_key == "err_unreadable_pdf"


@pytest.mark.parametrize(
    ("text", "error_key"),
    [
        ("OtherKaspi Gold\nAmount: 5000 KZT\nReceipt No: TR123456\n25.11.26 16:50", "err_not_kaspi"),
        ("kaspi.kz.example.org\nAmount: 5000 KZT\nReceipt No: TR123456\n25.11.26 16:50", "err_not_kaspi"),
        ("We accept Kaspi Gold\nAmount: 5000 KZT\nReceipt No: TR123456\n25.11.26 16:50", "err_not_kaspi"),
        ("Kaspi.kz\nAmount: 5000 KZT\nDate: 25.11.26 16:50", "err_missing_receipt_no"),
        ("Kaspi.kz\nAmount: 4500 KZT\nReceipt No: TR123456", "err_amount_mismatch"),
    ],
)
def test_incomplete_or_unbranded_pdf_is_not_recognized_as_a_kaspi_receipt(text, error_key):
    result = verify_kaspi_pdf(make_pdf_bytes(text), expected_amount_kzt=5000, now=FIXED_NOW)
    assert not result.ok
    assert not result.recognized_kaspi_pdf
    assert result.error_key == error_key


def test_kaspi_optional_recipient_toggle() -> None:
    pdf_bytes = make_pdf_bytes(
        """Kaspi.kz
Перевод клиенту Kaspi
5 000 ₸
№ чека 5556667778
25.11.2026 16:45
Получатель: Алексей С."""
    )
    # Disabled (empty) -> passes regardless of recipient
    assert verify_kaspi_pdf(pdf_bytes, expected_amount_kzt=5000, expected_recipient="", now=FIXED_NOW).ok is True

    # Enabled with different name -> fails
    mismatch = verify_kaspi_pdf(
        pdf_bytes,
        expected_amount_kzt=5000,
        expected_recipient="Иван П.",
        now=FIXED_NOW,
    )
    assert mismatch.ok is False
    assert mismatch.error_key == "err_recipient_mismatch"

    # Enabled with matching name -> passes
    matched = verify_kaspi_pdf(
        pdf_bytes,
        expected_amount_kzt=5000,
        expected_recipient="Алексей С.",
        now=FIXED_NOW,
    )
    assert matched.ok is True


def test_dispatcher_wiring(tmp_path: Path) -> None:
    settings = Settings(
        bot_token="123456:TEST_TOKEN",
        admin_ids=frozenset({999}),
        config_path=PROJECT_ROOT / "config" / "content.yaml",
        db_path=tmp_path / "dp.db",
        tz_offset_hours=5,
    )
    cm = ContentManager(settings.config_path)
    db = Database(settings.db_path)
    first = build_dispatcher(settings, cm, db)
    second = build_dispatcher(settings, cm, db)
    for dispatcher in (first, second):
        assert [router.name for router in dispatcher.sub_routers] == ["admin", "user"]
        assert dispatcher.resolve_used_update_types() == ["callback_query", "message"]
        assert isinstance(dispatcher.fsm.events_isolation, SimpleEventIsolation)
    assert first.fsm.storage is not second.fsm.storage


@pytest.mark.parametrize(
    ("amount_fields", "error_key", "found"),
    [
        ("Fee amount: 5000 KZT\n4000 KZT", "err_amount_mismatch", "4 000"),
        ("Amount: 500.0 KZT", "err_amount_mismatch", "500.0"),
        ("Amount: 0 KZT\n5000 KZT", "err_amount_mismatch", "0"),
        ("Amount: 5 00 0 KZT", "err_missing_amount", None),
        ("Amount: 5 000\nUSD", "err_missing_amount", None),
        ("5000 KZT\n4000 KZT", "err_missing_amount", None),
        ("Total: 5.000,00\nKZT", None, None),
        ("Amount: 5000 KZT\nStatus: Declined", "err_unsettled_payment", None),
        ("Сумма: 5000 ₸\nПеревод отменён", "err_unsettled_payment", None),
        ("Сомасы: 5000 ₸\nТөлем орындалмады", "err_unsettled_payment", None),
    ],
)
def test_kaspi_payment_amount_fields(amount_fields: str, error_key: str | None, found: str | None) -> None:
    pdf_bytes = make_pdf_bytes(f"Kaspi.kz\n{amount_fields}\nReceipt No: TR123456\n25.11.26 16:50")
    result = verify_kaspi_pdf(pdf_bytes, expected_amount_kzt=5000, now=FIXED_NOW)
    assert result.receipt_number == "TR123456"
    assert result.ok == (error_key is None)
    assert result.error_key == error_key
    if found is not None:
        assert result.error_params["found"] == found


@pytest.mark.parametrize(
    ("party_fields", "ok"),
    [
        ("Sender: Alex K.\nRecipient: Sam N.", False),
        ("Recipient: Mr. Alex K.", False),
        ("Recipient: Alex K.\nRecipient: Sam N.", False),
        ("Recipient: Alex K.", True),
        ("Получатель:\nAlex K.", True),
        ("Алушы: ALEX K.", True),
    ],
)
def test_kaspi_recipient_field(party_fields: str, ok: bool) -> None:
    pdf_bytes = make_pdf_bytes(
        f"Kaspi.kz\nAmount: 5000 KZT\n{party_fields}\nReceipt No: TR123456\n25.11.26 16:50"
    )
    result = verify_kaspi_pdf(pdf_bytes, expected_amount_kzt=5000, expected_recipient="Alex K.", now=FIXED_NOW)
    assert result.ok is ok
    assert result.error_key == (None if ok else "err_recipient_mismatch")
