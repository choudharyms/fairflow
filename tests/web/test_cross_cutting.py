"""Cross-cutting HTTP tests of the Web_App.

Routes are discovered from ``app.routes``, so a new GET or POST route is
covered without editing this module.

Validates Requirements 11.12, 11.13, 11.14, 11.15, 12.8, 15.3, 16.3, 16.9.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from web.helpers import MEMBER_PASSWORD, MEMBER_USERNAME, csrf_from, sign_in

from fairflow.web import services
from fairflow.web.app import create_app
from fairflow.web.auth import hash_password
from fairflow.web.forms import settings_form_values
from fairflow.web.routes import ROUTERS
from fairflow.web.settings import AppSettings
from fairflow.web.store import DEFAULT_DAILY_SETTINGS, Store

FARMER_ID = "F01"
CYCLE_ID = "C1"
PATH_PARAMS = {"farmer_id": FARMER_ID, "cycle_id": CYCLE_ID}

# POST routes open to Visitors; every other POST route is a member action.
PUBLIC_POSTS = frozenset({"/login", "/logout"})
# GET pages that only Committee_Members may open (a Visitor is sent to sign in).
MEMBER_GETS = frozenset({"/farmers/new", "/farmers/{farmer_id}/edit", "/farmers/{farmer_id}/delete"})
# Extra query-string variants of GET pages, so scenario results are checked too.
QUERY_VARIANTS = {
    "/cycles/{cycle_id}": ["farmer=F05"],
    "/cycles/{cycle_id}/outage": ["start=8&end=32", "start=8&end=32&start2=44&end2=46&farmer=F03"],
    "/cycles/{cycle_id}/shortage": ["available_pct=30&extraction_pct=30", "available_pct=100&extraction_pct=0"],
    "/history": ["cycle=C1&farmer=F01"],
}

# Every field any POST form reads, with valid values, so that a request that
# slipped past a check would change the store.
FORM_DATA = {
    "name": "Asha",
    "area_ha": "1.5",
    "crop": "wheat",
    "stage": "initial",
    "soil_moisture": "0.3",
    "position": "0.5",
    "conveyance_efficiency": "0.9",
    "seed": "1",
    "count": "10",
    "username": MEMBER_USERNAME,
    "password": MEMBER_PASSWORD,
    **settings_form_values(DEFAULT_DAILY_SETTINGS),
    "cycle_days": "7",
}

_EXTERNAL_RE = re.compile(r"""\b(?:src|href|action)\s*=\s*["']?\s*(?:https?:)?//""", re.IGNORECASE)
_EXTERNAL_URL_RE = re.compile(r"""url\(\s*["']?\s*(?:https?:)?//""", re.IGNORECASE)
_CSRF_VALUE_RE = re.compile(r'(name="csrf_token"\s+value=")[^"]+(")')


def _routes(method: str) -> list[str]:
    # Read the APIRouter objects that create_app includes. Recent FastAPI versions
    # wrap included routers in objects that are not APIRoute, so app.routes can
    # no longer be filtered by type.
    return sorted(
        {
            r.path
            for router in ROUTERS
            for r in router.routes
            if isinstance(r, APIRoute) and method in r.methods
        }
    )


POST_PATHS = _routes("POST")
GET_PATHS = _routes("GET")
MEMBER_POSTS = [p for p in POST_PATHS if p not in PUBLIC_POSTS]


def concrete(path: str) -> str:
    return path.format(**PATH_PARAMS)


def dump(store: Store) -> str:
    """Every table of the Data_Store as SQL text, to check that nothing changed."""
    with closing(sqlite3.connect(store.db_path)) as conn:
        return "\n".join(conn.iterdump())


def login_location(path: str) -> str:
    return "/login?next=" + quote(path, safe="")


def visitor_token(client: TestClient) -> str:
    """A valid anti-forgery token of the Visitor's own session."""
    return csrf_from(client.get("/login").text)


def member_token(client: TestClient) -> str:
    return csrf_from(client.get("/").text)


def assert_layout(html: str) -> None:
    """Shared layout with the local stylesheet and no external resources or scripts."""
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in html
    assert '<link rel="stylesheet" href="/static/app.css">' in html
    assert '<nav class="site-nav"' in html
    assert _EXTERNAL_RE.search(html) is None, _EXTERNAL_RE.search(html)
    assert _EXTERNAL_URL_RE.search(html) is None
    assert re.search(r"<script\b", html, re.IGNORECASE) is None
    tables = len(re.findall(r"<table\b", html))
    wrapped = len(re.findall(r'<div class="table-wrap">\s*<table\b', html))
    assert wrapped == tables


