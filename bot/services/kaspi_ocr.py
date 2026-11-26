from __future__ import annotations

import logging
import os
import subprocess
from shutil import which
from threading import BoundedSemaphore

from bot.services.kaspi_ocr_layout import extract_kaspi_receipt_text

logger = logging.getLogger(__name__)
_OCR_WORKERS = BoundedSemaphore(2)
_OCR_LANGUAGES = ("rus", "eng")


def _ocr_environment() -> dict[str, str]:
    environment = {
        "PATH": os.getenv("PATH", os.defpath),
        "LANG": "C.UTF-8",
        "OMP_THREAD_LIMIT": "1",
    }
    for name in ("SystemRoot", "TESSDATA_PREFIX"):
        if value := os.getenv(name):
            environment[name] = value
    return environment


def _find_ocr_command(command: str, path: str) -> str | None:
    executable = which(command, path=path)
    # Windows CreateProcess does not use the child environment's PATH to find executables.
    return os.path.abspath(executable) if executable else None


def check_ocr_dependencies() -> None:
    """Log installation problems once during startup."""
    environment = _ocr_environment()
    pdftoppm = _find_ocr_command("pdftoppm", environment["PATH"])
    tesseract = _find_ocr_command("tesseract", environment["PATH"])
    if pdftoppm is None or tesseract is None:
        missing_commands = [name for name, path in (("pdftoppm", pdftoppm), ("tesseract", tesseract)) if not path]
        logger.warning("Image-only receipt OCR needs these commands on PATH: %s", ", ".join(missing_commands))
        return

    try:
        result = subprocess.run(
            [tesseract, "--list-langs"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=3,
            env=environment,
        )
    except (OSError, subprocess.SubprocessError):
        logger.warning("Could not check which Tesseract languages are installed for image-only receipt OCR.")
        return
    installed = {line.strip() for line in result.stdout.splitlines()}
    missing_languages = [lang for lang in _OCR_LANGUAGES if lang.encode("ascii") not in installed]
    if missing_languages:
        logger.warning("Image-only receipt OCR needs these Tesseract language packs: %s", ", ".join(missing_languages))


def read_kaspi_image_receipt(pdf_bytes: bytes) -> str | None:
    """Read a single-page Kaspi image PDF without writing the receipt to disk."""
    if not _OCR_WORKERS.acquire(timeout=2):
        return None
    try:
        # Keep render size and runtime bounded for user-supplied PDFs.
        environment = _ocr_environment()
        pdftoppm = _find_ocr_command("pdftoppm", environment["PATH"])
        tesseract = _find_ocr_command("tesseract", environment["PATH"])
        if pdftoppm is None or tesseract is None:
            return None
        rendered = subprocess.run(
            [pdftoppm, "-f", "1", "-l", "1", "-scale-to", "2000", "-gray", "-png", "-singlefile", "-"],
            input=pdf_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=5,
            env=environment,
        )
        recognized = subprocess.run(
            [tesseract, "stdin", "stdout", "-l", "+".join(_OCR_LANGUAGES), "--psm", "11", "tsv"],
            input=rendered.stdout,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=8,
            env=environment,
        )
        return extract_kaspi_receipt_text(recognized.stdout.decode("utf-8"))
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    finally:
        _OCR_WORKERS.release()
