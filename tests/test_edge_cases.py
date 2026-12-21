"""Consolidated end-to-end example tests for edge cases and fixed expectations.

Covers Req 2.7, 2.8, 3.5, 4.10, 4.11, 6.9, 7.8, 7.9, 8.8, 9.1, 9.7, 10.5,
12.4, and 13.3.
"""

from __future__ import annotations

import dataclasses
import math

import pytest

from fairflow.allocator import (
    BINDING_DEMAND_MET,
    BINDING_EXTRACTION,
    AllocationInput,
    CapacityInputs,
    allocate,
)
from fairflow.catalog import CATALOGUE, STAGES
from fairflow.config import DEFAULT_CONFIG, MINUTES_PER_DAY, resolve_config
from fairflow.demand import compute_demand, compute_demands
from fairflow.errors import ComparisonError, ValidationError
from fairflow.explain import explain
from fairflow.ledger import AllocationLedger
from fairflow.metrics import compare, compute_metrics
from fairflow.models import EPS, CycleConfig, Farmer, PowerWindow
from fairflow.network import generate_network
from fairflow.registry import FarmRegistry
from fairflow.scenarios import (
    Outage,
    Shortage,
    apply_outage,
    apply_shortage,
    plan_cycle,
    run_cycle,
)
from fairflow.scheduler import schedule

HORIZON = DEFAULT_CONFIG.cycle_days * MINUTES_PER_DAY


def _farmer(fid: str = "F01", **overrides) -> Farmer:
    base = dict(
        farmer_id=fid,
        name=f"Farmer {fid}",
        area_ha=1.0,
        crop="wheat",
        stage="mid_season",
        soil_moisture=0.2,
        position=0.5,
        conveyance_efficiency=0.8,
    )
    base.update(overrides)
    return Farmer(**base)


def _inp(fid: str, demand: float, essential: float, urgency: float = 1.0, under: float = 0.0):
    return AllocationInput(fid, demand, essential, urgency, under)


def _positions(farmers) -> dict[str, float]:
    return {f.farmer_id: f.position for f in farmers}


@pytest.fixture
def network() -> list[Farmer]:
    return generate_network(42, 12)


@pytest.fixture
def baseline(network):
    ledger = AllocationLedger()
    result = run_cycle(network, DEFAULT_CONFIG, ledger, "C1")
    return result, ledger


# --------------------------------------------------------------------------- allocation edge cases


def test_zero_capacity_allocates_zero_to_everyone():
    inputs = [_inp("A", 100, 50), _inp("B", 200, 80, urgency=1.6)]
    for cap in (CapacityInputs(0, 500), CapacityInputs(500, 0), CapacityInputs(500, 500, 0)):
        result = allocate(inputs, cap)
        assert result.capacity == 0
        assert all(a.total == 0 and a.tier1 == 0 and a.tier2 == 0 for a in result.allocations)


def test_zero_capacity_cycle_flags_no_water(network):
    cfg = dataclasses.replace(DEFAULT_CONFIG, available_water=0.0)
    result = plan_cycle(network, cfg, AllocationLedger(), "C0")
    assert result.no_water
    assert all(v == 0 for v in result.totals().values())
    assert result.schedule.slots == ()


def test_zero_water_demand_allocates_zero():
    inputs = [_inp("A", 0, 0), _inp("B", 0, 0, urgency=1.6)]
    result = allocate(inputs, CapacityInputs(1000, 1000))
    assert all(a.total == 0 for a in result.allocations)
    assert result.binding_constraint == BINDING_DEMAND_MET


def test_zero_et0_cycle_has_zero_demand_and_zero_allocation(network):
    cfg = dataclasses.replace(DEFAULT_CONFIG, et0_mm_per_day=0.0)
    result = plan_cycle(network, cfg, AllocationLedger(), "C0")
    assert all(d.demand == 0 and d.essential == 0 for d in result.demands.values())
    assert all(v == 0 for v in result.totals().values())
    assert result.schedule.slots == ()


def test_single_farmer_gets_min_of_capacity_and_demand():
    scarce = allocate([_inp("A", 100, 60)], CapacityInputs(40, 80))
    assert scarce.totals()["A"] == pytest.approx(40)
    assert scarce.by_farmer()["A"].tier1 == pytest.approx(40)  # below essential, all essential

    mid = allocate([_inp("A", 100, 60)], CapacityInputs(80, 90))
    assert mid.totals()["A"] == pytest.approx(80)
    assert mid.by_farmer()["A"].tier1 == pytest.approx(60)
    assert mid.by_farmer()["A"].tier2 == pytest.approx(20)

    ample = allocate([_inp("A", 100, 60)], CapacityInputs(500, 500))
    assert ample.totals()["A"] == pytest.approx(100)


