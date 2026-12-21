"""HTTP tests for the Web_App shell: layout, static files, errors, sign-in and sign-out.

Validates Requirements 11.1, 11.12, 11.14, 11.15, 12.9, 15.8, 16.4, 16.5,
16.7, 16.9, 16.10.
"""

from __future__ import annotations

import importlib
import logging
import re
import sqlite3
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import fairflow.web.app as web_app
from fairflow.web.app import create_app
from fairflow.web.auth import hash_password
from fairflow.web.settings import AppSettings
from fairflow.web.store import SchemaVersionError, Store
from web.helpers import MEMBER_PASSWORD, MEMBER_USERNAME, csrf_from, sign_in

LOGIN_FAILED = "Incorrect username or password."
NAV_HREFS = ("/", "/farmers", "/cycles", "/scenarios", "/history", "/settings")


def _error_paragraph(html: str) -> str:
    match = re.search(r'<p class="flash flash-error"[^>]*>(.*?)</p>', html, re.S)
    assert match is not None, "no error message on the page"
    return match.group(1).strip()


# --------------------------------------------------------------------------- layout


def test_overview_renders_layout_with_navigation(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    html = response.text
    assert '<meta name="viewport"' in html
    assert 'href="/static/app.css"' in html
    for href in NAV_HREFS:
        assert f'href="{href}"' in html
    assert re.search(r'<a href="/" aria-current="page">Overview</a>', html)
    assert html.count('aria-current="page"') == 1
    assert 'href="#main"' in html and 'id="main"' in html
    assert ">Sign in<" in html
    assert "Signed in as" not in html


def test_stylesheet_and_icon_are_served(client: TestClient) -> None:
    css = client.get("/static/app.css")
    assert css.status_code == 200
    assert css.headers["content-type"].startswith("text/css")
    assert ":focus-visible" in css.text
    assert ".table-wrap" in css.text
    icon = client.get("/static/favicon.svg")
    assert icon.status_code == 200
    assert icon.headers["content-type"].startswith("image/svg+xml")


def test_pages_reference_no_external_resources(client: TestClient) -> None:
    for path in ("/", "/login", "/no-such-page"):
        html = client.get(path).text
        assert not re.search(r"""(?:src|href|action)\s*=\s*["']?(?:https?:)?//""", html), path
        assert "<script" not in html.lower(), path


def test_unknown_path_renders_404_page_in_layout(client: TestClient) -> None:
    response = client.get("/no-such-page")
    assert response.status_code == 404
    assert "Page not found" in response.text
    assert 'href="/static/app.css"' in response.text
    assert 'href="/farmers"' in response.text


def test_unhandled_error_renders_500_without_details(
    app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    async def boom() -> None:
        raise RuntimeError("secret-internal-detail")

    app.add_api_route("/test-only-boom", boom)
    with caplog.at_level(logging.ERROR, logger="fairflow.web.app"):
        with TestClient(app, raise_server_exceptions=False) as c:
            response = c.get("/test-only-boom")
    assert response.status_code == 500
    assert "Something went wrong" in response.text
    assert 'href="/static/app.css"' in response.text
    assert "secret-internal-detail" not in response.text
    assert "RuntimeError" not in response.text
    assert "Traceback" not in response.text
    assert any("/test-only-boom" in record.getMessage() for record in caplog.records)


# --------------------------------------------------------------------------- app creation


def test_import_does_not_create_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FAIRFLOW_DB_PATH", raising=False)
    monkeypatch.setenv("FAIRFLOW_SECRET_KEY", "import-test")
    module = importlib.reload(web_app)
    # Drop any app built by an earlier access so this test builds its own;
    # monkeypatch restores the module dict afterwards.
    monkeypatch.delitem(vars(module), "app", raising=False)
    assert not (tmp_path / "fairflow.db").exists()
    app = module.app
    assert isinstance(app, FastAPI)
    assert app.state.settings.db_path == Path("fairflow.db")
    assert not (tmp_path / "fairflow.db").exists()
    assert list(tmp_path.iterdir()) == []


def test_store_opens_at_startup(app: FastAPI, app_settings: AppSettings) -> None:
    assert app.state.settings is app_settings
    assert not app_settings.db_path.exists()
    with TestClient(app):
        assert isinstance(app.state.store, Store)
        assert app_settings.db_path.exists()


def test_unsupported_schema_version_stops_startup(app_settings: AppSettings) -> None:
    Store(app_settings.db_path)
    with sqlite3.connect(app_settings.db_path) as conn:
        conn.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
    conn.close()
    with pytest.raises(SchemaVersionError):
        with TestClient(create_app(app_settings)):
            pass


# --------------------------------------------------------------------------- sign-in


def test_login_page_renders_form(client: TestClient) -> None:
    response = client.get("/login?next=/history")
    assert response.status_code == 200
    html = response.text
    assert 'action="/login"' in html
    assert 'name="username"' in html and 'type="password"' in html
    assert 'name="next" value="/history"' in html
    assert csrf_from(html)


def test_login_success_redirects_to_next_and_shows_user(
    client: TestClient, store: Store
) -> None:
    store.add_user(MEMBER_USERNAME, hash_password(MEMBER_PASSWORD))
    response = sign_in(client, next="/?welcome=1")
    assert response.status_code == 303
    assert response.headers["location"] == "/?welcome=1"
    page = client.get(response.headers["location"]).text
    assert f"<strong>{MEMBER_USERNAME}</strong>" in page
    assert "Sign out" in page
    assert 'action="/logout"' in page
    assert ">Sign in<" not in page


def test_signed_in_user_visiting_login_is_redirected(member_client: TestClient) -> None:
    response = member_client.get("/login?next=/history", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/history"


@pytest.mark.parametrize("target", ["//evil.com", "https://evil.com/", "/\\evil.com", "evil"])
def test_unsafe_next_redirects_to_root(client: TestClient, store: Store, target: str) -> None:
    store.add_user(MEMBER_USERNAME, hash_password(MEMBER_PASSWORD))
    response = sign_in(client, next=target)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_wrong_password_and_unknown_user_get_identical_failure(
    app: FastAPI, store: Store
) -> None:
    store.add_user(MEMBER_USERNAME, hash_password(MEMBER_PASSWORD))
    secret = "Wrong-Pa55word-xyz"
    pages = []
    for username in (MEMBER_USERNAME, "nobody-here"):
        with TestClient(app) as c:
            response = sign_in(c, username=username, password=secret)
            assert response.status_code == 401
            assert LOGIN_FAILED in response.text
            assert secret not in response.text
            assert f'value="{username}"' in response.text
            pages.append(_error_paragraph(response.text))
            after = c.get("/").text
            assert "Signed in as" not in after
            assert ">Sign in<" in after
    assert pages[0] == pages[1] == LOGIN_FAILED


def test_session_cookie_is_httponly_and_samesite_lax(client: TestClient) -> None:
    response = client.get("/login")
    cookie = response.headers.get("set-cookie", "")
    assert cookie.startswith("fairflow_session=")
    lowered = cookie.lower()
    assert "httponly" in lowered
    assert "samesite=lax" in lowered
    assert "secure" not in lowered


def test_login_without_csrf_is_refused(client: TestClient, store: Store) -> None:
    store.add_user(MEMBER_USERNAME, hash_password(MEMBER_PASSWORD))
    client.get("/login")
    response = client.post(
        "/login",
        data={"username": MEMBER_USERNAME, "password": MEMBER_PASSWORD, "next": "/"},
        follow_redirects=False,
    )
    assert response.status_code == 403
    assert "Request refused" in response.text
    assert "Signed in as" not in client.get("/").text


def test_login_with_wrong_csrf_is_refused(client: TestClient, store: Store) -> None:
    store.add_user(MEMBER_USERNAME, hash_password(MEMBER_PASSWORD))
    client.get("/login")
    response = client.post(
        "/login",
        data={"csrf_token": "forged", "username": MEMBER_USERNAME, "password": MEMBER_PASSWORD},
        follow_redirects=False,
    )
    assert response.status_code == 403


# --------------------------------------------------------------------------- sign-out


def test_logout_ends_session(member_client: TestClient) -> None:
    page = member_client.get("/").text
    assert "Signed in as" in page
    response = member_client.post(
        "/logout", data={"csrf_token": csrf_from(page)}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    after = member_client.get("/").text
    assert "Signed in as" not in after
    assert ">Sign in<" in after
    assert "Signed out." in after


def test_logout_without_csrf_is_refused(member_client: TestClient) -> None:
    response = member_client.post("/logout", data={}, follow_redirects=False)
    assert response.status_code == 403
    assert "Signed in as" in member_client.get("/").text
