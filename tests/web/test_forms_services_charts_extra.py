"""Example and integration tests for Web_App forms, services, and charts.

Covers the cases of task 19.5 with clearly named tests and checks that the
parsers' output feeds the Store and the services the way the routes use them
(Req 11.7, 11.8, 11.11, 14.7, 14.11, 15.7).
"""

from __future__ import annotations

import dataclasses
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from fairflow.errors import ValidationError
from fairflow.models import EPS
from fairflow.web.charts import allocation_chart, score_chart, timeline_chart
from fairflow.web.forms import (
    NOT_A_NUMBER,
    farmer_form_values,
    parse_farmer_form,
    parse_outage_query,
    parse_settings_form,
    parse_shortage_query,
    settings_form_values,
)
from fairflow.web.services import commit_cycle, rebuild_cycle, run_outage, run_shortage
from fairflow.web.store import Store

SVG_NS = "{http://www.w3.org/2000/svg}"
NASTY_NAME = '<script>alert("x")</script> & Co'

FARMER_FORM = {
    "name": "Asha",
    "area_ha": "1.5",
    "crop": "wheat",
    "stage": "mid_season",
    "soil_moisture": "0.3",
    "position": "0.8",
    "conveyance_efficiency": "0.75",
}

SETTINGS_FORM = {
    "cycle_days": "10",
    "et0_mm_per_day": "5.5",
    "available_water": "8000",
    "extraction_limit": "6000",
    "pump_rate_m3_per_h": "80",
    "window1_start": "20:00",
    "window1_end": "24:00",
    "window2_start": "05:30",
    "window2_end": "09:00",
}


def dump(path: Path) -> dict[str, list[tuple]]:
    """Every row of every table, for before/after comparisons."""
    conn = sqlite3.connect(path)
    try:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return {t: sorted(conn.execute(f"SELECT * FROM {t}").fetchall(), key=repr) for t in tables}
    finally:
        conn.close()


@pytest.fixture
def empty_store(tmp_path: Path) -> Store:
    return Store(tmp_path / "extra.db")


@pytest.fixture
def store(empty_store: Store) -> Store:
    empty_store.load_demo_network(seed=7, count=10)
    return empty_store


@pytest.fixture
def committed(store: Store) -> Store:
    """A store with two committed cycles, so C2 has history behind it."""
    commit_cycle(store, "asha")
    commit_cycle(store, "asha")
    return store


def _names(store: Store) -> dict[str, str]:
    return {f.farmer_id: f.name for f in store.list_farmers()}


def _rects(root: ET.Element, cls: str) -> list[ET.Element]:
    return [r for r in root.iter(f"{SVG_NS}rect") if r.get("class") == cls]


# --------------------------------------------------------------------------- forms: non-numeric values (Req 11.11)


@pytest.mark.parametrize("field", ["area_ha", "soil_moisture", "position", "conveyance_efficiency"])
def test_farmer_form_rejects_non_numeric_value(field: str) -> None:
    result = parse_farmer_form({**FARMER_FORM, field: "ten"})
    assert result.value is None
    assert result.errors == {field: NOT_A_NUMBER}
    assert result.raw[field] == "ten"


@pytest.mark.parametrize(
    "field", ["cycle_days", "et0_mm_per_day", "available_water", "extraction_limit", "pump_rate_m3_per_h"]
)
def test_settings_form_rejects_non_numeric_value(field: str) -> None:
    result = parse_settings_form({**SETTINGS_FORM, field: "lots"})
    assert result.value is None
    assert result.errors == {field: NOT_A_NUMBER}
    assert result.raw[field] == "lots"


@pytest.mark.parametrize("field", ["start", "end", "start2", "end2"])
def test_outage_query_rejects_non_numeric_value(field: str) -> None:
    params = {"start": "1", "end": "2", "start2": "3", "end2": "4", field: "noon"}
    result = parse_outage_query(params)
    assert result.submitted and result.value is None
    assert result.errors == {field: NOT_A_NUMBER}
    assert result.raw[field] == "noon"


@pytest.mark.parametrize("field", ["available_pct", "extraction_pct"])
def test_shortage_query_rejects_non_numeric_value(field: str) -> None:
    result = parse_shortage_query({"available_pct": "5", "extraction_pct": "5", field: "half"})
    assert result.value is None
    assert result.errors == {field: NOT_A_NUMBER}


# --------------------------------------------------------------------------- forms: out-of-range values (Req 11.11)


