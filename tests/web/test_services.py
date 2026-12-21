"""Example tests for fairflow.web.services."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from pathlib import Path

import pytest

from fairflow.errors import ValidationError
from fairflow.ledger import AllocationLedger
from fairflow.metrics import compute_metrics
from fairflow.models import EPS
from fairflow.scenarios import Outage, Shortage, run_cycle
from fairflow.web import services
from fairflow.web.services import (
    CycleNotFound,
    InconsistentCycle,
    commit_cycle,
    cycle_explanations,
    latest_cycle_for_farmer,
    overview,
    rebuild_cycle,
    run_outage,
    run_shortage,
)
from fairflow.web.store import Store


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
    return Store(tmp_path / "test.db")


@pytest.fixture
def store(empty_store: Store) -> Store:
    empty_store.load_demo_network(seed=42, count=12)
    return empty_store


# ---- commit_cycle


def test_commit_with_no_farmers_is_rejected(empty_store: Store) -> None:
    before = dump(empty_store.db_path)
    with pytest.raises(ValidationError) as info:
        commit_cycle(empty_store, "asha")
    assert info.value.field == "farmers"
    assert empty_store.list_cycles() == []
    assert dump(empty_store.db_path) == before


def test_commit_twice_matches_library_run_cycle(store: Store) -> None:
    r1 = commit_cycle(store, "asha")
    r2 = commit_cycle(store, "asha")
    assert (r1.cycle_id, r2.cycle_id) == ("C1", "C2")
    assert [c.cycle_id for c in store.list_cycles()] == ["C1", "C2"]

    reference = AllocationLedger()
    farmers, config = store.list_farmers(), store.get_config()
    run_cycle(farmers, config, reference, "C1")
    run_cycle(farmers, config, reference, "C2")
    stored = store.ledger().records()
    assert stored == reference.records()
    snapshot = store.get_cycle("C2")
    assert snapshot is not None and snapshot.committed_by == "asha"


def test_commit_replans_when_another_commit_takes_the_id(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    other = Store(store.db_path)
    original_ledger = store.ledger
    calls = {"n": 0}

    def racing_ledger(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            commit_cycle(other, "ravi")  # lands between the id read and the insert
        return original_ledger(*args, **kwargs)

    monkeypatch.setattr(store, "ledger", racing_ledger)
    result = commit_cycle(store, "asha")
    assert result.cycle_id == "C2"
    assert [(c.cycle_id, c.committed_by) for c in store.list_cycles()] == [("C1", "ravi"), ("C2", "asha")]

    reference = AllocationLedger()
    farmers, config = store.list_farmers(), store.get_config()
    run_cycle(farmers, config, reference, "C1")
    run_cycle(farmers, config, reference, "C2")
    assert original_ledger().records() == reference.records()


# ---- rebuild_cycle


def test_rebuild_equals_stored_totals(store: Store) -> None:
    commit_cycle(store, "asha")
    commit_cycle(store, "asha")
    for cycle_id in ("C1", "C2"):
        totals = rebuild_cycle(store, cycle_id).totals()
        for record in store.ledger_records(cycle_id):
            assert abs(totals[record.farmer_id] - record.allocated) <= EPS


def test_rebuild_is_unchanged_by_later_farmer_edits(store: Store) -> None:
    before = rebuild_cycle(store, commit_cycle(store, "asha").cycle_id)
    farmer = store.list_farmers()[0]
    store.update_farmer(dataclasses.replace(farmer, area_ha=farmer.area_ha * 3, stage="mid_season"))
    store.delete_farmer(store.list_farmers()[1].farmer_id)
    after = rebuild_cycle(store, "C1")
    assert after.totals() == before.totals()
    assert after.schedule == before.schedule


def test_rebuild_unknown_cycle(store: Store) -> None:
    with pytest.raises(CycleNotFound):
        rebuild_cycle(store, "C9")


def test_tampered_snapshot_is_inconsistent(store: Store) -> None:
    commit_cycle(store, "asha")
    conn = sqlite3.connect(store.db_path)
    try:
        (text,) = conn.execute("SELECT config_json FROM cycles WHERE cycle_id = 'C1'").fetchone()
        data = json.loads(text)
        data["extraction_limit"] = data["extraction_limit"] / 2
        with conn:
            conn.execute("UPDATE cycles SET config_json = ? WHERE cycle_id = 'C1'", (json.dumps(data),))
    finally:
        conn.close()
    with pytest.raises(InconsistentCycle, match="stored cycle does not match its snapshot"):
        rebuild_cycle(store, "C1")


# ---- scenarios


def test_outage_scenario_compares_and_writes_nothing(store: Store) -> None:
    commit_cycle(store, "asha")
    before = dump(store.db_path)
    view = run_outage(store, "C1", [Outage(400.0, 500.0)])
    assert view.changed
    assert view.result.revision == 2
    assert view.baseline.revision == 1
    assert set(view.comparison.allocation_delta) == set(view.baseline.totals())
    baseline_totals, totals = view.baseline.totals(), view.result.totals()
    for fid, e in view.explanations.items():
        assert e.delta_vs_baseline is not None
        assert abs(e.delta_vs_baseline - (totals[fid] - baseline_totals[fid])) <= EPS
    assert view.cycles_considered == 0
    assert dump(store.db_path) == before


def test_outage_overlapping_no_slot_changes_nothing(store: Store) -> None:
    commit_cycle(store, "asha")
    view = run_outage(store, "C1", [Outage(0.0, 60.0)])  # before the first Power_Window
    assert not view.changed
    assert view.result is view.baseline
    assert all(abs(d) <= EPS for d in view.comparison.allocation_delta.values())


def test_invalid_outage_is_rejected(store: Store) -> None:
    commit_cycle(store, "asha")
    with pytest.raises(ValidationError) as info:
        run_outage(store, "C1", [Outage(500.0, 400.0)])
    assert info.value.field == "outage"


def test_shortage_scenario_compares_and_writes_nothing(store: Store) -> None:
    commit_cycle(store, "asha")
    commit_cycle(store, "asha")
    before = dump(store.db_path)
    view = run_shortage(store, "C2", Shortage(available_reduction_pct=50, extraction_reduction_pct=50))
    assert view.result.cycle_id == "C2-shortage"
    assert view.result.allocation.capacity < view.baseline.allocation.capacity
    assert view.comparison.metric_delta["utilization"] is not None
    assert view.cycles_considered == 1
    assert view.scores == dict(view.baseline.under_service)
    for e in view.explanations.values():
        assert e.delta_vs_baseline is not None
    assert sum(view.comparison.allocation_delta.values()) < 0
    assert set(view.result.essential_shortfall) == set(view.baseline.totals())
    assert dump(store.db_path) == before


def test_scenarios_on_unknown_cycle(store: Store) -> None:
    with pytest.raises(CycleNotFound):
        run_outage(store, "C1", [Outage(400.0, 500.0)])
    with pytest.raises(CycleNotFound):
        run_shortage(store, "C1", Shortage(10, 10))


# ---- page data


def test_cycle_explanations_cover_every_farmer(store: Store) -> None:
    commit_cycle(store, "asha")
    result, explanations = cycle_explanations(store, "C1")
    assert set(explanations) == set(result.totals())
    assert all(e.delta_vs_baseline is None for e in explanations.values())


def test_latest_cycle_for_farmer(store: Store) -> None:
    fid = store.list_farmers()[0].farmer_id
    assert latest_cycle_for_farmer(store, fid) is None
    commit_cycle(store, "asha")
    commit_cycle(store, "asha")
    assert latest_cycle_for_farmer(store, fid) == "C2"
    store.delete_farmer(fid)
    commit_cycle(store, "asha")
    assert latest_cycle_for_farmer(store, fid) == "C2"
    assert latest_cycle_for_farmer(store, "F99") is None


def test_overview(store: Store) -> None:
    stats = overview(store)
    assert stats.farmer_count == 12
    assert stats.capacity == pytest.approx(7500.0)
    assert stats.total_demand > stats.capacity
    assert stats.latest_cycle_id is None and stats.fairness_index is None and stats.head_tail_gap is None

    commit_cycle(store, "asha")
    stats = overview(store)
    rebuilt = services._rebuild(store, "C1")
    metrics = compute_metrics(rebuilt.result, rebuilt.positions)
    assert stats.latest_cycle_id == "C1"
    assert stats.fairness_index == metrics.fairness_index
    assert stats.head_tail_gap == metrics.head_tail_gap


def test_overview_of_empty_store(tmp_path: Path) -> None:
    stats = overview(Store(tmp_path / "empty.db"))
    assert stats.farmer_count == 0
    assert stats.total_demand == 0
    assert stats.latest_cycle_id is None
