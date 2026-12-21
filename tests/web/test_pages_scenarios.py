"""HTTP tests of the Scenarios pages (Req 11.7, 11.8, 11.9, 11.11, 16.1).

The default Cycle_Config has Power_Windows 06:00-10:00 and 20:00-22:00 every
day, so on the demo network the first pump slot starts at hour 6. An Outage
from hour 8 to hour 32 overlaps slots; one from hour 0 to hour 1 overlaps none.
"""

from __future__ import annotations

import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from fairflow.web.services import commit_cycle
from fairflow.web.store import Store


def _dump(store: Store) -> list[str]:
    conn = sqlite3.connect(store.db_path)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


@pytest.fixture
def committed(store: Store) -> Store:
    """The demo network (seed 42, 12 Farmers) with cycle C1 committed."""
    store.load_demo_network(42, 12)
    commit_cycle(store, "member")
    return store


def _section(html: str, element_id: str) -> str:
    return html.split(f'id="{element_id}"', 1)[1]


# --------------------------------------------------------------------------- chooser


def test_index_without_cycles_links_to_cycles(client: TestClient) -> None:
    response = client.get("/scenarios")
    assert response.status_code == 200
    assert 'id="no-cycles"' in response.text
    assert 'href="/cycles"' in response.text
    assert 'href="/scenarios" aria-current="page"' in response.text


def test_index_lists_cycles_with_scenario_links(client: TestClient, committed: Store) -> None:
    commit_cycle(committed, "member")
    html = client.get("/scenarios").text
    assert 'href="/cycles/C1/outage"' in html and 'href="/cycles/C1/shortage"' in html
    assert html.index('href="/cycles/C2/outage"') < html.index('href="/cycles/C1/outage"')


# --------------------------------------------------------------------------- outage


def test_outage_form_without_query(client: TestClient, committed: Store) -> None:
    response = client.get("/cycles/C1/outage")
    assert response.status_code == 200
    html = response.text
    assert 'name="start"' in html and 'name="end2"' in html
    assert "336 hours" in html  # 14-day cycle
    assert "06:00–10:00" in html
    assert 'id="outage-summary"' not in html
    assert 'href="/cycles/C1"' in html


def test_visitor_runs_outage(client: TestClient, committed: Store) -> None:
    before = _dump(committed)
    response = client.get("/cycles/C1/outage?start=8&end=32")
    assert response.status_code == 200
    html = response.text
    assert 'id="outage-summary"' in html
    assert 'id="revision">2<' in html
    assert 'id="slot-table"' in html
    assert '<g class="outages"><rect class="outage"' in html
    assert 'id="allocation-table"' in html
    assert 'id="metric-comparison"' in html and 'id="farmer-comparison"' in html
    assert len(re.findall(r'<tr id="compare-F\d+">', html)) == 12
    explanation = _section(html, "explanation")
    assert "Compared with the baseline" in explanation
    assert _dump(committed) == before


def test_two_outages_append_two_revisions(client: TestClient, committed: Store) -> None:
    before = _dump(committed)
    html = client.get("/cycles/C1/outage?start=8&end=32&start2=44&end2=46").text
    assert 'id="revision">3<' in html
    assert html.count('<rect class="outage"') == 2
    assert _dump(committed) == before


def test_outage_overlapping_no_slot(client: TestClient, committed: Store) -> None:
    before = _dump(committed)
    response = client.get("/cycles/C1/outage?start=0&end=1")
    assert response.status_code == 200
    assert "This outage overlaps no pump slot, so nothing changes." in response.text
    assert 'id="outage-summary"' not in response.text
    assert 'name="start"' in response.text and 'value="0"' in response.text
    assert _dump(committed) == before


