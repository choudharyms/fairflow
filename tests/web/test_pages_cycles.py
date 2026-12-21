"""HTTP tests of the Cycles pages (Req 11.5, 11.6, 14.11, 15.6, 16.2)."""

from __future__ import annotations

import json
import re
import sqlite3

from fastapi.testclient import TestClient

from fairflow.web.store import Store
from web.helpers import csrf_from


def _run_cycle(client: TestClient):
    token = csrf_from(client.get("/cycles").text)
    return client.post("/cycles", data={"csrf_token": token}, follow_redirects=False)


def _allocation_rows(html: str) -> list[str]:
    table = html.split('id="allocation-table"', 1)[1].split("</table>", 1)[0]
    return re.findall(r'<tr id="farmer-(F\d+)">', table)


def test_empty_list(client: TestClient) -> None:
    response = client.get("/cycles")
    assert response.status_code == 200
    assert "No cycles have been committed yet." in response.text
    assert 'action="/cycles"' not in response.text  # no Run cycle form for Visitors
    assert "Sign in" in response.text


def test_visitor_cannot_run_cycle(client: TestClient, store: Store) -> None:
    store.load_demo_network(42, 12)
    token = csrf_from(client.get("/login").text)
    response = client.post("/cycles", data={"csrf_token": token}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=%2Fcycles"
    assert store.list_cycles() == []


def test_missing_csrf_is_forbidden(member_client: TestClient, store: Store) -> None:
    store.load_demo_network(42, 12)
    response = member_client.post("/cycles", data={}, follow_redirects=False)
    assert response.status_code == 403
    assert store.list_cycles() == []


def test_run_without_farmers_shows_error(member_client: TestClient, store: Store) -> None:
    response = _run_cycle(member_client)
    assert response.status_code == 422
    assert "add farmers before running an allocation cycle" in response.text
    assert store.list_cycles() == []


def test_run_and_view_cycle(member_client: TestClient, store: Store) -> None:
    farmers = store.load_demo_network(42, 12)
    response = _run_cycle(member_client)
    assert response.status_code == 303
    assert response.headers["location"] == "/cycles/C1"
    assert [c.cycle_id for c in store.list_cycles()] == ["C1"]

    page = member_client.get("/cycles/C1")
    assert page.status_code == 200
    html = page.text
    assert "Cycle C1 committed." in html
    assert html.count("<svg") >= 2  # allocation chart and timeline
    assert sorted(_allocation_rows(html)) == sorted(f.farmer_id for f in farmers)
    assert 'id="binding-constraint">Extraction_Limit<' in html
    assert 'id="slot-table"' in html
    assert re.search(r"<td>Day \d+ \d\d:\d\d</td>", html)
    explanation = html.split('id="explanation"', 1)[1]
    assert "demand" in explanation
    assert f'href="/farmers/{farmers[0].farmer_id}"' in html
    assert 'href="/cycles/C1/outage"' in html and 'href="/cycles/C1/shortage"' in html


def test_second_run_is_listed_first(member_client: TestClient, store: Store) -> None:
    store.load_demo_network(42, 12)
    assert _run_cycle(member_client).headers["location"] == "/cycles/C1"
    assert _run_cycle(member_client).headers["location"] == "/cycles/C2"
    html = member_client.get("/cycles").text
    assert html.index('href="/cycles/C2"') < html.index('href="/cycles/C1"')
    assert [c.cycle_id for c in store.list_cycles()] == ["C1", "C2"]


def test_visitor_can_view_cycle(member_client: TestClient, client: TestClient, store: Store) -> None:
    store.load_demo_network(42, 12)
    _run_cycle(member_client)
    response = client.get("/cycles/C1")
    assert response.status_code == 200
    assert 'id="allocation-table"' in response.text
    assert client.get("/cycles").text.count('href="/cycles/C1"') == 1


def test_explanation_selector(member_client: TestClient, store: Store) -> None:
    store.load_demo_network(42, 12)
    _run_cycle(member_client)
    html = member_client.get("/cycles/C1?farmer=F05").text
    assert 'id="explanation-F05"' in html
    assert "Farmer F05 has a water demand" in html
    assert '<option value="F05" selected>' in html
    # an unknown farmer falls back to the first one
    html = member_client.get("/cycles/C1?farmer=F99").text
    assert 'id="explanation-F01"' in html


def test_deleted_farmer_keeps_snapshot_name(member_client: TestClient, store: Store) -> None:
    farmers = store.load_demo_network(42, 12)
    _run_cycle(member_client)
    gone = farmers[2]
    store.delete_farmer(gone.farmer_id)
    html = member_client.get("/cycles/C1").text
    assert gone.name in html
    assert f'href="/farmers/{gone.farmer_id}"' not in html
    assert gone.farmer_id in _allocation_rows(html)


def test_unknown_cycle_is_404(client: TestClient) -> None:
    assert client.get("/cycles/C9").status_code == 404


def test_inconsistent_cycle_shows_error_without_numbers(
    member_client: TestClient, store: Store
) -> None:
    store.load_demo_network(42, 12)
    _run_cycle(member_client)
    conn = sqlite3.connect(store.db_path)
    try:
        (text,) = conn.execute("SELECT config_json FROM cycles WHERE cycle_id = 'C1'").fetchone()
        data = json.loads(text)
        data["extraction_limit"] = data["extraction_limit"] / 2
        with conn:
            conn.execute("UPDATE cycles SET config_json = ? WHERE cycle_id = 'C1'", (json.dumps(data),))
    finally:
        conn.close()
    response = member_client.get("/cycles/C1")
    assert response.status_code == 409
    assert "stored cycle does not match its snapshot" in response.text
    assert "m³" not in response.text
    assert "<svg" not in response.text
