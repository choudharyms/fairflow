"""Example tests for cycle orchestration (plan_cycle and run_cycle)."""

from __future__ import annotations

import dataclasses
import math

import pytest

from fairflow.allocator import BINDING_EXTRACTION
from fairflow.config import DEFAULT_CONFIG
from fairflow.errors import ValidationError
from fairflow.ledger import AllocationLedger
from fairflow.models import EPS, PowerWindow
from fairflow.network import generate_network
from fairflow.scenarios import plan_cycle, run_cycle
from fairflow.scheduler import delivery_capacity


@pytest.fixture
def farmers():
    return generate_network(42, 12)


def test_plan_cycle_does_not_write_the_ledger(farmers):
    ledger = AllocationLedger()
    result = plan_cycle(farmers, None, ledger, "C1")
    assert ledger.records() == ()
    assert result.revision == 1
    assert result.delivered == {}
    assert result.config == DEFAULT_CONFIG


def test_run_cycle_appends_one_revision_1_record_per_farmer(farmers):
    ledger = AllocationLedger()
    result = run_cycle(farmers, DEFAULT_CONFIG, ledger, "C1")
    records = ledger.records()
    assert sorted(r.farmer_id for r in records) == sorted(f.farmer_id for f in farmers)
    assert all(r.cycle_id == "C1" and r.revision == 1 for r in records)
    totals = result.totals()
    for r in records:
        d = result.demands[r.farmer_id]
        assert r.demand == d.demand
        assert r.essential == d.essential
        assert r.allocated == totals[r.farmer_id]


def test_default_network_is_scarce_and_extraction_limit_binds(farmers):
    result = plan_cycle(farmers, None, AllocationLedger(), "C1")
    total_demand = math.fsum(d.demand for d in result.demands.values())
    assert result.allocation.capacity == DEFAULT_CONFIG.extraction_limit
    assert total_demand > result.allocation.capacity
    assert result.allocation.binding_constraint == BINDING_EXTRACTION
    assert result.allocation.total_allocated == pytest.approx(result.allocation.capacity, abs=EPS)
    assert not result.no_water


def test_allocations_are_deliverable(farmers):
    result = plan_cycle(farmers, None, AllocationLedger(), "C1")
    cfg = result.config
    assert result.allocation.capacity <= delivery_capacity(cfg.pump_rate_m3_per_h, cfg.windows)
    assert all(v <= EPS for v in result.schedule.unscheduled.values())
    scheduled = result.schedule.scheduled_by_farmer()
    for fid, total in result.totals().items():
        assert scheduled.get(fid, 0.0) == pytest.approx(total, abs=EPS)


def test_delivery_capacity_limits_capacity(farmers):
    cfg = dataclasses.replace(DEFAULT_CONFIG, pump_rate_m3_per_h=10.0)
    result = plan_cycle(farmers, cfg, AllocationLedger(), "C1")
    assert result.allocation.capacity == pytest.approx(delivery_capacity(10.0, cfg.windows))
    assert result.allocation.binding_constraint == "delivery_capacity"


def test_essential_shortfall_and_no_water(farmers):
    cfg = dataclasses.replace(DEFAULT_CONFIG, available_water=0.0)
    result = plan_cycle(farmers, cfg, AllocationLedger(), "C1")
    assert result.no_water
    assert all(v == 0 for v in result.totals().values())
    for fid, d in result.demands.items():
        assert result.essential_shortfall[fid] == pytest.approx(d.essential)


def test_history_from_ledger_feeds_priority(farmers):
    ledger = AllocationLedger()
    run_cycle(farmers, None, ledger, "C1")
    second = plan_cycle(farmers, None, ledger, "C2")
    assert second.under_service == ledger.under_service_scores([f.farmer_id for f in farmers])
    for a in second.allocation.allocations:
        d = second.demands[a.farmer_id]
        expected = d.urgency * (1 + second.history_boost * second.under_service[a.farmer_id])
        assert a.priority == pytest.approx(expected)


def test_invalid_input_leaves_ledger_unchanged(farmers):
    ledger = AllocationLedger()
    run_cycle(farmers, None, ledger, "C1")
    before = ledger.records()

    bad_windows = dataclasses.replace(DEFAULT_CONFIG, windows=(PowerWindow(0, 60), PowerWindow(30, 90)))
    with pytest.raises(ValidationError) as exc:
        run_cycle(farmers, bad_windows, ledger, "C2")
    assert exc.value.field == "windows"

    bad_cfg = dataclasses.replace(DEFAULT_CONFIG, extraction_limit=-1.0)
    with pytest.raises(ValidationError) as exc:
        run_cycle(farmers, bad_cfg, ledger, "C2")
    assert exc.value.field == "extraction_limit"

    with pytest.raises(ValidationError):
        run_cycle(farmers, None, ledger, "C1")  # revision 1 of C1 already exists

    assert ledger.records() == before
