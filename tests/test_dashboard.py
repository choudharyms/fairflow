"""Dashboard tests with Streamlit's headless ``AppTest`` runner (Req 11.1 to 11.7).

Each test drives ``src/fairflow/dashboard.py`` through its widget keys and checks
what is rendered and what is kept in ``st.session_state``. Charts are only
counted, never inspected pixel by pixel.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

DASHBOARD = Path(__file__).resolve().parents[1] / "src" / "fairflow" / "dashboard.py"
TIMEOUT_S = 30
TAB_LABELS = ["Farmers", "Baseline", "Outage", "Shortage", "Explain", "History"]
FARMERS, BASELINE, OUTAGE, SHORTAGE, EXPLAIN, HISTORY = range(6)
MINUTES_PER_HOUR = 60.0


def start_app() -> AppTest:
    at = AppTest.from_file(str(DASHBOARD), default_timeout=TIMEOUT_S).run()
    assert not at.exception, at.exception
    return at


def run_baseline() -> AppTest:
    at = start_app()
    at.button(key="run_baseline").click().run()
    assert not at.exception, at.exception
    assert not at.error, [e.value for e in at.error]
    return at


def run_outage(at: AppTest, start_h: float, end_h: float) -> AppTest:
    at.number_input(key="outage_start").set_value(start_h)
    at.number_input(key="outage_end").set_value(end_h)
    at.button(key="run_outage").click().run()
    assert not at.exception, at.exception
    return at


def run_shortage(at: AppTest, available_pct: float, extraction_pct: float) -> AppTest:
    at.number_input(key="available_pct").set_value(available_pct)
    at.number_input(key="extraction_pct").set_value(extraction_pct)
    at.button(key="run_shortage").click().run()
    assert not at.exception, at.exception
    return at


def frames(at: AppTest, tab: int) -> list[pd.DataFrame]:
    return [df.value for df in at.tabs[tab].dataframe]


def frame_with(at: AppTest, tab: int, column: str) -> pd.DataFrame:
    """The first data frame on ``tab`` that has ``column``."""
    matches = [f for f in frames(at, tab) if column in f.columns]
    assert matches, f"no table with column {column!r} on tab {TAB_LABELS[tab]}"
    return matches[0]


def charts(at: AppTest, tab: int) -> list:
    return list(at.tabs[tab].get("vega_lite_chart"))


def texts(at: AppTest, tab: int) -> list[str]:
    return [m.value for m in at.tabs[tab].markdown]


def assert_comparison_shown(at: AppTest, tab: int) -> None:
    metrics = frame_with(at, tab, "Metric")
    assert list(metrics.columns) == ["Metric", "Before", "After", "Change"]
    assert "Fairness index (Jain)" in set(metrics["Metric"])
    assert (metrics["Change"] - (metrics["After"] - metrics["Before"])).abs().max() < 1e-9
    per_farmer = frame_with(at, tab, "Allocation change (m³)")
    assert len(per_farmer) == 12


# --------------------------------------------------------------------------- Req 11.1


def test_app_starts_with_tabs_and_farmer_table():
    at = start_app()
    assert [t.label for t in at.tabs] == TAB_LABELS
    table = frame_with(at, FARMERS, "Water demand (m³)")
    assert len(table) == 12
    for column in ["Area (ha)", "Crop", "Growth stage", "Position", "Water demand (m³)"]:
        assert column in table.columns
    assert (table["Water demand (m³)"] >= 0).all()
    assert table["Farmer"].is_unique
    assert not at.error


# --------------------------------------------------------------------------- Req 11.2


def test_baseline_shows_allocations_and_timeline():
    at = run_baseline()
    baseline = at.session_state["baseline"]
    alloc = frame_with(at, BASELINE, "Allocated (m³)")
    assert len(alloc) == 12
    expected = baseline.result.allocation.totals()
    for fid, allocated in zip(alloc["Farmer"], alloc["Allocated (m³)"]):
        assert allocated == pytest.approx(expected[fid])
    # Allocation chart and slot timeline.
    assert len(charts(at, BASELINE)) == 2
    slots = frame_with(at, BASELINE, "Start (h)")
    assert len(slots) == len(baseline.result.schedule.slots) > 0


# --------------------------------------------------------------------------- Req 11.3


def test_outage_shows_revised_slots_and_comparison():
    at = run_outage(run_baseline(), 8.0, 32.0)
    assert not at.error, [e.value for e in at.error]
    state = at.session_state["outage"]
    assert state.revisions_added >= 1
    assert at.tabs[OUTAGE].success

    start, end = 8.0 * MINUTES_PER_HOUR, 32.0 * MINUTES_PER_HOUR
    for slot in state.result.schedule.slots:
        assert slot.end <= start + 1e-9 or slot.start >= end - 1e-9
    slots = frame_with(at, OUTAGE, "Start (h)")
    assert len(slots) == len(state.result.schedule.slots)
    assert charts(at, OUTAGE)  # revised timeline

    alloc = frame_with(at, OUTAGE, "Delivered before outage (m³)")
    assert len(alloc) == 12
    assert_comparison_shown(at, OUTAGE)


# --------------------------------------------------------------------------- Req 11.4


def test_shortage_shows_revised_allocations_and_comparison():
    at = run_shortage(run_baseline(), 50.0, 50.0)
    assert not at.error, [e.value for e in at.error]
    state = at.session_state["shortage"]
    baseline_capacity = at.session_state["baseline"].result.allocation.capacity
    assert state.result.allocation.capacity < baseline_capacity

    alloc = frame_with(at, SHORTAGE, "Essential shortfall (m³)")
    assert len(alloc) == 12
    assert alloc["Allocated (m³)"].sum() <= state.result.allocation.capacity + 1e-6
    assert charts(at, SHORTAGE)
    assert_comparison_shown(at, SHORTAGE)


# --------------------------------------------------------------------------- Req 11.5


def test_selecting_a_farmer_shows_their_explanation():
    at = run_baseline()
    farmer_box = at.selectbox(key="explain_farmer")
    assert len(farmer_box.options) == 12

    shown = {}
    for fid in ["F01", "F07"]:
        at.selectbox(key="explain_farmer").select(fid).run()
        assert not at.exception, at.exception
        body = texts(at, EXPLAIN)
        assert any(fid in t for t in body)
        text = next(t for t in body if t.startswith(f"Farmer {fid}"))
        assert "demand" in text
        assert "urgency" in text
        table = frame_with(at, EXPLAIN, "Field")
        assert "Allocated (m³)" in set(table["Field"])
        shown[fid] = text
    assert shown["F01"] != shown["F07"]


# --------------------------------------------------------------------------- Req 11.6


def test_history_shows_ledger_records_and_scores():
    at = run_baseline()
    records = frame_with(at, HISTORY, "cycle_id")
    assert len(records) == 12
    assert set(records["cycle_id"]) == {"C1"}
    assert set(records["revision"]) == {1}

    scores = frame_with(at, HISTORY, "Under-service score")
    assert len(scores) == 12
    assert scores["Under-service score"].between(0.0, 1.0).all()
    expected = at.session_state["ledger"].under_service_scores(list(scores["Farmer"]))
    for fid, score in zip(scores["Farmer"], scores["Under-service score"]):
        assert score == pytest.approx(expected[fid])

    # After an Outage the History tab offers the Outage ledger with the new revision.
    at = run_outage(at, 8.0, 32.0)
    at.radio(key="history_ledger").set_value("Outage ledger").run()
    assert not at.exception, at.exception
    records = frame_with(at, HISTORY, "cycle_id")
    assert len(records) == 12 * (1 + at.session_state["outage"].revisions_added)


# --------------------------------------------------------------------------- Req 11.7


def test_invalid_shortage_shows_error_and_keeps_previous_result():
    at = run_shortage(run_baseline(), 30.0, 30.0)
    previous = at.session_state["shortage"]
    before = frame_with(at, SHORTAGE, "Essential shortfall (m³)")

    at = run_shortage(at, 150.0, 30.0)
    assert at.error, "expected a validation error"
    assert at.session_state["shortage"] is previous
    after = frame_with(at, SHORTAGE, "Essential shortfall (m³)")
    pd.testing.assert_frame_equal(before, after)
    assert_comparison_shown(at, SHORTAGE)


def test_invalid_outage_shows_error_and_keeps_previous_result():
    at = run_outage(run_baseline(), 8.0, 32.0)
    previous = at.session_state["outage"]
    ledger_size = len(previous.ledger.records())
    before = frame_with(at, OUTAGE, "Delivered before outage (m³)")

    at = run_outage(at, 40.0, 20.0)  # end before start
    assert at.error, "expected a validation error"
    assert any("after its start" in e.value for e in at.error)
    assert at.session_state["outage"] is previous
    assert len(previous.ledger.records()) == ledger_size
    after = frame_with(at, OUTAGE, "Delivered before outage (m³)")
    pd.testing.assert_frame_equal(before, after)
    assert_comparison_shown(at, OUTAGE)