@pytest.fixture
def seeded(store: Store) -> Store:
    """Twelve simulated Farmers (F01 to F12) and one committed cycle C1."""
    store.load_demo_network(42, 12)
    services.commit_cycle(store, MEMBER_USERNAME)
    return store


def test_route_discovery_finds_the_known_routes() -> None:
    assert {"/login", "/logout", "/farmers", "/farmers/{farmer_id}", "/cycles", "/settings"} <= set(POST_PATHS)
    assert {"/", "/farmers", "/cycles/{cycle_id}/outage", "/history", "/settings"} <= set(GET_PATHS)


# --------------------------------------------------------------------------- anti-forgery (Req 16.9)


@pytest.mark.parametrize("path", POST_PATHS)
def test_member_post_without_csrf_is_403_and_store_unchanged(
    seeded: Store, member_client: TestClient, path: str
) -> None:
    before = dump(seeded)
    response = member_client.post(concrete(path), data=FORM_DATA, follow_redirects=False)
    assert response.status_code == 403
    assert dump(seeded) == before
    # The session survives the refused request (a refused /logout signs nobody out).
    assert f"Signed in as <strong>{MEMBER_USERNAME}</strong>" in member_client.get("/").text


@pytest.mark.parametrize("path", POST_PATHS)
def test_visitor_post_without_csrf_is_403_and_store_unchanged(
    seeded: Store, client: TestClient, path: str
) -> None:
    visitor_token(client)  # the session has a token, but the form does not carry it
    before = dump(seeded)
    response = client.post(concrete(path), data=FORM_DATA, follow_redirects=False)
    assert response.status_code == 403
    assert dump(seeded) == before


# --------------------------------------------------------------------------- access control (Req 16.3)


