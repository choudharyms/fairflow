"""Example tests for the cycles and ledger parts of fairflow.web.store."""

from __future__ import annotations

import dataclasses
import math
import sqlite3
from pathlib import Path

import pytest

from fairflow.errors import ValidationError
from fairflow.ledger import AllocationLedger, LedgerRecord
from fairflow.models import EPS, CycleConfig, Farmer, PowerWindow
from fairflow.scenarios import run_cycle
from fairflow.web.store import Store
from fairflow.web.types import CycleSnapshot


def dump(path: Path) -> dict[str, list[tuple]]:
    """Every row of every table, for before/after comparisons."""
    with sqlite3.connect(path) as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        result = {t: sorted(conn.execute(f"SELECT * FROM {t}").fetchall(), key=repr) for t in tables}
    conn.close()
    return result


@pytest.fixture
def store(tmp_path: Path) -> Store:
    s = Store(tmp_path / "test.db")
    s.load_demo_network(seed=42, count=12)
    return s


def commit(store: Store, user: str = "asha", history_boost: float = 2.0) -> tuple[CycleSnapshot, list[LedgerRecord]]:
    """Plan the next cycle on the stored data the way services.commit_cycle will, and store it."""
    farmers = store.list_farmers()
    config = store.get_config()
    ledger = store.ledger()
    cycle_id = store.next_cycle_id()
    before = len(ledger.records())
    run_cycle(farmers, config, ledger, cycle_id, history_boost=history_boost)
    records = list(ledger.records()[before:])
    snapshot = store.insert_cycle(cycle_id, user, history_boost, config, farmers, records)
    return snapshot, records


# ---- identifiers, round trip, listing


def test_next_cycle_id_is_sequential(store: Store) -> None:
    assert store.next_cycle_id() == "C1"
    commit(store)
    assert store.next_cycle_id() == "C2"
    commit(store)
    assert store.next_cycle_id() == "C3"


def test_insert_and_get_round_trip(store: Store) -> None:
    snapshot, records = commit(store, user="ravi", history_boost=1.5)
    loaded = store.get_cycle("C1")
    assert loaded == snapshot
    assert loaded.seq == 1
    assert loaded.committed_by == "ravi"
    assert loaded.history_boost == 1.5
    assert loaded.config == store.get_config()
    assert loaded.config.windows == store.get_config().windows
    assert loaded.farmers == tuple(store.list_farmers())
    assert loaded.committed_at.endswith("+00:00")
    assert store.ledger_records("C1") == tuple(records)
    assert store.get_cycle("C9") is None


def test_snapshot_keeps_exact_floats_and_window_order(tmp_path: Path) -> None:
    store = Store(tmp_path / "exact.db")
    farmer = Farmer("F01", "Ünïcode \"name\"", 0.1 + 0.2, "maize", "late", 1 / 3, 2 / 3, 0.7000000000000001)
    config = CycleConfig(1.5, 5.123456789012345, 1234.5678901234567, 999.9999999999999, 77.7,
                         (PowerWindow(10.25, 20.5), PowerWindow(1500.0, 2160.0)))
    record = LedgerRecord("C1", 1, "F01", 12.3, 4.5, 6.7, 6.7 / 12.3)
    store.insert_cycle("C1", "u", 0.0, config, [farmer], [record], committed_at="2024-01-01T00:00:00+00:00")
    loaded = store.get_cycle("C1")
    assert loaded.config == config
    assert loaded.farmers == (farmer,)
    assert loaded.committed_at == "2024-01-01T00:00:00+00:00"
    assert store.ledger_records("C1") == (record,)


def test_list_cycles_totals(store: Store) -> None:
    assert store.list_cycles() == []
    _, first = commit(store, user="asha")
    _, second = commit(store, user="ravi")
    summaries = store.list_cycles()
    assert [s.cycle_id for s in summaries] == ["C1", "C2"]
    assert [s.seq for s in summaries] == [1, 2]
    assert [s.committed_by for s in summaries] == ["asha", "ravi"]
    for summary, records in zip(summaries, (first, second)):
        assert summary.farmer_count == 12
        assert math.isclose(summary.total_demand, math.fsum(r.demand for r in records), abs_tol=EPS)
        assert math.isclose(summary.total_allocated, math.fsum(r.allocated for r in records), abs_tol=EPS)


# ---- ledger views


def test_ledger_before_and_through(store: Store) -> None:
    _, c1 = commit(store)
    _, c2 = commit(store)
    _, c3 = commit(store)
    assert store.ledger().records() == tuple(c1 + c2 + c3)
    assert store.ledger(before_cycle="C1").records() == ()
    assert store.ledger(before_cycle="C2").records() == tuple(c1)
    assert store.ledger(before_cycle="C3").records() == tuple(c1 + c2)
    assert store.ledger(through_cycle="C1").records() == tuple(c1)
    assert store.ledger(through_cycle="C3").records() == tuple(c1 + c2 + c3)
    assert store.ledger_records("C2") == tuple(c2)
    assert store.ledger_records("C9") == ()


def test_stored_ledger_matches_in_memory_ledger(store: Store) -> None:
    """Re-planning from the stored ledger gives the same history as an in-memory run."""
    memory = AllocationLedger()
    farmers, config = store.list_farmers(), store.get_config()
    for i in range(1, 4):
        run_cycle(farmers, config, memory, f"C{i}")
        commit(store)
    assert store.ledger().records() == memory.records()
    ids = [f.farmer_id for f in farmers]
    assert store.ledger().under_service_scores(ids) == memory.under_service_scores(ids)


