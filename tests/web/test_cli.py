"""Example tests for the ``fairflow-admin`` and ``fairflow-web`` commands (Req 16.11, 16.12)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from fairflow.web import cli
from fairflow.web.auth import verify_password
from fairflow.web.store import Store

PASSWORD = "correct-horse-42"


def _feed_passwords(monkeypatch: pytest.MonkeyPatch, *answers: str) -> list[str]:
    """Make ``getpass.getpass`` return ``answers`` in order; return the prompts seen."""
    prompts: list[str] = []
    it: Iterator[str] = iter(answers)

    def fake_getpass(prompt: str = "Password: ", stream: object = None) -> str:
        prompts.append(prompt)
        return next(it)

    monkeypatch.setattr(cli.getpass, "getpass", fake_getpass)
    return prompts


def _user_count(db: Path) -> int:
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "cli.db"


def test_init_db_creates_the_file(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert not db.exists()
    assert cli.admin_main(["init-db", "--db", str(db)]) == 0
    assert db.exists()
    assert str(db) in capsys.readouterr().out
    assert Store(db).list_farmers() == []


def test_init_db_uses_env_path_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "from_env.db"
    monkeypatch.setenv("FAIRFLOW_DB_PATH", str(target))
    assert cli.admin_main(["init-db"]) == 0
    assert target.exists()


def test_init_db_rejects_unsupported_schema(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    Store(db)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
    assert cli.admin_main(["init-db", "--db", str(db)]) == 1
    assert "99" in capsys.readouterr().err


def test_create_user_stores_a_verifiable_hash(
    db: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    prompts = _feed_passwords(monkeypatch, PASSWORD, PASSWORD)
    assert cli.admin_main(["create-user", "alice", "--db", str(db)]) == 0
    assert prompts == ["Password: ", "Repeat password: "]
    stored = Store(db).get_password_hash("alice")
    assert stored is not None
    assert PASSWORD not in stored
    assert verify_password(PASSWORD, stored)
    assert not verify_password("wrong-password", stored)
    out = capsys.readouterr()
    assert PASSWORD not in out.out and PASSWORD not in out.err


def test_create_user_accepts_exactly_eight_characters(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _feed_passwords(monkeypatch, "12345678", "12345678")
    assert cli.admin_main(["create-user", "bob", "--db", str(db)]) == 0
    assert Store(db).get_password_hash("bob") is not None


def test_create_user_rejects_short_password(
    db: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _feed_passwords(monkeypatch, "1234567", "1234567")
    assert cli.admin_main(["create-user", "alice", "--db", str(db)]) == 1
    assert Store(db).get_password_hash("alice") is None
    assert _user_count(db) == 0
    out = capsys.readouterr()
    assert "at least 8" in out.err
    assert "1234567" not in out.out + out.err


def test_create_user_rejects_mismatched_passwords(
    db: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _feed_passwords(monkeypatch, PASSWORD, PASSWORD + "x")
    assert cli.admin_main(["create-user", "alice", "--db", str(db)]) == 1
    assert _user_count(db) == 0
    out = capsys.readouterr()
    assert "do not match" in out.err
    assert PASSWORD not in out.out + out.err


def test_create_user_rejects_existing_username(
    db: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _feed_passwords(monkeypatch, PASSWORD, PASSWORD)
    assert cli.admin_main(["create-user", "alice", "--db", str(db)]) == 0
    original = Store(db).get_password_hash("alice")
    capsys.readouterr()

    _feed_passwords(monkeypatch, "another-pass-99", "another-pass-99")
    assert cli.admin_main(["create-user", "alice", "--db", str(db)]) == 1
    assert Store(db).get_password_hash("alice") == original
    assert _user_count(db) == 1
    assert "already exists" in capsys.readouterr().err


@pytest.mark.parametrize("username", ["", "has space", "a/b", "x" * 65, "naïve"])
def test_create_user_rejects_invalid_username(
    db: Path, monkeypatch: pytest.MonkeyPatch, username: str
) -> None:
    _feed_passwords(monkeypatch, PASSWORD, PASSWORD)
    assert cli.admin_main(["create-user", username, "--db", str(db)]) == 1
    if db.exists():
        assert _user_count(db) == 0


def test_store_add_user_rejects_duplicate(db: Path) -> None:
    from fairflow.errors import ValidationError

    store = Store(db)
    store.add_user("carol", "scrypt$hash-one")
    with pytest.raises(ValidationError) as excinfo:
        store.add_user("carol", "scrypt$hash-two")
    assert excinfo.value.field == "username"
    assert store.get_password_hash("carol") == "scrypt$hash-one"


def test_web_main_runs_uvicorn_with_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
    monkeypatch.setattr(cli.uvicorn, "run", lambda *a, **k: calls.append((a, k)))
    assert cli.web_main([]) == 0
    assert calls == [
        (("fairflow.web.app:app",), {"host": "127.0.0.1", "port": 8000, "reload": False})
    ]


def test_web_main_passes_host_port_and_reload(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
    monkeypatch.setattr(cli.uvicorn, "run", lambda *a, **k: calls.append((a, k)))
    assert cli.web_main(["--host", "0.0.0.0", "--port", "9001", "--reload"]) == 0
    assert calls == [
        (("fairflow.web.app:app",), {"host": "0.0.0.0", "port": 9001, "reload": True})
    ]