@pytest.mark.parametrize(
    ("query", "field", "message"),
    [
        ("start=5&end=3", "end", "End must be after start."),
        ("start=abc&end=3", "start", "Enter a number."),
        ("start=-2&end=3", "start", "Enter 0 or more hours."),
        ("start=8&end=32&start2=10&end2=", "end2", "This field is required."),
    ],
)
def test_invalid_outage_is_422(
    client: TestClient, committed: Store, query: str, field: str, message: str
) -> None:
    before = _dump(committed)
    response = client.get(f"/cycles/C1/outage?{query}")
    assert response.status_code == 422
    html = response.text
    assert f'<p class="field-message" id="f-{field}-error">{message}</p>' in html
    raw_start = dict(p.split("=") for p in query.split("&"))["start"]
    assert f'name="start" type="text" value="{raw_start}"' in html
    assert 'id="outage-summary"' not in html
    assert _dump(committed) == before


def test_outage_farmer_selector_keeps_scenario(client: TestClient, committed: Store) -> None:
    html = client.get("/cycles/C1/outage?start=8&end=32&farmer=F05").text
    explanation = _section(html, "explanation")
    assert 'id="explanation-F05"' in explanation
    assert '<option value="F05" selected>' in explanation
    assert '<input type="hidden" name="start" value="8">' in explanation
    assert '<input type="hidden" name="end" value="32">' in explanation
    assert 'action="/cycles/C1/outage#explanation"' in explanation


# --------------------------------------------------------------------------- shortage


def test_shortage_form_without_query(client: TestClient, committed: Store) -> None:
    response = client.get("/cycles/C1/shortage")
    assert response.status_code == 200
    assert 'name="available_pct"' in response.text
    assert 'id="shortage-summary"' not in response.text


def test_visitor_runs_shortage(client: TestClient, committed: Store) -> None:
    before = _dump(committed)
    response = client.get("/cycles/C1/shortage?available_pct=30&extraction_pct=30")
    assert response.status_code == 200
    html = response.text
    assert 'id="shortage-summary"' in html
    assert 'id="reduced-available">6,300 m³' in html  # 9000 m³ cut by 30%
    assert 'id="reduced-extraction">5,250 m³' in html  # 7500 m³ cut by 30%
    assert "Essential shortfall</th>" in html
    assert "<svg" in html
    assert 'id="metric-comparison"' in html and 'id="farmer-comparison"' in html
    assert 'id="no-water"' not in html
    assert "Compared with the baseline" in _section(html, "explanation")
    assert _dump(committed) == before


def test_full_shortage_shows_no_water(client: TestClient, committed: Store) -> None:
    before = _dump(committed)
    html = client.get("/cycles/C1/shortage?available_pct=100&extraction_pct=100").text
    assert 'id="no-water"' in html
    assert 'id="reduced-capacity">0.0 m³' in html
    assert _dump(committed) == before


@pytest.mark.parametrize(
    ("query", "field", "message"),
    [
        ("available_pct=150&extraction_pct=0", "available_pct", "Enter a percentage from 0 to 100."),
        ("available_pct=0&extraction_pct=-1", "extraction_pct", "Enter a percentage from 0 to 100."),
        ("available_pct=abc&extraction_pct=", "available_pct", "Enter a number."),
    ],
)
def test_invalid_shortage_is_422(
    client: TestClient, committed: Store, query: str, field: str, message: str
) -> None:
    before = _dump(committed)
    response = client.get(f"/cycles/C1/shortage?{query}")
    assert response.status_code == 422
    html = response.text
    assert f'<p class="field-message" id="f-{field}-error">{message}</p>' in html
    raw = dict(p.split("=") for p in query.split("&"))[field]
    assert f'name="{field}" type="text" value="{raw}"' in html
    assert 'id="shortage-summary"' not in html
    assert _dump(committed) == before


def test_shortage_farmer_selector_keeps_scenario(client: TestClient, committed: Store) -> None:
    html = client.get("/cycles/C1/shortage?available_pct=30&extraction_pct=10&farmer=F07").text
    explanation = _section(html, "explanation")
    assert 'id="explanation-F07"' in explanation
    assert '<input type="hidden" name="available_pct" value="30">' in explanation
    assert '<input type="hidden" name="extraction_pct" value="10">' in explanation


# --------------------------------------------------------------------------- not found


@pytest.mark.parametrize("path", ["/cycles/C9/outage?start=8&end=32", "/cycles/C9/shortage", "/cycles/C9/outage"])
def test_unknown_cycle_is_404(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404
