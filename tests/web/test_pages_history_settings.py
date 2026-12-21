"""HTTP tests of the History and Settings pages (Req 11.10, 11.11, 13.4 to 13.6, 16.1, 16.2)."""

from __future__ import annotations

import math
import re

import pytest
from fastapi.testclient import TestClient

from fairflow.demand import compute_demands
from fairflow.web.app import _m3
from fairflow.web.forms import settings_form_values
from fairflow.web.services import commit_cycle
from fairflow.web.store import DEFAULT_DAILY_SETTINGS, Store
from web.helpers import csrf_from


def _table(html: str, table_id: str) -> str:
    match = re.search(rf'<table id="{table_id}">(.*?)</table>', html, re.S)
    assert match is not None, f"no table {table_id}"
    return match.group(1)


def _body_rows(table_html: str) -> int:
    body = re.search(r"<tbody>(.*?)</tbody>", table_html, re.S)
    assert body is not None
    return body.group(1).count("<tr>")


def _valid_form(**changes: str) -> dict[str, str]:
    data = settings_form_values(DEFAULT_DAILY_SETTINGS)
    data.update(changes)
    return data


def _post_settings(client: TestClient, data: dict[str, str]):
    token = csrf_from(client.get("/settings").text)
    return client.post("/settings", data={"csrf_token": token, **data}, follow_redirects=False)


# --------------------------------------------------------------------------- history


def test_history_empty_state(client: TestClient) -> None:
    response = client.get("/history")
    assert response.status_code == 200
    assert 'id="history-empty"' in response.text
    assert "No allocation cycles have been committed yet" in response.text
    assert 'aria-current="page">History' in response.text
    assert 'id="records-table"' not in response.text


@pytest.fixture
def two_cycles(store: Store) -> Store:
    store.load_demo_network(42, 12)
    commit_cycle(store, "member")
    commit_cycle(store, "member")
    return store


def test_history_after_two_commits_shows_records_and_scores(client: TestClient, two_cycles: Store) -> None:
    response = client.get("/history")
    assert response.status_code == 200
    html = response.text
    assert 'id="history-empty"' not in html
    assert _body_rows(_table(html, "records-table")) == 24
    assert "Showing 24 of 24 records." in html
    assert _body_rows(_table(html, "scores-table")) == 12
    assert "<svg" in html
    assert "This page considers 2 cycles: C1, C2." in html
    # Newest cycle first.
    assert html.index('href="/cycles/C2"') < html.index('href="/cycles/C1"')
    # Scores in the table equal the ledger's scores.
    farmers = two_cycles.list_farmers()
    scores = two_cycles.ledger().under_service_scores([f.farmer_id for f in farmers])
    scores_table = _table(html, "scores-table")
    for farmer in farmers:
        assert farmer.name in scores_table
        assert f"{scores[farmer.farmer_id]:,.3f}" in scores_table


def test_history_filters(client: TestClient, two_cycles: Store) -> None:
    first = two_cycles.list_farmers()[0].farmer_id

    by_cycle = client.get("/history", params={"cycle": "C1"}).text
    table = _table(by_cycle, "records-table")
    assert _body_rows(table) == 12
    assert 'href="/cycles/C2"' not in table
    assert '<option value="C1" selected>' in by_cycle

    by_farmer = client.get("/history", params={"farmer": first}).text
    assert _body_rows(_table(by_farmer, "records-table")) == 2

    both = client.get("/history", params={"cycle": "C2", "farmer": first}).text
    assert _body_rows(_table(both, "records-table")) == 1
    assert "Showing 1 of 24 records." in both

    none = client.get("/history", params={"cycle": "C99"}).text
    assert 'id="records-none"' in none


def test_history_marks_deleted_farmers(client: TestClient, two_cycles: Store) -> None:
    first = two_cycles.list_farmers()[0].farmer_id
    two_cycles.delete_farmer(first)
    html = client.get("/history").text
    assert _body_rows(_table(html, "records-table")) == 24
    assert _body_rows(_table(html, "scores-table")) == 11
    assert f"{first} <span class=\"muted\">(deleted)</span>" in html


# --------------------------------------------------------------------------- settings: viewing


def test_settings_visitor_sees_read_only_values(client: TestClient) -> None:
    response = client.get("/settings")
    assert response.status_code == 200
    html = response.text
    assert 'aria-current="page">Settings' in html
    assert 'action="/settings"' not in html
    assert 'name="csrf_token"' not in html
    assert "Save settings" not in html
    assert 'id="stored-settings"' in html
    assert "14 days" in html
    assert "06:00 to 10:00" in html
    assert "Sign in</a> as a water committee member" in html
    assert 'id="derived-capacity"' in html


def test_settings_member_sees_editable_form_with_current_values(member_client: TestClient) -> None:
    html = member_client.get("/settings").text
    assert '<form method="post" action="/settings"' in html
    assert 'name="csrf_token"' in html
    assert "Save settings" in html
    values = settings_form_values(DEFAULT_DAILY_SETTINGS)
    for name, value in values.items():
        assert f'name="{name}" type="text" value="{value}"' in html