@pytest.mark.parametrize(
    ("field", "value"),
    [("area_ha", "-2"), ("soil_moisture", "1.5"), ("position", "2"), ("conveyance_efficiency", "0")],
)
def test_out_of_range_farmer_value_matches_store_rejection(empty_store: Store, field: str, value: str) -> None:
    """The form reports the same field the Store rejects, and the Store writes nothing."""
    result = parse_farmer_form({**FARMER_FORM, field: value})
    assert list(result.errors) == [field]

    valid = parse_farmer_form(FARMER_FORM).value
    assert valid is not None
    before = dump(empty_store.db_path)
    with pytest.raises(ValidationError) as info:
        empty_store.add_farmer(dataclasses.replace(valid, **{field: float(value)}))
    assert info.value.field == field
    assert dump(empty_store.db_path) == before


@pytest.mark.parametrize(("field", "value"), [("cycle_days", "-1"), ("pump_rate_m3_per_h", "-5")])
def test_out_of_range_settings_value_matches_store_rejection(empty_store: Store, field: str, value: str) -> None:
    result = parse_settings_form({**SETTINGS_FORM, field: value})
    assert list(result.errors) == [field]

    valid = parse_settings_form(SETTINGS_FORM).value
    assert valid is not None
    before = dump(empty_store.db_path)
    with pytest.raises(ValidationError) as info:
        empty_store.save_config(dataclasses.replace(valid, **{field: float(value)}))
    assert info.value.field == field
    assert dump(empty_store.db_path) == before


@pytest.mark.parametrize(("field", "value"), [("available_pct", "101"), ("extraction_pct", "-0.1")])
def test_shortage_query_rejects_out_of_range_percentage(field: str, value: str) -> None:
    result = parse_shortage_query({"available_pct": "5", "extraction_pct": "5", field: value})
    assert result.value is None
    assert list(result.errors) == [field]


# --------------------------------------------------------------------------- forms -> store


def test_parsed_farmer_form_is_stored_and_prefills_edit_form(empty_store: Store) -> None:
    fields = parse_farmer_form(FARMER_FORM).value
    assert fields is not None
    farmer = empty_store.add_farmer(fields)
    assert farmer.farmer_id == "F01"
    assert empty_store.get_farmer("F01") == farmer
    assert parse_farmer_form(farmer_form_values(farmer)).value == fields


def test_parsed_settings_round_trip_through_store(empty_store: Store) -> None:
    daily = parse_settings_form(SETTINGS_FORM).value
    assert daily is not None
    empty_store.save_config(daily)
    stored = empty_store.get_daily_settings()
    assert stored == daily
    values = settings_form_values(stored)
    assert values["window1_start"] == "05:30" and values["window2_end"] == "24:00"
    assert parse_settings_form(values).value == daily
    assert empty_store.get_config().cycle_days == 10.0


# --------------------------------------------------------------------------- services: commit and rebuild


def test_commit_after_every_farmer_deleted_is_rejected(store: Store) -> None:
    commit_cycle(store, "asha")
    for farmer in store.list_farmers():
        store.delete_farmer(farmer.farmer_id)
    before = dump(store.db_path)
    with pytest.raises(ValidationError) as info:
        commit_cycle(store, "asha")
    assert info.value.field == "farmers"
    assert [c.cycle_id for c in store.list_cycles()] == ["C1"]
    assert dump(store.db_path) == before


def test_rebuild_after_form_edit_keeps_old_cycle_and_next_cycle_uses_edit(store: Store) -> None:
    c1 = rebuild_cycle(store, commit_cycle(store, "asha").cycle_id)
    stored_c1 = {r.farmer_id: r.allocated for r in store.ledger_records("C1")}

    farmer = store.list_farmers()[0]
    edited = parse_farmer_form({**farmer_form_values(farmer), "area_ha": format(farmer.area_ha * 2), "stage": "late"})
    assert edited.ok and edited.value is not None
    store.update_farmer(dataclasses.replace(farmer, **dataclasses.asdict(edited.value)))

    again = rebuild_cycle(store, "C1")
    assert again.totals() == c1.totals()
    assert again.schedule == c1.schedule
    for fid, allocated in stored_c1.items():
        assert abs(again.totals()[fid] - allocated) <= EPS
    assert {r.farmer_id: r.allocated for r in store.ledger_records("C1")} == stored_c1

    commit_cycle(store, "asha")
    snapshot = store.get_cycle("C2")
    assert snapshot is not None
    in_c2 = {f.farmer_id: f for f in snapshot.farmers}[farmer.farmer_id]
    assert in_c2.area_ha == farmer.area_ha * 2 and in_c2.stage == "late"
    c1_snapshot = store.get_cycle("C1")
    assert c1_snapshot is not None
    assert {f.farmer_id: f for f in c1_snapshot.farmers}[farmer.farmer_id] == farmer


# --------------------------------------------------------------------------- services: scenarios from parsed queries


