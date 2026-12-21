"""Unit tests for the Allocation_Ledger (task 6.1)."""
from __future__ import annotations

import pytest

from fairflow.allocator import FarmerAllocation
from fairflow.errors import ValidationError
from fairflow.ledger import AllocationLedger, LedgerRecord, satisfaction_ratio


def fa(fid: str, demand: float, total: float, essential: float | None = None) -> FarmerAllocation:
    essential = demand / 2 if essential is None else essential
    t1 = min(total, essential)
    return FarmerAllocation(fid, demand, essential, 1.0, t1, total - t1, total)


def test_satisfaction_ratio():
    assert satisfaction_ratio(50, 100) == 0.5
    assert satisfaction_ratio(0, 0) == 1.0
    assert satisfaction_ratio(150, 100) == 1.0


def test_append_revision_writes_one_record_per_farmer():
    ledger = AllocationLedger()
    ledger.append_revision("c1", 1, [fa("F02", 100, 25), fa("F01", 0, 0)])
    recs = ledger.records()
    assert isinstance(recs, tuple)
    assert recs == (
        LedgerRecord("c1", 1, "F01", 0.0, 0.0, 0.0, 1.0),
        LedgerRecord("c1", 1, "F02", 100.0, 50.0, 25.0, 0.25),
    )


def test_append_keeps_earlier_records_as_prefix():
    ledger = AllocationLedger()
    ledger.append_revision("c1", 1, [fa("F01", 100, 40)])
    before = ledger.records()
    ledger.append_revision("c1", 2, [fa("F01", 100, 30)])
    after = ledger.records()
    assert after[: len(before)] == before
    assert len(after) == len(before) + 1


def test_invalid_append_leaves_ledger_unchanged():
    ledger = AllocationLedger()
    ledger.append_revision("c1", 1, [fa("F01", 100, 40)])
    before = ledger.records()
    with pytest.raises(ValidationError):
        ledger.append_revision("c1", 1, [fa("F01", 100, 40)])  # duplicate revision
    with pytest.raises(ValidationError):
        ledger.append_revision("c2", 1, [fa("F01", 100, 40), fa("F02", -1, 0, 0)])
    assert ledger.records() == before


def test_under_service_scores_use_latest_revision_of_last_cycles():
    ledger = AllocationLedger()
    # Cycle c0 falls outside a window of 2 and would otherwise favour F02.
    ledger.append_revision("c0", 1, [fa("F01", 100, 0), fa("F02", 100, 100)])
    ledger.append_revision("c1", 1, [fa("F01", 100, 100), fa("F02", 100, 100)])
    ledger.append_revision("c1", 2, [fa("F01", 100, 80), fa("F02", 100, 40)])  # latest of c1
    ledger.append_revision("c2", 1, [fa("F01", 100, 60), fa("F02", 100, 20)])
    scores = ledger.under_service_scores(["F01", "F02", "F99"], window=2)
    # Means: F01 = 0.7, F02 = 0.3, network mean = 0.5.
    assert scores["F01"] == 0.0
    assert scores["F02"] == pytest.approx(0.2)
    assert scores["F99"] == 0.0


def test_empty_ledger_scores_zero():
    assert AllocationLedger().under_service_scores(["F01"]) == {"F01": 0.0}


def test_fork_is_independent():
    ledger = AllocationLedger()
    ledger.append_revision("c1", 1, [fa("F01", 100, 40)])
    copy = ledger.fork()
    copy.append_revision("c2", 1, [fa("F01", 100, 40)])
    assert len(ledger.records()) == 1
    assert len(copy.records()) == 2


def test_save_and_load_round_trip(tmp_path):
    ledger = AllocationLedger()
    ledger.append_revision("c1", 1, [fa("F01", 123.456789, 0.1 + 0.2), fa("F02", 0, 0)])
    ledger.append_revision("c1", 2, [fa("F01", 123.456789, 1 / 3), fa("F02", 0, 0)])
    path = tmp_path / "ledger.json"
    ledger.save(path)
    assert AllocationLedger.load(path).records() == ledger.records()
