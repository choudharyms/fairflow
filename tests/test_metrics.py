"""Example tests for the Comparison_Engine (metrics.py)."""

from __future__ import annotations

import dataclasses
import math

import pytest

from fairflow.allocator import AllocationResult, FarmerAllocation
from fairflow.config import DEFAULT_CONFIG
from fairflow.errors import ComparisonError, ValidationError
from fairflow.ledger import AllocationLedger
from fairflow.metrics import (
    METRIC_NAMES,
    compare,
    compute_metrics,
    jain_index,
    segment_of,
)
from fairflow.models import EPS, Demand
from fairflow.network import generate_network
from fairflow.scenarios import plan_cycle


@pytest.fixture
def farmers():
    return generate_network(42, 12)


@pytest.fixture
def positions(farmers):
    return {f.farmer_id: f.position for f in farmers}


@pytest.fixture
def baseline(farmers):
    return plan_cycle(farmers, DEFAULT_CONFIG, AllocationLedger(), "C1")


def _with_allocation(template, capacity, rows):
    """A CycleResult with hand-set (farmer_id, demand, allocated) rows."""
    demands = {fid: Demand(demand=d, essential=0.0, urgency=1.0) for fid, d, _ in rows}
    allocs = tuple(
        FarmerAllocation(fid, d, 0.0, 1.0, 0.0, a, a) for fid, d, a in sorted(rows)
    )
    return dataclasses.replace(
        template,
        demands=demands,
        allocation=AllocationResult(capacity, "extraction_limit", allocs),
    )


# --------------------------------------------------------------------------- jain_index


def test_jain_index_values():
    assert jain_index([]) == 1.0
    assert jain_index([0.0, 0.0, 0.0]) == 1.0
    assert jain_index([0.5, 0.5, 0.5]) == pytest.approx(1.0)
    assert jain_index([1.0, 0.0, 0.0, 0.0]) == pytest.approx(0.25)
    assert jain_index([1.0, 0.5]) == pytest.approx(2.25 / 2.5)


def test_segment_boundaries():
    assert segment_of(0.0) == "head"
    assert segment_of(1 / 3 - 1e-9) == "head"
    assert segment_of(1 / 3) == "middle"
    assert segment_of(2 / 3) == "tail"
    assert segment_of(1.0) == "tail"


# --------------------------------------------------------------------------- compute_metrics


def test_metrics_fields_on_default_network(baseline, positions):
    m = compute_metrics(baseline, positions)
    assert set(m.allocation) == set(positions)
    assert set(m.satisfaction) == set(positions)
    total = math.fsum(m.allocation.values())
    total_demand = math.fsum(d.demand for d in baseline.demands.values())
    assert m.demand_satisfaction == pytest.approx(total / total_demand)
    assert m.utilization == pytest.approx(total / baseline.allocation.capacity)
    # The default network is scarce, so the whole Capacity is used.
    assert m.utilization == pytest.approx(1.0)
    n = len(positions)
    assert 1 / n - EPS <= m.fairness_index <= 1.0
    assert m.min_satisfaction == min(m.satisfaction.values())
    for s in m.satisfaction.values():
        assert 0.0 <= s <= 1.0


def test_hand_built_metrics(baseline):
    result = _with_allocation(
        baseline,
        capacity=200.0,
        rows=[("A", 100.0, 100.0), ("B", 100.0, 50.0), ("C", 0.0, 0.0), ("D", 200.0, 50.0)],
    )
    positions = {"A": 0.0, "B": 0.5, "C": 0.2, "D": 0.9}
    m = compute_metrics(result, positions)
    assert m.satisfaction == {"A": 1.0, "B": 0.5, "C": 1.0, "D": 0.25}
    assert m.demand_satisfaction == pytest.approx(200.0 / 400.0)
    assert m.utilization == pytest.approx(1.0)
    assert m.min_satisfaction == 0.25
    # Head = A, C (mean 1.0); tail = D (0.25).
    assert m.head_tail_gap == pytest.approx(0.75)
    assert m.fairness_index == pytest.approx(jain_index([1.0, 0.5, 1.0, 0.25]))


def test_zero_capacity_and_zero_demand(baseline):
    zero_cap = _with_allocation(baseline, 0.0, [("A", 10.0, 0.0), ("B", 10.0, 0.0)])
    m = compute_metrics(zero_cap, {"A": 0.0, "B": 1.0})
    assert m.utilization == 0.0
    assert m.demand_satisfaction == 0.0
    assert m.fairness_index == 1.0  # all ratios equal (zero)

    zero_demand = _with_allocation(baseline, 50.0, [("A", 0.0, 0.0), ("B", 0.0, 0.0)])
    m = compute_metrics(zero_demand, {"A": 0.0, "B": 1.0})
    assert m.demand_satisfaction == 1.0
    assert m.satisfaction == {"A": 1.0, "B": 1.0}
    assert m.utilization == 0.0
    assert m.head_tail_gap == 0.0


def test_head_tail_gap_zero_when_a_segment_is_empty(baseline):
    result = _with_allocation(baseline, 100.0, [("A", 100.0, 80.0), ("B", 100.0, 20.0)])
    m = compute_metrics(result, {"A": 0.1, "B": 0.5})  # no tail Farmer
    assert m.head_tail_gap == 0.0


def test_missing_position_is_rejected(baseline, positions):
    partial = dict(positions)
    partial.pop(next(iter(partial)))
    with pytest.raises(ValidationError) as exc:
        compute_metrics(baseline, partial)
    assert exc.value.field == "positions"


# --------------------------------------------------------------------------- compare


def test_compare_deltas_are_after_minus_before(farmers, baseline, positions):
    scarce_cfg = dataclasses.replace(DEFAULT_CONFIG, extraction_limit=3000.0)
    after = plan_cycle(farmers, scarce_cfg, AllocationLedger(), "C2")
    c = compare(baseline, after, positions)
    for fid in positions:
        assert c.allocation_delta[fid] == pytest.approx(c.after.allocation[fid] - c.before.allocation[fid])
        assert c.satisfaction_delta[fid] == pytest.approx(
            c.after.satisfaction[fid] - c.before.satisfaction[fid]
        )
    assert set(c.metric_delta) == set(METRIC_NAMES)
    for name in METRIC_NAMES:
        assert c.metric_delta[name] == pytest.approx(getattr(c.after, name) - getattr(c.before, name))
    assert math.fsum(c.allocation_delta.values()) < 0


def test_compare_with_itself_gives_zero_deltas(baseline, positions):
    c = compare(baseline, baseline, positions)
    assert all(v == 0 for v in c.allocation_delta.values())
    assert all(v == 0 for v in c.metric_delta.values())


def test_compare_rejects_different_farmer_sets(farmers, baseline, positions):
    other = plan_cycle(farmers[:-1], DEFAULT_CONFIG, AllocationLedger(), "C2")
    with pytest.raises(ComparisonError):
        compare(baseline, other, positions)