def test_ledger_rejects_unknown_or_conflicting_cycle(store: Store) -> None:
    commit(store)
    for kwargs in ({"before_cycle": "C9"}, {"through_cycle": "C9"}, {"before_cycle": "C1", "through_cycle": "C1"}):
        with pytest.raises(ValidationError) as err:
            store.ledger(**kwargs)
        assert err.value.field == "cycle_id"


def test_farmer_records(store: Store) -> None:
    _, c1 = commit(store)
    _, c2 = commit(store)
    expected = tuple(r for r in c1 + c2 if r.farmer_id == "F03")
    assert len(expected) == 2
    assert store.farmer_records("F03") == expected
    assert store.farmer_records("F99") == ()


# ---- append-only and atomic writes


def test_triggers_reject_update_and_delete_of_committed_rows(store: Store) -> None:
    commit(store)
    before = dump(store.db_path)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        with store.transaction() as conn:
            conn.execute("UPDATE ledger_records SET allocated = 0 WHERE cycle_id = ?", ("C1",))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        with store.transaction() as conn:
            conn.execute("DELETE FROM ledger_records WHERE cycle_id = ?", ("C1",))
    assert dump(store.db_path) == before


def _plan(store: Store) -> tuple[str, CycleConfig, list[Farmer], list[LedgerRecord]]:
    farmers, config, ledger = store.list_farmers(), store.get_config(), store.ledger()
    cycle_id = store.next_cycle_id()
    before = len(ledger.records())
    run_cycle(farmers, config, ledger, cycle_id)
    return cycle_id, config, farmers, list(ledger.records()[before:])


def test_rejected_inserts_leave_store_unchanged(store: Store) -> None:
    commit(store)
    cycle_id, config, farmers, records = _plan(store)
    assert cycle_id == "C2"
    before = dump(store.db_path)
    wrong_cycle = [dataclasses.replace(records[0], cycle_id="C1"), *records[1:]]
    cases = [
        ("C1", [dataclasses.replace(r, cycle_id="C1") for r in records], farmers, "cycle_id"),  # duplicate
        ("C3", [dataclasses.replace(r, cycle_id="C3") for r in records], farmers, "cycle_id"),  # gap
        (cycle_id, wrong_cycle, farmers, "records"),              # record for another cycle
        (cycle_id, records[1:], farmers, "records"),              # missing a Farmer's record
        (cycle_id, [*records, records[0]], farmers, "records"),   # duplicate record
        (cycle_id, [dataclasses.replace(records[0], revision=2), *records[1:]], farmers, "records"),
        (cycle_id, [dataclasses.replace(records[0], allocated=-1.0), *records[1:]], farmers, "records"),
        (cycle_id, [], [], "farmers"),
    ]
    for cid, recs, farms, field in cases:
        with pytest.raises(ValidationError) as err:
            store.insert_cycle(cid, "asha", 2.0, config, farms, recs)
        assert err.value.field == field, (cid, field)
        assert dump(store.db_path) == before
    with pytest.raises(ValidationError) as err:
        store.insert_cycle(cycle_id, "asha", 2.0, dataclasses.replace(config, available_water=-1.0), farmers, records)
    assert err.value.field == "available_water"
    assert dump(store.db_path) == before


def test_failure_after_snapshot_insert_rolls_back_both_tables(store: Store) -> None:
    """A ledger row that SQLite rejects mid-transaction also removes the snapshot row."""
    cycle_id, config, farmers, records = _plan(store)
    before = dump(store.db_path)
    with store.transaction() as conn:
        conn.execute(
            "CREATE TRIGGER fail_ledger_insert BEFORE INSERT ON ledger_records "
            "WHEN NEW.farmer_id = 'F05' BEGIN SELECT RAISE(ABORT, 'injected failure'); END"
        )
    with_trigger = dump(store.db_path)
    with pytest.raises(sqlite3.IntegrityError, match="injected failure"):
        store.insert_cycle(cycle_id, "asha", 2.0, config, farmers, records)
    assert dump(store.db_path) == with_trigger
    with store.transaction() as conn:
        conn.execute("DROP TRIGGER fail_ledger_insert")
    assert dump(store.db_path) == before
    assert store.get_cycle(cycle_id) is None
    store.insert_cycle(cycle_id, "asha", 2.0, config, farmers, records)
    assert store.ledger_records(cycle_id) == tuple(records)


# ---- Farmer changes keep history (Req 14.7)


def test_farmer_edits_and_deletes_keep_ledger_and_snapshot(store: Store) -> None:
    snapshot, records = commit(store)
    farmer = store.get_farmer("F02")
    store.update_farmer(dataclasses.replace(farmer, name="Renamed", area_ha=farmer.area_ha + 1))
    store.delete_farmer("F01")
    assert store.get_cycle("C1") == snapshot
    assert store.ledger_records("C1") == tuple(records)
    assert len(store.farmer_records("F01")) == 1
    assert "F01" in {f.farmer_id for f in store.get_cycle("C1").farmers}
    second, second_records = commit(store)
    assert "F01" not in {f.farmer_id for f in second.farmers}
    assert {r.farmer_id for r in second_records} == {f.farmer_id for f in store.list_farmers()}
    assert next(f for f in second.farmers if f.farmer_id == "F02").name == "Renamed"


def test_cycles_survive_reopen(tmp_path: Path) -> None:
    path = tmp_path / "test.db"
    first = Store(path)
    first.load_demo_network(seed=7, count=10)
    snapshot, records = commit(first)
    second = Store(path)
    assert second.get_cycle("C1") == snapshot
    assert second.ledger().records() == tuple(records)
    assert second.next_cycle_id() == "C2"