# --------------------------------------------------------------------------- settings: saving


def test_visitor_post_redirects_to_login_and_keeps_config(client: TestClient, store: Store) -> None:
    before = store.get_daily_settings()
    token = csrf_from(client.get("/login").text)
    response = client.post(
        "/settings",
        data={"csrf_token": token, **_valid_form(cycle_days="7")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=%2Fsettings"
    assert store.get_daily_settings() == before


def test_post_without_csrf_is_rejected(member_client: TestClient, store: Store) -> None:
    before = store.get_daily_settings()
    response = member_client.post("/settings", data=_valid_form(cycle_days="7"), follow_redirects=False)
    assert response.status_code == 403
    wrong = member_client.post(
        "/settings", data={"csrf_token": "wrong", **_valid_form(cycle_days="7")}, follow_redirects=False
    )
    assert wrong.status_code == 403
    assert store.get_daily_settings() == before


def test_member_valid_save_updates_config_and_demands(member_client: TestClient, store: Store) -> None:
    store.load_demo_network(42, 12)
    old_demand = math.fsum(d.demand for d in compute_demands(store.list_farmers(), store.get_config()).values())

    data = _valid_form(
        cycle_days="7",
        et0_mm_per_day="4.5",
        available_water="5000",
        extraction_limit="4000",
        pump_rate_m3_per_h="60",
        window1_start="05:30",
        window1_end="09:00",
        window2_start="18:00",
        window2_end="24:00",
    )
    response = _post_settings(member_client, data)
    assert response.status_code == 303
    assert response.headers["location"] == "/settings"

    daily = store.get_daily_settings()
    assert daily.cycle_days == 7
    assert daily.et0_mm_per_day == 4.5
    assert daily.available_water == 5000
    assert daily.extraction_limit == 4000
    assert daily.pump_rate_m3_per_h == 60
    assert daily.daily_windows == ((330, 540), (1080, 1440))

    cfg = store.get_config()
    assert len(cfg.windows) == 14  # two windows on each of 7 days
    assert cfg.windows[2].start == 1440 + 330
    assert cfg.windows[-1].end == 7 * 1440

    page = member_client.get("/settings").text
    assert "Settings saved." in page
    assert 'name="cycle_days" type="text" value="7"' in page
    new_demand = math.fsum(d.demand for d in compute_demands(store.list_farmers(), cfg).values())
    assert new_demand != old_demand
    assert f'id="derived-demand">{_m3(new_demand)}' in page
    # Delivery capacity: 60 m³/h x 9.5 h/day x 7 days = 3990 m³, the binding limit.
    assert f'id="derived-delivery">{_m3(3990)}' in page
    assert f'id="derived-capacity">{_m3(3990)} (limited by delivery capacity)' in page


INVALID_CASES = [
    ("available_water", {"available_water": "-5"}, "-5"),
    ("extraction_limit", {"extraction_limit": "-1"}, "-1"),
    ("pump_rate_m3_per_h", {"pump_rate_m3_per_h": "-2"}, "-2"),
    ("cycle_days", {"cycle_days": "0"}, "0"),
    ("et0_mm_per_day", {"et0_mm_per_day": "abc"}, "abc"),
    ("window1_start", {"window1_start": "6:3x"}, "6:3x"),
    ("window2_end", {"window2_start": "20:00", "window2_end": ""}, "20:00"),
    ("windows", {"window1_start": "06:00", "window1_end": "10:00", "window2_start": "09:00", "window2_end": "12:00"}, "09:00"),
    ("window1_end", {"window1_start": "10:00", "window1_end": "06:00"}, "06:00"),
]


@pytest.mark.parametrize(("error_field", "changes", "shown_value"), INVALID_CASES, ids=[c[0] for c in INVALID_CASES])
def test_invalid_setting_keeps_stored_config(
    member_client: TestClient, store: Store, error_field: str, changes: dict[str, str], shown_value: str
) -> None:
    before = store.get_daily_settings()
    response = _post_settings(member_client, _valid_form(**changes))
    assert response.status_code == 422
    html = response.text
    assert f'id="f-{error_field}-error"' in html
    assert "The settings were not saved." in html
    # The submitted values are shown again.
    assert f'value="{shown_value}"' in html
    for name, value in changes.items():
        assert f'name="{name}" type="text" value="{value}"' in html
    assert store.get_daily_settings() == before


def test_field_error_is_next_to_its_input(member_client: TestClient) -> None:
    html = _post_settings(member_client, _valid_form(available_water="-5")).text
    field = re.search(r'<div class="field has-error">(.*?)</div>', html, re.S)
    assert field is not None
    assert 'name="available_water"' in field.group(1)
    assert 'aria-invalid="true"' in field.group(1)
    assert 'id="f-available_water-error"' in field.group(1)