@pytest.mark.parametrize("capacity", [30.0, 150.0, 290.0])
def test_identical_farmers_receive_identical_allocations(capacity):
    inputs = [_inp(f"F{i}", 100, 40, urgency=1.2, under=0.1) for i in range(5)]
    result = allocate(inputs, CapacityInputs(capacity, capacity))
    totals = list(result.totals().values())
    assert max(totals) - min(totals) <= EPS
    assert math.fsum(totals) == pytest.approx(capacity, abs=EPS)


def test_capacity_above_total_demand_meets_every_demand():
    inputs = [_inp("A", 100, 50), _inp("B", 250, 90, urgency=1.6, under=0.3), _inp("C", 0, 0)]
    result = allocate(inputs, CapacityInputs(10_000, 9_000, 8_000))
    for a in result.allocations:
        assert a.total == pytest.approx(a.demand)
        assert a.tier1 == pytest.approx(a.essential)
    assert result.binding_constraint == BINDING_DEMAND_MET


# --------------------------------------------------------------------------- scheduling edge cases


def test_no_power_window_produces_no_slots():
    allocations = {"A": 120.0, "B": 0.0, "C": 45.5}
    result = schedule(allocations, {"A": 1.0, "B": 1.0, "C": 2.0}, 90.0, [])
    assert result.slots == ()
    assert dict(result.unscheduled) == allocations


def test_no_power_window_cycle_has_zero_delivery_capacity(network):
    cfg = dataclasses.replace(DEFAULT_CONFIG, windows=())
    result = plan_cycle(network, cfg, AllocationLedger(), "C0")
    assert result.allocation.capacity == 0
    assert result.schedule.slots == ()
    assert all(v == 0 for v in result.totals().values())


@pytest.mark.parametrize("rate", [0.0, -5.0])
def test_non_positive_pump_rate_produces_no_slots(rate):
    allocations = {"A": 120.0, "B": 30.0}
    result = schedule(allocations, {"A": 1.0, "B": 1.0}, rate, [PowerWindow(0, 600)])
    assert result.slots == ()
    assert dict(result.unscheduled) == allocations


# --------------------------------------------------------------------------- outage edge cases


def test_outage_covering_all_remaining_time_records_only_delivered(baseline):
    base, ledger = baseline
    first = base.schedule.slots[0]
    outage = Outage(first.start + 30.0, HORIZON)  # 30 minutes of pumping, then no power
    before = ledger.records()

    revised = apply_outage(base, outage, ledger)

    rate = DEFAULT_CONFIG.pump_rate_m3_per_h
    assert revised.revised_capacity == 0
    assert all(s.end <= outage.start for s in revised.schedule.slots)
    assert math.fsum(revised.delivered.values()) == pytest.approx(rate * 30 / 60)

    added = ledger.records()[len(before):]
    assert ledger.records()[: len(before)] == before
    assert len(added) == len(base.demands)
    assert all(r.revision == 2 for r in added)
    for r in added:
        assert r.allocated == pytest.approx(revised.delivered[r.farmer_id], abs=EPS)


@pytest.mark.parametrize("start,end", [(600.0, 600.0), (900.0, 400.0)])
def test_invalid_outage_interval_is_rejected_without_changes(baseline, start, end):
    base, ledger = baseline
    before = ledger.records()
    slots_before = base.schedule.slots
    with pytest.raises(ValidationError) as err:
        apply_outage(base, Outage(start, end), ledger)
    assert err.value.field == "outage"
    assert ledger.records() == before
    assert base.schedule.slots == slots_before


# --------------------------------------------------------------------------- registry and demand


def test_stage_advance_at_final_stage_fails_and_keeps_farmer():
    registry = FarmRegistry()
    farmer = _farmer(stage=STAGES[-1])
    registry.add(farmer)
    with pytest.raises(ValidationError) as err:
        registry.advance_stage(farmer.farmer_id)
    assert err.value.field == "stage"
    assert registry.get(farmer.farmer_id) == farmer


def test_zero_demand_when_soil_covers_evapotranspiration():
    # wheat initial kc 0.30 -> 0.30 * 6.0 * 14 = 25.2 mm; soil 0.5 * 100 mm = 50 mm.
    farmer = _farmer(stage="initial", soil_moisture=0.5)
    demand = compute_demand(farmer, DEFAULT_CONFIG)
    assert demand.demand == 0
    assert demand.essential == 0


def test_soil_exactly_covering_evapotranspiration_gives_zero_demand():
    # 0.30 * 6.0 * 14 = 25.2 mm of crop ET equals soil 0.252 * 100 mm.
    farmer = _farmer(stage="initial", soil_moisture=0.252)
    assert compute_demand(farmer, DEFAULT_CONFIG).demand == pytest.approx(0.0, abs=EPS)


# --------------------------------------------------------------------------- shortage


