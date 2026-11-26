import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from bot.config import ConfigError, ContentManager, Settings
from bot.main import cli

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config/content.yaml"


def test_settings_use_private_preview_by_default(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("BOT_TOKEN=example-token\n", encoding="utf-8")
    with patch.dict(os.environ, clear=True):
        settings = Settings.from_env()
    assert settings.bot_token == "example-token"
    assert settings.preview_mode
    assert settings.bot_token not in repr(settings)


def test_live_mode_requires_admin_configuration(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with patch.dict(os.environ, {"BOT_TOKEN": "example-token", "PREVIEW_MODE": "false"}, clear=True):
        with pytest.raises(ValueError, match="Set ADMIN_IDS or ADMIN_USERNAME"):
            Settings.from_env()
        os.environ["ADMIN_IDS"] = "42"
        assert not Settings.from_env().preview_mode


def test_config_check_runs_without_loading_bot_settings(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["bot.main", "--check-config", str(CONFIG_PATH)])
    with patch.object(Settings, "from_env", side_effect=AssertionError):
        cli()
    assert "is valid." in capsys.readouterr().out


@pytest.mark.parametrize(("path", "value"), [
    (("kaspi", "expected_amount_kzt"), 0),
    (("kaspi", "expected_amount_kzt"), 100.50),
    (("kaspi", "expected_amount_kzt"), 2**63),
    (("kaspi", "expected_recipient"), False),
    (("kaspi", "max_receipt_age_hours"), 0),
    (("locales", "en", "request_approved"), "Approved {unknown}."),
    (("locales", "en", "expected_amount"), "Submit a receipt."),
    (("locales", "kz", "btn_submit"), None),
])
def test_invalid_reload_preserves_settings(tmp_path, path, value):
    config = tmp_path / "content.yaml"
    config.write_bytes(CONFIG_PATH.read_bytes())
    manager = ContentManager(config)
    active = manager.current
    raw = yaml.safe_load(config.read_text(encoding="utf-8"))
    field = raw
    for key in path[:-1]:
        field = field[key]
    field[path[-1]] = value
    config.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")

    with pytest.raises(ConfigError):
        manager.reload()
    assert manager.current is active


def test_reload_accepts_an_optional_fixed_amount(tmp_path):
    config = tmp_path / "content.yaml"
    source = CONFIG_PATH.read_text(encoding="utf-8")
    config.write_text(source, encoding="utf-8")
    manager = ContentManager(config)
    assert manager.current.kaspi.expected_amount_kzt is None
    config.write_text(source.replace("expected_amount_kzt: null", "expected_amount_kzt: 100"), encoding="utf-8")
    assert manager.reload().kaspi.expected_amount_kzt == 100
    config.write_text(source, encoding="utf-8")
    assert manager.reload().kaspi.expected_amount_kzt is None
