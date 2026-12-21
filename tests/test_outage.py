"""Example tests for Outage scenarios (apply_outage and apply_outages)."""

from __future__ import annotations

import math

import pytest

from fairflow.config import DEFAULT_CONFIG, MINUTES_PER_DAY
from fairflow.errors import ValidationError
from fairflow.ledger import AllocationLedger
from fairflow.models import EPS
from fairflow.network import generate_network
from fairflow.scenarios import Outage, apply_outage, apply_outages, run_cycle
from fairflow.scheduler import delivery_capacity

HORIZON = DEFAULT_CONFIG.cycle_days * MINUTES_PER_DAY


@pytest.fixture
def baseline():
    ledger = AllocationLedger()
    result = run_cycle(generate_network(42, 12), DEFAULT_CONFIG, ledger, "C1")
    return result, ledger


def _inside_window(slot, windows) -> bool:
    return any(w.start <= slot.start and slot.end <= w.end for w in windows)


def _check_conservation(base, revised):
    final = revised.totals()
    for fid, d in revised.demands.items():
        assert final[fid] <= d.demand + EPS
        assert final[fid] == pytest.approx(
            revised.delivered[fid] + revised.revised_allocation.totals()[fid], abs=EPS
        )
    assert math.fsum(final.values()) <= base.allocation.capacity + EPS


def test_outage_overlapping_a_slot_rebuilds_the_plan(baseline):
    base, ledger = baseline
    before = ledger.records()
    outage = Outage(400.0, 2000.0)  # cuts into the first morning window (06:00-10:00)

    revised = apply_outage(base, outage, ledger)

    rate = DEFAULT_CONFIG.pump_rate_m3_per_h
    # Delivered water is the slot time before the Outage start: 06:00 to 06:40.
    assert math.fsum(revised.delivered.values()) == pytest.approx(rate * 40 / 60)
    expected = {}
    for s in base.schedule.slots:
        if s.start < outage.start:
            portion = min(s.end, outage.start) - s.start
            expected[s.farmer_id] = expected.get(s.farmer_id, 0.0) + rate * portion / 60
    for fid, volume in revised.delivered.items():
        assert volume == pytest.approx(expected.get(fid, 0.0), abs=EPS)

    kept = [s for s in revised.schedule.slots if s.start < outage.start]
    new = [s for s in revised.schedule.slots if s.start >= outage.start]
    assert kept and new
    assert all(s.end <= outage.start for s in kept)
    assert all(s.start >= outage.end for s in new)
    assert all(_inside_window(s, DEFAULT_CONFIG.windows) for s in revised.schedule.slots)

    remaining = [w for w in DEFAULT_CONFIG.windows if w.end > outage.end]
    clipped = [type(w)(max(w.start, outage.end), w.end) for w in remaining]
    total_delivered = math.fsum(revised.delivered.values())
    assert revised.revised_capacity == pytest.approx(
        max(0.0, min(base.allocation.capacity - total_delivered, delivery_capacity(rate, clipped)))
    )
    _check_conservation(base, revised)

    records = ledger.records()
    assert records[: len(before)] == before
    added = records[len(before):]
    assert len(added) == len(base.demands)
    assert all(r.cycle_id == "C1" and r.revision == 2 for r in added)
    final = revised.totals()
    for r in added:
        assert r.allocated == final[r.farmer_id]
        assert r.demand == base.demands[r.farmer_id].demand
        assert r.essential == base.demands[r.farmer_id].essential
    assert revised.revision == 2


def test_outage_overlapping_no_slot_changes_nothing(baseline):
    base, ledger = baseline
    before = ledger.records()
    result = apply_outage(base, Outage(0.0, 300.0), ledger)  # before the first window opens
    assert result == base
    assert ledger.records() == before


@pytest.mark.parametrize("start,end", [(500.0, 500.0), (600.0, 400.0), (float("nan"), 10.0)])
def test_invalid_outage_interval_is_rejected(baseline, start, end):
    base, ledger = baseline
    before = ledger.records()
    with pytest.raises(ValidationError) as exc:
        apply_outage(base, Outage(start, end), ledger)
    assert exc.value.field == "outage"
    with pytest.raises(ValidationError):
        apply_outages(base, [Outage(400.0, 700.0), Outage(start, end)], ledger)
    assert ledger.records() == before


def test_outage_covering_all_remaining_window_time(baseline):
    base, ledger = baseline
    outage = Outage(400.0, HORIZON)

    revised = apply_outage(base, outage, ledger)

    assert revised.revised_capacity == 0
    assert all(s.end <= outage.start for s in revised.schedule.slots)
    assert revised.totals() == pytest.approx(revised.delivered)
    added = [r for r in ledger.records() if r.revision == 2]
    assert {r.farmer_id: r.allocated for r in added} == pytest.approx(revised.delivered)
    _check_conservation(base, revised)


def test_multiple_outages_are_applied_in_start_time_order(baseline):
    base, ledger = baseline
    sorted_ledger = ledger.fork()
    outages = [Outage(5000.0, 6000.0), Outage(0.0, 300.0), Outage(400.0, 700.0)]

    unsorted_result = apply_outages(base, outages, ledger)
    sorted_result = apply_outages(base, sorted(outages, key=lambda o: o.start), sorted_ledger)

    assert unsorted_result == sorted_result
    assert ledger.records() == sorted_ledger.records()
    # The Outage at 0-300 overlaps no slot and is skipped, so two revisions are added.
    assert unsorted_result.revision == 3
    assert sorted({r.revision for r in ledger.records()}) == [1, 2, 3]
    _check_conservation(base, unsorted_result)

    # Revision 3 keeps everything delivered before 5000 and reschedules after 6000.
    assert all(
        s.end <= 5000.0 or s.start >= 6000.0 for s in unsorted_result.schedule.slots
    )
    assert all(_inside_window(s, DEFAULT_CONFIG.windows) for s in unsorted_result.schedule.slots)