def test_full_shortage_yields_zero_capacity_and_no_water_flag(network):
    ledger = AllocationLedger()
    result = apply_shortage(network, DEFAULT_CONFIG, Shortage(100, 100), ledger, "S1")
    assert result.allocation.capacity == 0
    assert result.no_water
    assert all(v == 0 for v in result.totals().values())
    assert result.schedule.slots == ()
    for fid, d in result.demands.items():
        assert result.essential_shortfall[fid] == pytest.approx(d.essential)
    assert len(ledger.records()) == len(network)


# --------------------------------------------------------------------------- comparison


def test_comparison_of_different_farmer_sets_fails(network):
    before = plan_cycle(network, DEFAULT_CONFIG, AllocationLedger(), "C1")
    after = plan_cycle(network[:-1], DEFAULT_CONFIG, AllocationLedger(), "C2")
    with pytest.raises(ComparisonError):
        compare(before, after, _positions(network))


def test_metric_fields_are_reported_with_valid_values(baseline, network):
    base, _ = baseline
    metrics = compute_metrics(base, _positions(network))
    ids = {f.farmer_id for f in network}

    assert set(metrics.allocation) == ids
    assert set(metrics.satisfaction) == ids
    for fid in ids:
        assert metrics.allocation[fid] == pytest.approx(base.totals()[fid])
        assert 0 <= metrics.satisfaction[fid] <= 1
    assert 0 <= metrics.demand_satisfaction <= 1
    assert metrics.utilization == pytest.approx(1.0)  # scarce: all Capacity is used
    assert 1 / len(ids) <= metrics.fairness_index <= 1
    assert metrics.min_satisfaction == pytest.approx(min(metrics.satisfaction.values()))
    assert -1 <= metrics.head_tail_gap <= 1

    total_demand = math.fsum(d.demand for d in base.demands.values())
    assert metrics.demand_satisfaction == pytest.approx(base.allocation.total_allocated / total_demand)


# --------------------------------------------------------------------------- catalogue and default config


def test_catalogue_value_ranges():
    assert set(CATALOGUE) == {"wheat", "maize", "tomato", "cotton", "onion", "chickpea"}
    for crop, stages in CATALOGUE.items():
        assert tuple(stages) == STAGES, crop
        for params in stages.values():
            assert params.kc > 0
            assert 0 <= params.essential_fraction <= 1
            assert params.urgency >= 1


def test_default_config_is_scarce_for_default_network(network):
    cfg = resolve_config(None)
    assert cfg == DEFAULT_CONFIG
    assert cfg.cycle_days == 14
    assert cfg.et0_mm_per_day == 6.0

    demands = compute_demands(network, cfg)
    total_demand = math.fsum(d.demand for d in demands.values())

    result = plan_cycle(network, None, AllocationLedger(), "C1")
    assert result.allocation.capacity == pytest.approx(7500.0)
    assert total_demand > result.allocation.capacity
    assert result.allocation.binding_constraint == BINDING_EXTRACTION
    assert result.allocation.total_allocated == pytest.approx(7500.0, abs=EPS)


# --------------------------------------------------------------------------- explanation text


def _assert_keywords(text: str, constraint_phrase: str) -> None:
    lowered = text.lower()
    for word in ("demand", "urgency", "history"):
        assert word in lowered, (word, text)
    assert constraint_phrase in text, text


def test_explanation_text_names_all_factors_under_scarcity(baseline):
    base, ledger = baseline
    scores = ledger.under_service_scores(sorted(base.demands))
    explanations = explain(base, scores, cycles_considered=1)
    assert set(explanations) == set(base.demands)
    for e in explanations.values():
        _assert_keywords(e.text, "Extraction_Limit")
        assert e.farmer_id in e.text


def test_explanation_text_reports_history_after_an_under_served_cycle(network, baseline):
    _, ledger = baseline
    second = run_cycle(network, DEFAULT_CONFIG, ledger, "C2")
    explanations = explain(second, second.under_service, cycles_considered=1)
    boosted = [e for e in explanations.values() if e.under_service > 0]
    assert boosted, "expected some Farmers to be under-served after cycle C1"
    for e in boosted:
        _assert_keywords(e.text, "Extraction_Limit")
        assert "under-served" in e.text
        assert "1 cycles" in e.text
        assert f"{round(e.history_boost_pct, 1):.1f}%" in e.text


def test_explanation_text_when_demand_is_fully_met(network):
    cfg = CycleConfig(
        cycle_days=DEFAULT_CONFIG.cycle_days,
        et0_mm_per_day=DEFAULT_CONFIG.et0_mm_per_day,
        available_water=50_000.0,
        extraction_limit=50_000.0,
        pump_rate_m3_per_h=500.0,
        windows=DEFAULT_CONFIG.windows,
    )
    result = plan_cycle(network, cfg, AllocationLedger(), "C1")
    assert result.allocation.binding_constraint == BINDING_DEMAND_MET
    for e in explain(result, {}, cycles_considered=0).values():
        _assert_keywords(e.text, "demand was fully met")
        assert e.allocated == pytest.approx(e.demand)