def test_parsed_outage_query_runs_scenario_without_writing(committed: Store) -> None:
    query = parse_outage_query({"start": "6.5", "end": "8.5", "start2": "30", "end2": "32"})
    assert query.ok and query.value is not None
    before = dump(committed.db_path)
    view = run_outage(committed, "C2", query.value)
    assert dump(committed.db_path) == before

    assert view.changed
    assert view.result.revision > view.baseline.revision
    for slot in view.result.schedule.slots:
        for outage in query.value:
            assert slot.end <= outage.start + EPS or slot.start >= outage.end - EPS
    assert set(view.comparison.allocation_delta) == set(view.baseline.totals())
    for fid, total in view.result.totals().items():
        assert total <= view.baseline.totals()[fid] + EPS


def test_parsed_zero_shortage_matches_baseline(committed: Store) -> None:
    query = parse_shortage_query({"available_pct": "0", "extraction_pct": ""})
    assert query.ok and query.value is not None
    before = dump(committed.db_path)
    view = run_shortage(committed, "C2", query.value)
    assert dump(committed.db_path) == before

    baseline, totals = view.baseline.totals(), view.result.totals()
    assert set(totals) == set(baseline)
    for fid in baseline:
        assert abs(totals[fid] - baseline[fid]) <= EPS
    assert all(abs(d) <= EPS for d in view.comparison.allocation_delta.values())
    assert not view.result.no_water


def test_parsed_full_shortage_gives_no_water(committed: Store) -> None:
    query = parse_shortage_query({"available_pct": "100", "extraction_pct": "100"})
    assert query.ok and query.value is not None
    before = dump(committed.db_path)
    view = run_shortage(committed, "C2", query.value)
    assert dump(committed.db_path) == before

    assert view.result.no_water
    assert view.result.allocation.capacity == 0
    assert all(total == 0 for total in view.result.totals().values())
    for fid, demand in view.result.demands.items():
        assert abs(view.result.essential_shortfall[fid] - demand.essential) <= EPS


def test_every_scenario_leaves_full_table_dump_unchanged(committed: Store) -> None:
    before = dump(committed.db_path)
    scenarios = [
        lambda: run_outage(committed, "C1", parse_outage_query({"start": "6", "end": "7"}).value),
        lambda: run_outage(committed, "C2", parse_outage_query({"start": "0", "end": "1"}).value),
        lambda: run_shortage(committed, "C1", parse_shortage_query({"available_pct": "40"}).value),
        lambda: run_shortage(committed, "C2", parse_shortage_query({"extraction_pct": "100"}).value),
    ]
    for run in scenarios:
        run()
        assert dump(committed.db_path) == before
    assert [c.cycle_id for c in committed.list_cycles()] == ["C1", "C2"]


# --------------------------------------------------------------------------- charts


def test_charts_contain_svg_and_escape_form_entered_name(store: Store) -> None:
    fields = parse_farmer_form({**FARMER_FORM, "name": NASTY_NAME}).value
    assert fields is not None
    nasty = store.add_farmer(fields)
    result = commit_cycle(store, "asha")
    names = _names(store)
    scores = {fid: 0.5 for fid in names}

    for svg in (allocation_chart(result, names), timeline_chart(result, names), score_chart(scores, names)):
        text = str(svg)
        assert text.startswith("<svg") and text.endswith("</svg>")
        assert "<script" not in text
        assert "&lt;script&gt;" in text
        root = ET.fromstring(text)  # well-formed XML, so the name was escaped
        labels = [t.text or "" for t in root.iter(f"{SVG_NS}text") if t.get("class") == "label"]
        assert sum(label.startswith("<script>") for label in labels) == 1
    tooltips = [t.text for t in ET.fromstring(str(allocation_chart(result, names))).iter(f"{SVG_NS}title")]
    assert any(tip and tip.startswith(f"{NASTY_NAME}:") for tip in tooltips)
    assert nasty.farmer_id in result.demands


def test_charts_on_outage_scenario_shade_outages(committed: Store) -> None:
    outages = parse_outage_query({"start": "6.5", "end": "8.5", "start2": "30", "end2": "32"}).value
    assert outages is not None
    view = run_outage(committed, "C2", outages)
    names = _names(committed)

    timeline = ET.fromstring(str(timeline_chart(view.result, names, outages)))
    assert timeline.tag == f"{SVG_NS}svg"
    shaded = _rects(timeline, "outage")
    assert len(shaded) == 2
    assert [r.find(f"{SVG_NS}title").text for r in shaded] == [
        "Outage: Day 1 06:30–08:30",
        "Outage: Day 2 06:00–08:00",
    ]
    assert len(_rects(timeline, "slot")) == len(view.result.schedule.slots)

    allocation = ET.fromstring(str(allocation_chart(view.result, names)))
    assert len(_rects(allocation, "bar-demand")) == len(view.result.allocation.allocations)
    scores = ET.fromstring(str(score_chart(view.scores, names)))
    assert len(_rects(scores, "bar-score")) == len(view.scores)
