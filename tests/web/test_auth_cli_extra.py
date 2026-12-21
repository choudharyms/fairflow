"""Extra example tests for authentication helpers and ``fairflow-admin``.

Complements tests/web/test_auth_helpers.py and tests/web/test_cli.py with
boundary and tampering cases (Req 16.8, 16.9, 16.11, 16.12).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from fairflow.web import auth, cli
from fairflow.web.auth import (
    check_csrf,
    csrf_token,
    current_user,
    login_redirect,
    safe_next,
    session_middleware_kwargs,
    sign_in,
    sign_out,
)
from fairflow.web.store import Store

NOW = 1_000_000.0
EIGHT_HOURS = 8 * 3600
PASSWORD = "correct-horse-42"

# Values written straight into the session to simulate a tampered or
# corrupted ``signed_in_at`` (the cookie is signed, so only server code or
# someone holding the secret key could produce these).
_TAMPERED_SIGNED_IN_AT = {
    "string": str(NOW),
    "none": None,
    "list": [NOW],
    "dict": {"t": NOW},
    "nan": float("nan"),
}


def _make_app() -> FastAPI:
    app = FastAPI()
    settings = SimpleNamespace(secret_key="extra-secret", session_hours=8, https_only=False)
    app.state.settings = settings
    app.add_middleware(SessionMiddleware, **session_middleware_kwargs(settings))

    @app.get("/whoami")
    def whoami(request: Request):
        return {"user": current_user(request)}

    @app.get("/signin/{name}")
    def do_sign_in(request: Request, name: str):
        sign_in(request, name)
        return {"csrf": request.session["csrf"]}

    @app.get("/signout")
    def do_sign_out(request: Request):
        sign_out(request)
        return {}

    @app.get("/tamper/{kind}")
    def tamper(request: Request, kind: str):
        request.session["user"] = "asha"
        request.session["signed_in_at"] = _TAMPERED_SIGNED_IN_AT[kind]
        return {}

    @app.get("/tamper-user")
    def tamper_user(request: Request):
        request.session["user"] = 123
        request.session["signed_in_at"] = auth.time.time()
        return {}

    @app.get("/token")
    def token(request: Request):
        return {"csrf": csrf_token(request)}

    @app.post("/submit")
    async def submit(request: Request):
        check_csrf(request, await request.form())
        return {"ok": True}

    return app


@pytest.fixture
def app() -> FastAPI:
    return _make_app()


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def _freeze(monkeypatch: pytest.MonkeyPatch, t: float) -> None:
    monkeypatch.setattr(auth.time, "time", lambda: t)


# --- session expiry (Req 16.8) --------------------------------------------


def test_session_valid_just_before_eight_hours(client, monkeypatch):
    _freeze(monkeypatch, NOW)
    client.get("/signin/asha")
    _freeze(monkeypatch, NOW + EIGHT_HOURS - 0.001)
    assert client.get("/whoami").json() == {"user": "asha"}


def test_session_has_ended_at_exactly_eight_hours(client, monkeypatch):
    # The cookie's Max-Age is 8 h, so the client drops it at exactly 8 h.
    _freeze(monkeypatch, NOW)
    client.get("/signin/asha")
    _freeze(monkeypatch, NOW + EIGHT_HOURS)
    assert client.get("/whoami").json() == {"user": None}


def test_session_expired_just_after_eight_hours(client, monkeypatch):
    _freeze(monkeypatch, NOW)
    client.get("/signin/asha")
    _freeze(monkeypatch, NOW + EIGHT_HOURS + 0.001)
    assert client.get("/whoami").json() == {"user": None}


def test_session_signed_in_in_the_future_is_rejected(client, monkeypatch):
    _freeze(monkeypatch, NOW + 3600)
    client.get("/signin/asha")
    _freeze(monkeypatch, NOW)
    assert client.get("/whoami").json() == {"user": None}


@pytest.mark.parametrize("kind", sorted(_TAMPERED_SIGNED_IN_AT))
def test_session_with_tampered_signed_in_at_is_not_signed_in(client, kind):
    client.get(f"/tamper/{kind}")
    assert client.get("/whoami").json() == {"user": None}


def test_session_with_non_string_user_is_not_signed_in(client):
    client.get("/tamper-user")
    assert client.get("/whoami").json() == {"user": None}


# --- anti-forgery tokens (Req 16.9) ----------------------------------------


def test_csrf_token_from_another_session_is_rejected(app):
    first, second = TestClient(app), TestClient(app)
    first_token = first.get("/signin/asha").json()["csrf"]
    second_token = second.get("/signin/ravi").json()["csrf"]
    assert first_token != second_token
    assert second.post("/submit", data={"csrf_token": first_token}).status_code == 403
    assert second.post("/submit", data={"csrf_token": second_token}).status_code == 200


def test_csrf_token_rejected_after_sign_out(client):
    token = client.get("/signin/asha").json()["csrf"]
    client.get("/signout")
    assert client.post("/submit", data={"csrf_token": token}).status_code == 403


def test_csrf_empty_token_is_rejected(client):
    client.get("/token")
    assert client.post("/submit", data={"csrf_token": ""}).status_code == 403


def test_csrf_token_with_extra_character_is_rejected(client):
    token = client.get("/token").json()["csrf"]
    assert client.post("/submit", data={"csrf_token": token + "x"}).status_code == 403


# --- safe_next and login_redirect ------------------------------------------


@pytest.mark.parametrize(
    "target",
    [
        "///evil.com",
        "//evil.com/path",
        "HTTPS://evil.com",
        "http://evil.com/",
        " //evil.com",
        "/\x00/evil.com",
        "/\r\n//evil.com",
        "\\\\evil.com",
    ],
)
def test_safe_next_rejects_external_targets(target):
    assert safe_next(target) == "/"


def test_safe_next_keeps_encoded_slashes_as_local_path():
    assert safe_next("/%2F%2Fevil.com") == "/%2F%2Fevil.com"


def test_login_redirect_drops_external_next():
    response = login_redirect("//evil.com")
    assert response.status_code == 303
    location = urlsplit(response.headers["location"])
    assert location.path == "/login"
    assert parse_qs(location.query)["next"] == ["/"]


# --- fairflow-admin (Req 16.11, 16.12) -------------------------------------


def _feed_passwords(monkeypatch: pytest.MonkeyPatch, *answers: str) -> None:
    it: Iterator[str] = iter(answers)
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="", stream=None: next(it))


def _user_count(db: Path) -> int:
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def _set_schema_version(db: Path, version: str) -> None:
    Store(db)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (version,))


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "extra.db"


def test_create_user_success_reports_username(db, monkeypatch, capsys):
    _feed_passwords(monkeypatch, PASSWORD, PASSWORD)
    assert cli.admin_main(["create-user", "asha.k_1-x", "--db", str(db)]) == 0
    assert _user_count(db) == 1
    assert "asha.k_1-x" in capsys.readouterr().out


def test_create_user_mismatch_checked_before_length(db, monkeypatch, capsys):
    _feed_passwords(monkeypatch, "short", "different")
    assert cli.admin_main(["create-user", "asha", "--db", str(db)]) == 1
    assert _user_count(db) == 0
    err = capsys.readouterr().err
    assert "do not match" in err
    assert "short" not in err and "different" not in err


def test_create_user_empty_password_is_rejected(db, monkeypatch, capsys):
    _feed_passwords(monkeypatch, "", "")
    assert cli.admin_main(["create-user", "asha", "--db", str(db)]) == 1
    assert _user_count(db) == 0
    assert "at least 8" in capsys.readouterr().err


def test_create_user_cancelled_prompt_stores_nothing(db, monkeypatch, capsys):
    def cancel(prompt="", stream=None):
        raise EOFError

    monkeypatch.setattr(cli.getpass, "getpass", cancel)
    assert cli.admin_main(["create-user", "asha", "--db", str(db)]) == 1
    assert _user_count(db) == 0
    assert "cancelled" in capsys.readouterr().err


def test_create_user_duplicate_does_not_prompt_for_password(db, monkeypatch, capsys):
    _feed_passwords(monkeypatch, PASSWORD, PASSWORD)
    assert cli.admin_main(["create-user", "asha", "--db", str(db)]) == 0
    capsys.readouterr()

    def must_not_prompt(prompt="", stream=None):
        raise AssertionError("prompted for a password for an existing user")

    monkeypatch.setattr(cli.getpass, "getpass", must_not_prompt)
    assert cli.admin_main(["create-user", "asha", "--db", str(db)]) == 1
    assert _user_count(db) == 1
    assert "already exists" in capsys.readouterr().err


def test_create_user_on_unsupported_schema_stores_nothing(db, monkeypatch, capsys):
    _set_schema_version(db, "99")
    _feed_passwords(monkeypatch, PASSWORD, PASSWORD)
    assert cli.admin_main(["create-user", "asha", "--db", str(db)]) == 1
    assert _user_count(db) == 0
    assert "99" in capsys.readouterr().err


def test_init_db_on_unsupported_schema_leaves_version_unchanged(db, capsys):
    _set_schema_version(db, "99")
    assert cli.admin_main(["init-db", "--db", str(db)]) == 1
    assert "99" in capsys.readouterr().err
    with sqlite3.connect(db) as conn:
        version = conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()[0]
    assert version == "99"


def test_init_db_is_idempotent(db, capsys):
    assert cli.admin_main(["init-db", "--db", str(db)]) == 0
    assert cli.admin_main(["init-db", "--db", str(db)]) == 0
    assert Store(db).list_farmers() == []