@pytest.mark.parametrize("path", MEMBER_POSTS)
def test_visitor_member_action_redirects_to_login_and_store_unchanged(
    seeded: Store, client: TestClient, path: str
) -> None:
    before = dump(seeded)
    data = {**FORM_DATA, "csrf_token": visitor_token(client)}
    response = client.post(concrete(path), data=data, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == login_location(concrete(path))
    assert dump(seeded) == before


@pytest.mark.parametrize("path", sorted(MEMBER_GETS))
def test_visitor_member_page_redirects_to_login(seeded: Store, client: TestClient, path: str) -> None:
    before = dump(seeded)
    response = client.get(concrete(path), follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == login_location(concrete(path))
    assert dump(seeded) == before


# --------------------------------------------------------------------------- not found (Req 11.12)


@pytest.mark.parametrize(
    "path",
    [
        "/farmers/F99",
        "/farmers/F99/edit",
        "/farmers/F99/delete",
        "/cycles/C99",
        "/cycles/C99/outage",
        "/cycles/C99/outage?start=8&end=32",
        "/cycles/C99/shortage",
        "/cycles/C99/shortage?available_pct=30&extraction_pct=30",
        "/no-such-page",
    ],
)
def test_unknown_get_is_404_with_layout(seeded: Store, member_client: TestClient, path: str) -> None:
    response = member_client.get(path)
    assert response.status_code == 404
    assert "Page not found" in response.text
    assert_layout(response.text)


@pytest.mark.parametrize("path", ["/farmers/F99", "/cycles/C99", "/cycles/C99/outage", "/cycles/C99/shortage"])
def test_unknown_public_page_is_404_for_visitors(seeded: Store, client: TestClient, path: str) -> None:
    response = client.get(path)
    assert response.status_code == 404
    assert_layout(response.text)


@pytest.mark.parametrize("path", [p for p in MEMBER_POSTS if "{farmer_id}" in p])
def test_member_post_to_unknown_farmer_is_404_and_store_unchanged(
    seeded: Store, member_client: TestClient, path: str
) -> None:
    before = dump(seeded)
    data = {**FORM_DATA, "csrf_token": member_token(member_client)}
    response = member_client.post(path.format(farmer_id="F99"), data=data, follow_redirects=False)
    assert response.status_code == 404
    assert_layout(response.text)
    assert dump(seeded) == before


# --------------------------------------------------------------------------- every page (Req 11.13 to 11.15)


def _page_urls() -> list[tuple[str, str]]:
    urls = []
    for path in GET_PATHS:
        urls.append((path, concrete(path)))
        for query in QUERY_VARIANTS.get(path, []):
            urls.append((path, f"{concrete(path)}?{query}"))
    return urls


PAGE_URLS = _page_urls()


@pytest.mark.parametrize(("route", "url"), PAGE_URLS, ids=[u for _, u in PAGE_URLS])
@pytest.mark.parametrize("role", ["visitor", "member"])
def test_every_page_is_self_contained(
    seeded: Store, client: TestClient, member_client: TestClient, route: str, url: str, role: str
) -> None:
    http = member_client if role == "member" else client
    before = dump(seeded)
    response = http.get(url, follow_redirects=False)
    if role == "member" and route == "/login":
        assert response.status_code == 303
    elif role == "visitor" and route in MEMBER_GETS:
        assert response.status_code == 303
        assert response.headers["location"].startswith("/login?next=")
    else:
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("text/html")
        assert_layout(response.text)
    assert dump(seeded) == before  # GET pages never write


@pytest.mark.parametrize("path", [p for p in GET_PATHS if "{" not in p and p not in MEMBER_GETS])
def test_every_page_is_self_contained_with_an_empty_store(client: TestClient, path: str) -> None:
    response = client.get(path)
    assert response.status_code == 200
    assert_layout(response.text)


def test_stylesheet_is_served_locally(client: TestClient) -> None:
    response = client.get("/static/app.css")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/css")
    assert _EXTERNAL_URL_RE.search(response.text) is None
    assert "@import" not in response.text


# --------------------------------------------------------------------------- persistence (Req 15.3)

PERSISTED_PAGES = ("/", "/farmers", "/farmers/F01", "/cycles", "/cycles/C1", "/cycles/C2", "/history", "/settings")


def _normalize(html: str) -> str:
    return _CSRF_VALUE_RE.sub(r"\1-\2", html)


def _visitor_pages(app: FastAPI) -> dict[str, str]:
    with TestClient(app) as visitor:
        pages = {}
        for path in PERSISTED_PAGES:
            response = visitor.get(path)
            assert response.status_code == 200, path
            pages[path] = _normalize(response.text)
        return pages


def test_second_app_on_the_same_file_shows_the_same_data(tmp_path: Path) -> None:
    settings = AppSettings(db_path=tmp_path / "shared.db", secret_key="test-secret")

    app_a = create_app(settings)
    with TestClient(app_a) as member:
        store_a: Store = app_a.state.store
        store_a.add_user(MEMBER_USERNAME, hash_password(MEMBER_PASSWORD))
        assert sign_in(member).status_code == 303

        def post(path: str, data: dict[str, str]) -> None:
            token = member_token(member)
            response = member.post(path, data={**data, "csrf_token": token}, follow_redirects=False)
            assert response.status_code == 303, (path, response.text)

        post("/farmers/demo", {"seed": "42", "count": "12"})
        post("/farmers", {k: FORM_DATA[k] for k in ("name", "area_ha", "crop", "stage", "soil_moisture", "position", "conveyance_efficiency")})
        post("/farmers/F02/advance-stage", {})
        post("/farmers/F03/delete", {})
        post("/settings", {**settings_form_values(DEFAULT_DAILY_SETTINGS), "cycle_days": "6"})
        post("/cycles", {})
        post("/farmers/F04/advance-stage", {})
        post("/cycles", {})
        records_a = store_a.ledger().records()
    pages_a = _visitor_pages(app_a)

    app_b = create_app(settings)
    pages_b = _visitor_pages(app_b)
    for path in PERSISTED_PAGES:
        assert pages_b[path] == pages_a[path], path

    # The pages compared above carry the data, not just an empty shell.
    assert 'href="/farmers/F13">Asha</a>' in pages_b["/farmers"]
    assert 'href="/farmers/F03"' not in pages_b["/farmers"]
    assert 'href="/cycles/C2"' in pages_b["/cycles"] and 'href="/cycles/C1"' in pages_b["/cycles"]
    with TestClient(app_b) as member_b:
        store_b: Store = app_b.state.store
        assert store_b.get_daily_settings().cycle_days == 6
        assert store_b.ledger().records() == records_a
        assert len(records_a) == 24
        # The account survives the restart too.
        assert sign_in(member_b).status_code == 303
        assert f"Signed in as <strong>{MEMBER_USERNAME}</strong>" in member_b.get("/").text
