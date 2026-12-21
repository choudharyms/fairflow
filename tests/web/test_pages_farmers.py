"""HTTP tests for the Farmers pages and actions.

Validates Requirements 11.3, 11.4, 11.11, 11.12, 14.1 to 14.5, 14.8 to 14.10,
16.2, 16.3, 16.9.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from markupsafe import escape

from fairflow.demand import compute_demands
from fairflow.web import services
from fairflow.web.store import Store
from fairflow.web.types import FarmerFields
from web.helpers import csrf_from

VALID = {
    "name": "Asha",
    "area_ha": "1.5",
    "crop": "wheat",
    "stage": "initial",
    "soil_moisture": "0.3",
    "position": "0.5",
    "conveyance_efficiency": "0.9",
}
FIELDS = FarmerFields(
    name="Ravi",
    area_ha=2.0,
    crop="maize",
    stage="initial",
    soil_moisture=0.2,
    position=0.8,
    conveyance_efficiency=0.8,
)


def dump(store: Store) -> str:
    """Every table of the Data_Store as SQL text, to check that nothing changed."""
    with closing(sqlite3.connect(store.db_path)) as conn:
        return "\n".join(conn.iterdump())


def token(client: TestClient, path: str = "/farmers") -> str:
    return csrf_from(client.get(path).text)


def field_error(html: str, name: str) -> str:
    match = re.search(rf'<p class="field-message" id="f-{name}-error">(.*?)</p>', html, re.S)
    assert match is not None, f"no message next to {name}"
    return match.group(1)


def login_location(path: str) -> str:
    return "/login?next=" + quote(path, safe="")


# --------------------------------------------------------------------------- list


def test_farmers_table_shows_columns_and_demand(client: TestClient, store: Store, app: FastAPI) -> None:
    farmer = store.add_farmer(FIELDS)
    demand = compute_demands([farmer], store.get_config())[farmer.farmer_id].demand
    m3 = app.state.templates.env.filters["m3"]

    response = client.get("/farmers")
    assert response.status_code == 200
    html = response.text
    for header in ("Name", "Land area (ha)", "Crop", "Growth stage", "Position", "Water_Demand"):
        assert f">{header}</th>" in html
    assert f'<a href="/farmers/{farmer.farmer_id}">Ravi</a>' in html
    assert ">Maize<" in html and ">Initial<" in html
    assert m3(demand) in html
    assert 'href="/farmers/new"' not in html  # Visitors get no Add button


def test_empty_list_shows_demo_form_to_members_only(client: TestClient, member_client: TestClient) -> None:
    visitor = client.get("/farmers").text
    assert 'action="/farmers/demo"' not in visitor
    assert "Sign in</a> as a committee member" in visitor

    member = member_client.get("/farmers").text
    assert 'action="/farmers/demo"' in member
    assert 'name="seed"' in member and 'name="count"' in member
    assert 'href="/farmers/new"' in member


# --------------------------------------------------------------------------- access control


@pytest.mark.parametrize("path", ["/farmers/new", "/farmers/F01/edit", "/farmers/F01/delete"])
def test_visitor_get_member_pages_redirects_to_login(client: TestClient, store: Store, path: str) -> None:
    store.add_farmer(FIELDS)
    response = client.get(path, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == login_location(path)


@pytest.mark.parametrize(
    "path",
    ["/farmers", "/farmers/demo", "/farmers/F01", "/farmers/F01/advance-stage", "/farmers/F01/delete"],
)
def test_visitor_post_redirects_to_login_and_changes_nothing(
    client: TestClient, store: Store, path: str
) -> None:
    store.add_farmer(FIELDS)
    before = dump(store)
    # The anti-forgery check runs first, so the Visitor sends its own valid token.
    data = {**VALID, "seed": "1", "count": "10", "csrf_token": token(client, "/login")}
    response = client.post(path, data=data, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == login_location(path)
    assert dump(store) == before


@pytest.mark.parametrize(
    "path",
    ["/farmers", "/farmers/demo", "/farmers/F01", "/farmers/F01/advance-stage", "/farmers/F01/delete"],
)
def test_visitor_post_without_csrf_is_refused(client: TestClient, store: Store, path: str) -> None:
    store.add_farmer(FIELDS)
    before = dump(store)
    response = client.post(path, data={**VALID, "seed": "1", "count": "10"}, follow_redirects=False)
    assert response.status_code == 403
    assert dump(store) == before


@pytest.mark.parametrize(
    "path",
    ["/farmers", "/farmers/demo", "/farmers/F01", "/farmers/F01/advance-stage", "/farmers/F01/delete"],
)
@pytest.mark.parametrize("csrf", [None, "forged"])
def test_member_post_without_valid_csrf_is_refused(
    member_client: TestClient, store: Store, path: str, csrf: str | None
) -> None:
    store.add_farmer(FIELDS)
    before = dump(store)
    data = {**VALID, "seed": "1", "count": "10"}
    if csrf is not None:
        data["csrf_token"] = csrf
    response = member_client.post(path, data=data, follow_redirects=False)
    assert response.status_code == 403
    assert dump(store) == before


# --------------------------------------------------------------------------- 404


@pytest.mark.parametrize("path", ["/farmers/F99", "/farmers/F99/edit", "/farmers/F99/delete"])
def test_unknown_farmer_get_is_404(member_client: TestClient, path: str) -> None:
    response = member_client.get(path)
    assert response.status_code == 404
    assert "Page not found" in response.text


def test_unknown_farmer_detail_is_404_for_visitors(client: TestClient) -> None:
    assert client.get("/farmers/F99").status_code == 404


@pytest.mark.parametrize("path", ["/farmers/F99", "/farmers/F99/advance-stage", "/farmers/F99/delete"])
def test_unknown_farmer_post_is_404(member_client: TestClient, store: Store, path: str) -> None:
    before = dump(store)
    response = member_client.post(
        path, data={**VALID, "csrf_token": token(member_client)}, follow_redirects=False
    )
    assert response.status_code == 404
    assert dump(store) == before


# --------------------------------------------------------------------------- add


def test_add_form_has_catalogue_selects(member_client: TestClient) -> None:
    html = member_client.get("/farmers/new").text
    assert 'action="/farmers"' in html
    assert '<select id="f-crop" name="crop"' in html
    assert '<option value="chickpea">Chickpea</option>' in html
    assert '<option value="mid_season">Mid-season</option>' in html
    assert re.search(r'<input id="f-area_ha" name="area_ha" type="number"[^>]*step="any"', html)


def test_member_adds_farmer(member_client: TestClient, store: Store) -> None:
    store.add_farmer(FIELDS)  # F01
    response = member_client.post(
        "/farmers", data={**VALID, "csrf_token": token(member_client)}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/farmers"
    page = member_client.get("/farmers").text
    assert "Added Asha as F02." in page
    assert '<a href="/farmers/F02">Asha</a>' in page
    stored = store.get_farmer("F02")
    assert stored is not None
    assert (stored.name, stored.area_ha, stored.crop, stored.stage) == ("Asha", 1.5, "wheat", "initial")
    assert (stored.soil_moisture, stored.position, stored.conveyance_efficiency) == (0.3, 0.5, 0.9)


INVALID = [
    ("name", "", "This field is required."),
    ("area_ha", "0", "Land area must be greater than 0"),
    ("area_ha", "abc", "Enter a number."),
    ("soil_moisture", "1.5", "Soil moisture must be from 0 to 1"),
    ("position", "-0.1", "Position must be from 0 to 1"),
    ("conveyance_efficiency", "0", "Conveyance efficiency must be greater than 0"),
    ("crop", "rice", "Unknown crop"),
    ("stage", "flowering", "Unknown growth stage"),
]


@pytest.mark.parametrize(("name", "value", "message"), INVALID)
def test_add_invalid_field_rerenders_with_message(
    member_client: TestClient, store: Store, name: str, value: str, message: str
) -> None:
    before = dump(store)
    data = {**VALID, name: value, "csrf_token": token(member_client)}
    response = member_client.post("/farmers", data=data, follow_redirects=False)
    assert response.status_code == 422
    assert message in field_error(response.text, name)
    assert 'aria-invalid="true"' in response.text
    if name not in ("crop", "stage"):
        assert re.search(rf'<input id="f-{name}"[^>]*value="{re.escape(value)}"', response.text)
    other = "position" if name != "position" else "area_ha"
    assert re.search(rf'<input id="f-{other}"[^>]*value="{re.escape(VALID[other])}"', response.text)
    assert dump(store) == before


# --------------------------------------------------------------------------- edit


def test_edit_form_prefills_values(member_client: TestClient, store: Store) -> None:
    store.add_farmer(FIELDS)
    html = member_client.get("/farmers/F01/edit").text
    assert 'action="/farmers/F01"' in html
    assert re.search(r'<input id="f-name"[^>]*value="Ravi"', html)
    assert re.search(r'<input id="f-area_ha"[^>]*value="2"', html)
    assert '<option value="maize" selected>' in html


def test_member_edits_farmer(member_client: TestClient, store: Store) -> None:
    store.add_farmer(FIELDS)
    response = member_client.post(
        "/farmers/F01", data={**VALID, "csrf_token": token(member_client)}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/farmers/F01"
    stored = store.get_farmer("F01")
    assert stored is not None
    assert stored.farmer_id == "F01"
    assert (stored.name, stored.crop, stored.position) == ("Asha", "wheat", 0.5)
    assert "Saved Asha (F01)." in member_client.get("/farmers/F01").text
    assert [f.farmer_id for f in store.list_farmers()] == ["F01"]


def test_edit_invalid_field_keeps_farmer(member_client: TestClient, store: Store) -> None:
    store.add_farmer(FIELDS)
    before = dump(store)
    data = {**VALID, "position": "2", "csrf_token": token(member_client)}
    response = member_client.post("/farmers/F01", data=data, follow_redirects=False)
    assert response.status_code == 422
    assert "Position must be from 0 to 1" in field_error(response.text, "position")
    assert re.search(r'<input id="f-position"[^>]*value="2"', response.text)
    assert re.search(r'<input id="f-name"[^>]*value="Asha"', response.text)
    assert dump(store) == before


# --------------------------------------------------------------------------- detail


def test_detail_before_any_cycle(client: TestClient, store: Store, app: FastAPI) -> None:
    farmer = store.add_farmer(FIELDS)
    demand = compute_demands([farmer], store.get_config())[farmer.farmer_id]
    m3 = app.state.templates.env.filters["m3"]
    html = client.get("/farmers/F01").text
    assert "Ravi" in html and "Maize" in html
    assert m3(demand.demand) in html and m3(demand.essential) in html
    assert "Under_Service_Score" in html
    assert "No committed cycle includes this Farmer yet." in html
    assert "No ledger records yet." in html
    assert "/advance-stage" not in html  # Visitors get no member buttons


def test_detail_after_cycle_shows_records_and_explanation(
    member_client: TestClient, store: Store
) -> None:
    store.load_demo_network(42, 12)
    services.commit_cycle(store, "member")
    _, explanations = services.cycle_explanations(store, "C1")
    html = member_client.get("/farmers/F01").text
    assert str(escape(explanations["F01"].text)) in html
    assert '<a href="/cycles/C1">C1</a>' in html
    assert "<td>C1</td>" in html
    for action in ("/farmers/F01/edit", "/farmers/F01/delete"):
        assert f'href="{action}"' in html


# --------------------------------------------------------------------------- advance stage


def test_advance_stage(member_client: TestClient, store: Store) -> None:
    store.add_farmer(FIELDS)
    response = member_client.post(
        "/farmers/F01/advance-stage",
        data={"csrf_token": token(member_client)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/farmers/F01"
    stored = store.get_farmer("F01")
    assert stored is not None
    assert stored.stage == "development"
    assert FarmerFields(**{**FIELDS.__dict__, "stage": "development"}) == FarmerFields(
        stored.name, stored.area_ha, stored.crop, stored.stage,
        stored.soil_moisture, stored.position, stored.conveyance_efficiency,
    )
    assert "advanced to the Development stage" in member_client.get("/farmers/F01").text


def test_advance_stage_at_final_stage_is_refused(member_client: TestClient, store: Store) -> None:
    store.add_farmer(FarmerFields(**{**FIELDS.__dict__, "stage": "late"}))
    page = member_client.get("/farmers/F01").text
    assert "/farmers/F01/advance-stage" not in page
    before = dump(store)
    response = member_client.post(
        "/farmers/F01/advance-stage", data={"csrf_token": csrf_from(page)}, follow_redirects=False
    )
    assert response.status_code == 303
    assert dump(store) == before
    after = member_client.get("/farmers/F01").text
    assert "already at the final stage" in after
    assert 'class="flash flash-error"' in after


# --------------------------------------------------------------------------- delete


def test_delete_confirmation_then_delete(member_client: TestClient, store: Store) -> None:
    store.load_demo_network(42, 12)
    services.commit_cycle(store, "member")
    records_before = store.ledger().records()
    snapshot_before = store.get_cycle("C1")

    confirm = member_client.get("/farmers/F03/delete")
    assert confirm.status_code == 200
    assert "Delete Farmer 03 (F03)?" in confirm.text
    assert store.get_farmer("F03") is not None  # nothing deleted yet

    response = member_client.post(
        "/farmers/F03/delete", data={"csrf_token": csrf_from(confirm.text)}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/farmers"
    assert store.get_farmer("F03") is None
    page = member_client.get("/farmers").text
    assert "Deleted Farmer 03 (F03)." in page
    assert 'href="/farmers/F03"' not in page
    assert member_client.get("/farmers/F03").status_code == 404
    assert store.ledger().records() == records_before
    assert store.get_cycle("C1") == snapshot_before

    added = member_client.post(
        "/farmers", data={**VALID, "csrf_token": token(member_client)}, follow_redirects=False
    )
    assert added.status_code == 303
    assert [f.farmer_id for f in store.list_farmers()][-1] == "F13"
    assert store.get_farmer("F03") is None


# --------------------------------------------------------------------------- demo network


def test_load_demo_network(member_client: TestClient, store: Store) -> None:
    response = member_client.post(
        "/farmers/demo",
        data={"seed": "42", "count": "12", "csrf_token": token(member_client)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/farmers"
    assert len(store.list_farmers()) == 12
    page = member_client.get("/farmers").text
    assert "Loaded a simulated network of 12 Farmers from seed 42." in page
    assert 'action="/farmers/demo"' not in page


def test_load_demo_network_rejected_when_farmers_stored(member_client: TestClient, store: Store) -> None:
    store.add_farmer(FIELDS)
    before = dump(store)
    response = member_client.post(
        "/farmers/demo",
        data={"seed": "42", "count": "12", "csrf_token": token(member_client)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert dump(store) == before
    page = member_client.get("/farmers").text
    assert "only be loaded when no Farmers are stored" in page


@pytest.mark.parametrize(
    ("data", "name", "message"),
    [
        ({"seed": "42", "count": "5"}, "count", "10"),
        ({"seed": "42", "count": "abc"}, "count", "Enter a whole number."),
        ({"seed": "42", "count": "500"}, "count", "at most 100"),
        ({"seed": "", "count": "12"}, "seed", "This field is required."),
    ],
)
def test_load_demo_network_invalid_values(
    member_client: TestClient, store: Store, data: dict[str, str], name: str, message: str
) -> None:
    before = dump(store)
    response = member_client.post(
        "/farmers/demo", data={**data, "csrf_token": token(member_client)}, follow_redirects=False
    )
    assert response.status_code == 422
    assert message in field_error(response.text, name)
    assert re.search(rf'<input id="f-{name}"[^>]*value="{re.escape(data[name])}"', response.text)
    assert dump(store) == before
