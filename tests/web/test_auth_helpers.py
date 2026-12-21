"""Example tests for the authentication helpers in fairflow.web.auth."""

from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from fairflow.web import auth
from fairflow.web.auth import (
    DUMMY_HASH,
    check_csrf,
    csrf_token,
    current_user,
    hash_password,
    install_auth_handlers,
    require_member,
    safe_next,
    session_middleware_kwargs,
    sign_in,
    sign_out,
    verify_password,
)


# --- password hashing -----------------------------------------------------


def test_hash_and_verify_round_trip():
    encoded = hash_password("correct horse")
    assert encoded.startswith("scrypt$16384$8$1$")
    assert len(encoded.split("$")) == 6
    assert "correct horse" not in encoded
    assert verify_password("correct horse", encoded)


def test_wrong_password_is_rejected():
    encoded = hash_password("correct horse")
    assert not verify_password("correct horsf", encoded)
    assert not verify_password("", encoded)


def test_salt_is_random():
    first, second = hash_password("same password"), hash_password("same password")
    assert first != second
    assert first.split("$")[4] != second.split("$")[4]
    assert verify_password("same password", first)
    assert verify_password("same password", second)


@pytest.mark.parametrize(
    "encoded",
    [
        "",
        "not a hash",
        "bcrypt$16384$8$1$c2FsdA==$aGFzaA==",
        "scrypt$abc$8$1$c2FsdA==$aGFzaA==",
        "scrypt$16384$8$1$!!!$aGFzaA==",
        "scrypt$16384$8$1$c2FsdA==",
        "scrypt$1000$8$1$c2FsdA==$aGFzaA==",  # n not a power of two
        "scrypt$1073741824$8$1$c2FsdA==$aGFzaA==",  # n too large
    ],
)
def test_malformed_hash_returns_false(encoded):
    assert verify_password("anything", encoded) is False


def test_dummy_hash_is_well_formed_and_matches_nothing_obvious():
    assert DUMMY_HASH.startswith("scrypt$")
    assert not verify_password("", DUMMY_HASH)
    assert not verify_password("password", DUMMY_HASH)


# --- tiny app for session helpers -----------------------------------------


def _make_app(session_hours: int | None = None) -> FastAPI:
    app = FastAPI()
    settings = SimpleNamespace(
        secret_key="test-secret",
        session_hours=session_hours if session_hours is not None else 8,
        https_only=False,
    )
    if session_hours is not None:
        app.state.settings = settings
    app.add_middleware(SessionMiddleware, **session_middleware_kwargs(settings))
    install_auth_handlers(app)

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

    @app.get("/members-only")
    def members_only(request: Request):
        return {"user": require_member(request)}

    @app.get("/token")
    def token(request: Request):
        return {"csrf": csrf_token(request)}

    @app.post("/submit")
    async def submit(request: Request):
        check_csrf(request, await request.form())
        return {"ok": True}

    return app


@pytest.fixture
def client():
    return TestClient(_make_app())


def test_sign_in_and_sign_out(client):
    assert client.get("/whoami").json() == {"user": None}
    client.get("/signin/asha")
    assert client.get("/whoami").json() == {"user": "asha"}
    client.get("/signout")
    assert client.get("/whoami").json() == {"user": None}


def _fake_auth_clock(monkeypatch, now: float) -> None:
    """Make ``fairflow.web.auth`` read ``now`` as the current time.

    Only the clock that auth uses is replaced. Patching ``time.time`` globally
    would also move the test client's cookie jar, which drops the cookie at the
    faked expiry and sends it again when the clock steps back, so the session
    would look revived for reasons unrelated to the app.
    """
    monkeypatch.setattr(auth, "time", SimpleNamespace(time=lambda: now))


def test_session_expires_after_eight_hours(client, monkeypatch):
    now = 1_000_000.0
    _fake_auth_clock(monkeypatch, now)
    client.get("/signin/asha")

    _fake_auth_clock(monkeypatch, now + 8 * 3600 - 1)
    assert client.get("/whoami").json() == {"user": "asha"}

    _fake_auth_clock(monkeypatch, now + 8 * 3600 + 1)
    assert client.get("/whoami").json() == {"user": None}

    # The expired session was cleared, so returning to an earlier time does not revive it.
    _fake_auth_clock(monkeypatch, now)
    assert client.get("/whoami").json() == {"user": None}


def test_session_hours_read_from_app_settings(monkeypatch):
    client = TestClient(_make_app(session_hours=1))
    now = 2_000_000.0
    _fake_auth_clock(monkeypatch, now)
    client.get("/signin/asha")
    _fake_auth_clock(monkeypatch, now + 3600 + 1)
    assert client.get("/whoami").json() == {"user": None}


def test_require_member_redirects_with_next(client):
    response = client.get("/members-only?x=1&y=two", follow_redirects=False)
    assert response.status_code == 303
    location = urlsplit(response.headers["location"])
    assert location.path == "/login"
    assert parse_qs(location.query)["next"] == ["/members-only?x=1&y=two"]


def test_require_member_allows_signed_in_user(client):
    client.get("/signin/asha")
    response = client.get("/members-only", follow_redirects=False)
    assert response.status_code == 200
    assert response.json() == {"user": "asha"}


def test_csrf_token_is_stable_within_session(client):
    first = client.get("/token").json()["csrf"]
    second = client.get("/token").json()["csrf"]
    assert first == second
    assert len(first) >= 32


def test_csrf_valid_token_is_accepted(client):
    token = client.get("/token").json()["csrf"]
    response = client.post("/submit", data={"csrf_token": token})
    assert response.status_code == 200


def test_csrf_missing_token_is_rejected(client):
    client.get("/token")
    assert client.post("/submit", data={}).status_code == 403


def test_csrf_wrong_token_is_rejected(client):
    client.get("/token")
    assert client.post("/submit", data={"csrf_token": "wrong"}).status_code == 403


def test_csrf_rejected_when_session_has_no_token(client):
    assert client.post("/submit", data={"csrf_token": "anything"}).status_code == 403


def test_sign_in_rotates_csrf_token(client):
    before = client.get("/token").json()["csrf"]
    after = client.get("/signin/asha").json()["csrf"]
    assert before != after
    assert client.post("/submit", data={"csrf_token": before}).status_code == 403
    assert client.post("/submit", data={"csrf_token": after}).status_code == 200


# --- safe_next and middleware settings ------------------------------------


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("/farmers", "/farmers"),
        ("/cycles/C1?farmer=F01", "/cycles/C1?farmer=F01"),
        ("//evil.com", "/"),
        ("https://evil.com", "/"),
        ("javascript:alert(1)", "/"),
        ("/\\evil.com", "/"),
        ("/\tevil", "/"),
        ("farmers", "/"),
        ("", "/"),
        (None, "/"),
    ],
)
def test_safe_next(target, expected):
    assert safe_next(target) == expected


def test_session_middleware_kwargs():
    settings = SimpleNamespace(secret_key="k", session_hours=8, https_only=True)
    assert session_middleware_kwargs(settings) == {
        "secret_key": "k",
        "max_age": 8 * 3600,
        "same_site": "lax",
        "https_only": True,
        "session_cookie": "fairflow_session",
    }


def test_session_cookie_flags():
    app = _make_app()
    with TestClient(app) as client:
        response = client.get("/signin/asha")
    cookie = response.headers["set-cookie"].lower()
    assert cookie.startswith("fairflow_session=")
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
