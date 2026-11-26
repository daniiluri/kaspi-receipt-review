from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from string import Formatter

import yaml
from dotenv import load_dotenv

SUPPORTED_LANGS = ("ru", "kz", "en")
DEFAULT_CONFIG_PATH = Path("config/content.yaml")


def format_kzt(amount: int | Decimal) -> str:
    return f"{amount:,}".replace(",", " ")


@dataclass
class Settings:
    bot_token: str = field(repr=False)
    admin_ids: frozenset[int]
    config_path: Path
    db_path: Path
    tz_offset_hours: int
    preview_mode: bool = True
    admin_username: str = ""

    @classmethod
    def from_env(cls, env_file: str | Path | None = None) -> Settings:
        load_dotenv(dotenv_path=env_file or ".env")
        bot_token = os.getenv("BOT_TOKEN", "").strip()
        if not bot_token:
            raise ValueError("BOT_TOKEN environment variable is required.")

        mode = os.getenv("PREVIEW_MODE", "true").strip().lower()
        if mode not in {"true", "false"}:
            raise ValueError("PREVIEW_MODE must be true or false.")
        preview_mode = mode == "true"
        admin_username = os.getenv("ADMIN_USERNAME", "").strip().removeprefix("@").lower()
        if admin_username and not re.fullmatch(r"[a-z][a-z0-9_]{3,30}[a-z0-9]", admin_username):
            raise ValueError("ADMIN_USERNAME must be a valid Telegram username.")

        admin_ids = frozenset(int(chat_id) for chat_id in os.getenv("ADMIN_IDS", "").split(",") if chat_id.strip())
        if not admin_ids and not (preview_mode or admin_username):
            raise ValueError("Set ADMIN_IDS or ADMIN_USERNAME before accepting review requests.")

        tz_offset_hours = int(os.getenv("TZ_OFFSET_HOURS", "5"))
        if not -24 < tz_offset_hours < 24:
            raise ValueError("TZ_OFFSET_HOURS must be between -23 and 23.")

        return cls(
            bot_token=bot_token,
            admin_ids=admin_ids,
            config_path=Path(os.getenv("CONFIG_PATH", str(DEFAULT_CONFIG_PATH))),
            db_path=Path(os.getenv("DB_PATH", "data/bot.db")),
            tz_offset_hours=tz_offset_hours,
            preview_mode=preview_mode,
            admin_username=admin_username,
        )


@dataclass(frozen=True)
class KaspiConfig:
    expected_amount_kzt: int | None
    max_receipt_age_hours: int
    expected_recipient: str


@dataclass(frozen=True)
class AppContent:
    language_prompt: str
    kaspi: KaspiConfig
    locales: dict[str, dict[str, str]]

    def t(self, lang: str, key: str, **kwargs: str | int) -> str:
        translations = self.locales.get(lang, self.locales["ru"])
        template = translations[key]
        return template.format(**kwargs)


class ConfigError(ValueError):
    """The receipt settings or a localized message is invalid."""


