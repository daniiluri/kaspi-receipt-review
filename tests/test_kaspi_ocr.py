from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
from unittest.mock import Mock

import pytest
from fpdf import FPDF
from PIL import Image

from bot.services import kaspi_ocr, kaspi_verifier

NOW = datetime(2026, 11, 26, 12, 0, tzinfo=timezone(timedelta(hours=5)))


def _image_pdf(*, pages=1):
    image = BytesIO()
    Image.new("L", (100, 150), 255).save(image, format="PNG")
    pdf = FPDF()
    for _ in range(pages):
        pdf.add_page()
        pdf.image(image, x=10, y=10, w=40)
    return bytes(pdf.output())


@pytest.mark.parametrize(("amount", "recipient", "error"), [
    (100, "Тест А.", None),
    (101, "Тест А.", "err_amount_mismatch"),
    (100, "Тест Б.", "err_recipient_mismatch"),
])
def test_image_pdf_uses_ocr_and_existing_receipt_checks(monkeypatch, amount, recipient, error):
    data = _image_pdf()
    read_image = Mock(return_value=(
        f"Kaspi Gold\nПеревод успешно совершен\nСумма: {amount} ₸\nПолучатель: {recipient}\n"
        "№ квитанции 900000000000000001\n26.11.2026 11:59"
    ))
    monkeypatch.setattr(kaspi_verifier, "read_kaspi_image_receipt", read_image, raising=False)

    result = kaspi_verifier.verify_kaspi_pdf(data, expected_amount_kzt=100, expected_recipient="Тест А.", now=NOW)

    assert result.error_key == error
    assert result.ok == (error is None)
    assert result.receipt_number == "900000000000000001"
    assert result.file_sha256 == sha256(data).hexdigest()
    read_image.assert_called_once_with(data)


def test_ocr_does_not_run_on_multi_page_pdfs(monkeypatch):
    read_image = Mock()
    monkeypatch.setattr(kaspi_verifier, "read_kaspi_image_receipt", read_image, raising=False)

    result = kaspi_verifier.verify_kaspi_pdf(_image_pdf(pages=2), expected_amount_kzt=100, now=NOW)

    assert result.error_key == "err_unreadable_pdf"
    read_image.assert_not_called()


def test_ocr_startup_identifies_missing_commands_without_running_tesseract(monkeypatch, caplog):
    monkeypatch.setattr(kaspi_ocr, "which", lambda tool, *, path: "/usr/bin/tesseract" if tool == "tesseract" else None)
    run = Mock()
    monkeypatch.setattr(kaspi_ocr.subprocess, "run", run)

    kaspi_ocr.check_ocr_dependencies()

    assert "commands on PATH: pdftoppm" in caplog.text
    run.assert_not_called()


@pytest.mark.parametrize(("languages", "warning"), [
    (b"eng\n", "language packs: rus"),
    (b"eng\nrus\n", None),
])
def test_ocr_startup_checks_required_languages_without_logging_paths(monkeypatch, caplog, tmp_path, languages, warning):
    monkeypatch.setenv("BOT_TOKEN", "fake-ocr-test-token")
    monkeypatch.setattr(kaspi_ocr, "which", lambda tool, *, path: str(tmp_path / f"{tool}.exe"))
    stdout = b'List of available languages in "/private/test/tessdata":\n' + languages
    run = Mock(return_value=kaspi_ocr.subprocess.CompletedProcess([], 0, stdout=stdout))
    monkeypatch.setattr(kaspi_ocr.subprocess, "run", run)

    kaspi_ocr.check_ocr_dependencies()

    run.assert_called_once()
    assert run.call_args.args[0] == [str(tmp_path / "tesseract.exe"), "--list-langs"]
    assert "BOT_TOKEN" not in run.call_args.kwargs["env"]
    assert "/private/test/tessdata" not in caplog.text
    if warning is None:
        assert not caplog.records
    else:
        assert warning in caplog.text


def test_ocr_runs_resolved_executables_with_required_windows_environment(monkeypatch, tmp_path):
    tools = tmp_path / "OCR tools"
    monkeypatch.setattr(kaspi_ocr, "which", lambda tool, *, path: str(tools / f"{tool}.exe"))
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setenv("TESSDATA_PREFIX", str(tools / "tessdata"))
    monkeypatch.setenv("BOT_TOKEN", "fake-ocr-test-token")
    run = Mock(side_effect=[
        kaspi_ocr.subprocess.CompletedProcess([], 0, stdout=b"render"),
        kaspi_ocr.subprocess.CompletedProcess([], 0, stdout=b"text"),
    ])
    parse = Mock(return_value="recognized receipt")
    monkeypatch.setattr(kaspi_ocr.subprocess, "run", run)
    monkeypatch.setattr(kaspi_ocr, "extract_kaspi_receipt_text", parse)

    assert kaspi_ocr.read_kaspi_image_receipt(b"receipt PDF") == "recognized receipt"

    poppler, tesseract = run.call_args_list
    assert poppler.args[0][0] == str(tools / "pdftoppm.exe")
    assert tesseract.args[0][0] == str(tools / "tesseract.exe")
    assert tesseract.kwargs["input"] == b"render"
    for call in (poppler, tesseract):
        environment = call.kwargs["env"]
        assert environment["SystemRoot"] == r"C:\Windows"
        assert environment["TESSDATA_PREFIX"] == str(tools / "tessdata")
        assert "BOT_TOKEN" not in environment
    parse.assert_called_once_with("text")
