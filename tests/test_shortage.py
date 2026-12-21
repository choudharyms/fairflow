"""Example tests for groundwater shortage scenarios (apply_shortage, run_decline_series)."""

from __future__ import annotations

import dataclasses
import math

import pytest

from fairflow.config import DEFAULT_CONFIG
from fairflow.demand import compute_demands
from fairflow.errors import ValidationError
from fairflow.ledger import AllocationLedger
from fairflow.models import EPS
from fairflow.network import generate_network
from fairflow.scenarios import Shortage, apply_shortage, run_cycle, run_decline_series


@pytest.fixture
def farmers():
    return generate_network(42, 12)


def _totals(farmers, cfg):
    demands = compute_demands(farmers, cfg)
    return (
        math.fsum(d.demand for d in demands.values()),
        math.fsum(d.essential for d in demands.values()),
    )


def test_shortage_reduces_limits_by_percentage_and_leaves_cfg_unchanged(farmers):
    cfg = DEFAULT_CONFIG
    ledger = AllocationLedger()
    result = apply_shortage(farmers, cfg, Shortage(20, 10), ledger, "S1")

    assert result.config.available_water == pytest.approx(9000 * 0.8)
    assert result.config.extraction_limit == pytest.approx(7500 * 0.9)
    assert cfg.available_water == 9000 and cfg.extraction_limit == 7500
    assert result.allocation.capacity == pytest.approx(min(7200, 6750, 7560))
    assert math.fsum(result.totals().values()) <= result.allocation.capacity + EPS
    # Committed as revision 1 of the new cycle.
    assert {(r.cycle_id, r.revision) for r in ledger.records()} == {("S1", 1)}
    assert len(ledger.records()) == len(farmers)


def test_shortage_with_none_cfg_uses_default(farmers):
    result = apply_shortage(farmers, None, Shortage(50, 0), AllocationLedger(), "S1")
    assert result.config.available_water == pytest.approx(4500)
    assert result.config.extraction_limit == pytest.approx(7500)


@pytest.mark.parametrize("pct", [-0.1, 100.1, float("nan"), float("inf"), True])
@pytest.mark.parametrize("which", ["available_reduction_pct", "extraction_reduction_pct"])
def test_invalid_percentage_is_rejected_without_changes(farmers, pct, which):
    cfg = DEFAULT_CONFIG
    ledger = AllocationLedger()
    run_cycle(farmers, cfg, ledger, "C1")
    before = ledger.records()

    with pytest.raises(ValidationError) as exc:
        apply_shortage(farmers, cfg, Shortage(**{which: pct}), ledger, "S1")

    assert exc.value.field == "percentage"
    assert ledger.records() == before
    assert cfg == DEFAULT_CONFIG
    assert cfg.available_water == 9000 and cfg.extraction_limit == 7500


def test_essentials_protected_when_reduced_capacity_covers_them(farmers):
    # Generous source and pump so the reduced Capacity (9000) sits between
    # total essential demand (~8459) and total demand (~10811).
    cfg = dataclasses.replace(
        DEFAULT_CONFIG, available_water=12000, extraction_limit=10000, pump_rate_m3_per_h=200
    )
    total_demand, total_essential = _totals(farmers, cfg)
    result = apply_shortage(farmers, cfg, Shortage(20, 10), AllocationLedger(), "S1")
    capacity = result.allocation.capacity
    assert capacity == pytest.approx(9000)
    assert total_essential <= capacity < total_demand

    for a in result.allocation.allocations:
        assert a.total >= a.essential - EPS
        assert result.essential_shortfall[a.farmer_id] == pytest.approx(0.0, abs=EPS)
    assert math.fsum(result.totals().values()) == pytest.approx(capacity, abs=EPS)
    assert not result.no_water


def test_essential_shortfall_reported_when_capacity_below_essentials(farmers):
    _, total_essential = _totals(farmers, DEFAULT_CONFIG)
    result = apply_shortage(farmers, DEFAULT_CONFIG, Shortage(30, 30), AllocationLedger(), "S1")
    capacity = result.allocation.capacity
    assert capacity < total_essential

    for a in result.allocation.allocations:
        assert a.total <= a.essential + EPS
        assert result.essential_shortfall[a.farmer_id] == pytest.approx(
            max(0.0, a.essential - a.total), abs=EPS
        )
    assert math.fsum(result.essential_shortfall.values()) == pytest.approx(
        total_essential - capacity, abs=1e-4
    )


def test_full_reduction_means_no_water_and_zero_allocations(farmers):
    ledger = AllocationLedger()
    result = apply_shortage(farmers, DEFAULT_CONFIG, Shortage(100, 0), ledger, "S1")

    assert result.allocation.capacity == 0
    assert result.no_water
    assert all(v == 0 for v in result.totals().values())
    assert result.schedule.slots == ()
    for a in result.allocation.allocations:
        assert result.essential_shortfall[a.farmer_id] == pytest.approx(a.essential)
    assert all(r.allocated == 0 for r in ledger.records())


def test_decline_series_runs_one_cycle_per_value_in_order(farmers):
    ledger = AllocationLedger()
    run_cycle(farmers, DEFAULT_CONFIG, ledger, "C0")
    series = [9000, 7000, 5000, 3000, 0]

    results = run_decline_series(farmers, DEFAULT_CONFIG, series, ledger, "D")

    assert [r.cycle_id for r in results] == ["D-1", "D-2", "D-3", "D-4", "D-5"]
    assert [r.config.available_water for r in results] == series
    assert all(r.revision == 1 for r in results)
    assert ledger.cycle_ids() == ("C0", "D-1", "D-2", "D-3", "D-4", "D-5")
    assert len(ledger.records()) == len(farmers) * (1 + len(series))
    caps = [r.allocation.capacity for r in results]
    assert caps == sorted(caps, reverse=True)
    assert results[-1].no_water and not results[0].no_water
    assert DEFAULT_CONFIG.available_water == 9000


def test_decline_series_uses_history_from_previous_cycles(farmers):
    ledger = AllocationLedger()
    results = run_decline_series(farmers, DEFAULT_CONFIG, [6000, 5000], ledger, "D")
    assert all(v == 0 for v in results[0].under_service.values())

    # The second cycle sees exactly the scores left by the first one.
    reference = AllocationLedger()
    run_cycle(farmers, dataclasses.replace(DEFAULT_CONFIG, available_water=6000), reference, "X")
    expected = reference.under_service_scores(sorted(results[1].demands))
    assert results[1].under_service == pytest.approx(expected)
    assert any(v > 0 for v in expected.values())


@pytest.mark.parametrize("bad", [-1.0, float("nan"), float("inf")])
def test_decline_series_rejects_bad_values_before_running(farmers, bad):
    ledger = AllocationLedger()
    with pytest.raises(ValidationError) as exc:
        run_decline_series(farmers, DEFAULT_CONFIG, [9000, 5000, bad], ledger, "D")
    assert exc.value.field == "available_water"
    assert ledger.records() == ()


def test_decline_series_rejects_existing_cycle_ids(farmers):
    ledger = AllocationLedger()
    run_cycle(farmers, DEFAULT_CONFIG, ledger, "D-2")
    before = ledger.records()
    with pytest.raises(ValidationError) as exc:
        run_decline_series(farmers, DEFAULT_CONFIG, [9000, 8000], ledger, "D")
    assert exc.value.field == "cycle_id"
    assert ledger.records() == before