class ContentManager:
    """Validate configuration before swapping it into use."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._content = self._load()

    @property
    def current(self) -> AppContent:
        return self._content

    def reload(self) -> AppContent:
        self._content = self._load()
        return self._content

    def _load(self) -> AppContent:
        raw = yaml.safe_load(self._path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ConfigError("The configuration must be a YAML mapping.")
        if "options" in raw:
            raise ConfigError(
                "Copy the current config/content.yaml to migrate from the catalog format. "
                "Set kaspi.expected_amount_kzt if you need a fixed amount."
            )
        return AppContent(
            language_prompt=_require_text(raw.get("language_prompt"), "language_prompt").strip(),
            kaspi=_parse_kaspi(raw.get("kaspi")),
            locales=_parse_locales(raw.get("locales")),
        )


def _parse_kaspi(raw: object) -> KaspiConfig:
    if not isinstance(raw, dict):
        raise ConfigError("The 'kaspi' section must be a mapping.")
    max_age = _positive_integer(raw.get("max_receipt_age_hours", 24), "kaspi.max_receipt_age_hours")
    if max_age > timedelta.max.days * 24:
        raise ConfigError("kaspi.max_receipt_age_hours exceeds the supported date range.")

    raw_amount = raw.get("expected_amount_kzt")
    amount = None if raw_amount is None else _positive_integer(raw_amount, "kaspi.expected_amount_kzt")
    if amount is not None and amount > 2**63 - 1:
        raise ConfigError("kaspi.expected_amount_kzt exceeds the SQLite integer range.")

    recipient = raw.get("expected_recipient")
    if recipient is None:
        recipient = ""
    if not isinstance(recipient, str):
        raise ConfigError("kaspi.expected_recipient must be text.")
    return KaspiConfig(amount, max_age, recipient.strip())


def _parse_locales(raw: object) -> dict[str, dict[str, str]]:
    if not isinstance(raw, dict):
        raise ConfigError("The 'locales' section must be a mapping.")

    locales: dict[str, dict[str, str]] = {}
    for lang in SUPPORTED_LANGS:
        messages = raw.get(lang)
        if not isinstance(messages, dict):
            raise ConfigError(f"locales.{lang} must be a mapping.")
        missing = _MESSAGE_FIELDS.keys() - messages.keys()
        if missing:
            raise ConfigError(f"locales.{lang} is missing messages: {sorted(missing)}")

        validated = {}
        for key, fields in _MESSAGE_FIELDS.items():
            name = f"locales.{lang}.{key}"
            template = _require_text(messages[key], name)
            _check_template(template, name, fields)
            validated[key] = template
        locales[lang] = validated
    return locales


def _require_text(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{field_name} must contain non-empty text.")
    return value


def _positive_integer(value: object, field_name: str) -> int:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or value <= 0:
        raise ConfigError(f"{field_name} must be a positive integer.")
    return value


def _check_template(template: str, name: str, fields: dict[str, str | int]) -> None:
    try:
        used = {key for _, key, _spec, _conversion in Formatter().parse(template) if key is not None}
        if used != fields.keys():
            raise ValueError(f"expected placeholders: {', '.join(fields) or '(none)'}")
        template.format(**fields)
    except (ValueError, KeyError, IndexError, AttributeError, TypeError) as exc:
        raise ConfigError(f"Invalid template in {name}: {exc}") from exc


_MESSAGE_FIELDS: dict[str, dict[str, str | int]] = {
    "language_saved": {},
    "welcome": {},
    "preview_available": {},
    "preview_restricted": {},
    "btn_change_lang": {},
    "btn_submit": {},
    "btn_check_pdf": {},
    "btn_manual_review": {},
    "receipt_prompt": {},
    "expected_amount": {"amount": "5 000"},
    "not_pdf": {},
    "receipt_too_large": {},
    "receipt_download_failed": {},
    "pdf_check_failed": {"reason": "example"},
    "preview_passed": {},
    "err_unreadable_pdf": {},
    "err_unsettled_payment": {},
    "err_not_kaspi": {},
    "err_amount_mismatch": {"found": "4 000", "expected": "5 000"},
    "err_missing_amount": {},
    "err_invalid_amount": {},
    "err_missing_date": {},
    "err_expired_receipt": {"receipt_date": "25.11.2026", "max_hours": 24},
    "err_future_receipt": {"receipt_date": "25.11.2026"},
    "err_missing_receipt_no": {},
    "err_duplicate_receipt": {},
    "err_recipient_mismatch": {},
    "manual_review_expired": {},
    "request_submitted": {"request_id": 1},
    "manual_request_submitted": {"request_id": 1},
    "request_approved": {"request_id": 1},
    "request_rejected": {"request_id": 1, "reason": "example"},
    "default_reject_reason": {},
}
