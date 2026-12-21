"""Example tests for fairflow.web.settings."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from fairflow.web.settings import AppSettings, load_settings


def test_defaults_when_environment_is_empty(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="fairflow.web.settings"):
        settings = load_settings({})
    assert settings.db_path == Path("fairflow.db")
    assert settings.https_only is False
    assert settings.session_hours == 8
    assert len(settings.secret_key) >= 32
    assert "FAIRFLOW_SECRET_KEY" in caplog.text
    assert settings.secret_key not in caplog.text


def test_generated_keys_differ() -> None:
    assert load_settings({}).secret_key != load_settings({}).secret_key


def test_reads_environment_values(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    env = {
        "FAIRFLOW_DB_PATH": str(tmp_path / "x.db"),
        "FAIRFLOW_SECRET_KEY": "s3cret-value",
        "FAIRFLOW_HTTPS_ONLY": "1",
    }
    with caplog.at_level(logging.WARNING, logger="fairflow.web.settings"):
        settings = load_settings(env)
    assert settings == AppSettings(db_path=tmp_path / "x.db", secret_key="s3cret-value", https_only=True)
    assert caplog.text == ""


@pytest.mark.parametrize(
    ("value", "expected"),
    [("true", True), ("TRUE", True), ("True", True), ("1", True), ("0", False), ("false", False), ("", False)],
)
def test_https_only_parsing(value: str, expected: bool) -> None:
    settings = load_settings({"FAIRFLOW_SECRET_KEY": "k", "FAIRFLOW_HTTPS_ONLY": value})
    assert settings.https_only is expected


def test_empty_secret_key_is_treated_as_missing() -> None:
    assert load_settings({"FAIRFLOW_SECRET_KEY": ""}).secret_key != ""
