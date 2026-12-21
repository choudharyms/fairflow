"""Example tests for the Allocation_Engine (allocator.py)."""

import math

import pytest

from fairflow.allocator import (
    AllocationInput,
    CapacityInputs,
    allocate,
    compute_capacity,
    weighted_fill,
)
from fairflow.errors import ValidationError
from fairflow.models import EPS


def inp(fid, demand, essential, urgency=1.0, under_service=0.0):
    return AllocationInput(fid, demand, essential, urgency, under_service)


def caps(capacity):
    return CapacityInputs(available_water=capacity, extraction_limit=capacity)


def test_compute_capacity_is_minimum_of_limits():
    assert compute_capacity(CapacityInputs(900.0, 750.0)) == 750.0
    assert compute_capacity(CapacityInputs(900.0, 750.0, 700.0)) == 700.0
    assert compute_capacity(CapacityInputs(600.0, 750.0, None)) == 600.0


@pytest.mark.parametrize(
    "limits, expected",
    [
        (CapacityInputs(900.0, 750.0, 800.0), "extraction_limit"),
        (CapacityInputs(700.0, 750.0, 800.0), "available_water"),
        (CapacityInputs(900.0, 750.0, 600.0), "delivery_capacity"),
        (CapacityInputs(750.0, 750.0, 750.0), "extraction_limit"),
        (CapacityInputs(5000.0, 5000.0), "demand_fully_met"),
    ],
)
def test_binding_constraint(limits, expected):
    result = allocate([inp("A", 1000.0, 400.0), inp("B", 500.0, 200.0)], limits)
    assert result.binding_constraint == expected


def test_zero_capacity_allocates_zero():
    result = allocate([inp("A", 100.0, 50.0), inp("B", 80.0, 20.0)], caps(0.0))
    assert result.capacity == 0.0
    assert all(a.total == 0.0 and a.tier1 == 0.0 and a.tier2 == 0.0 for a in result.allocations)


def test_zero_demand_allocates_zero():
    result = allocate([inp("A", 0.0, 0.0), inp("B", 0.0, 0.0)], caps(500.0))
    assert all(a.total == 0.0 for a in result.allocations)
    assert result.binding_constraint == "demand_fully_met"


def test_capacity_above_total_demand_meets_every_demand():
    result = allocate([inp("A", 100.0, 50.0), inp("B", 80.0, 20.0, urgency=1.6)], caps(1000.0))
    assert result.totals() == {"A": 100.0, "B": 80.0}
    for a in result.allocations:
        assert a.tier1 == a.essential
        assert a.tier1 + a.tier2 == pytest.approx(a.total)


def test_scarce_capacity_serves_essential_only():
    # Total essential is 70, Capacity is 35: nothing goes beyond essential.
    result = allocate([inp("A", 100.0, 50.0), inp("B", 80.0, 20.0)], caps(35.0))
    by = result.by_farmer()
    assert math.isclose(result.total_allocated, 35.0, abs_tol=EPS)
    for a in result.allocations:
        assert a.tier2 == 0.0
        assert a.total <= a.essential
    # Equal priority gives equal fraction of essential need.
    assert by["A"].total / 50.0 == pytest.approx(by["B"].total / 20.0)


def test_essential_met_before_extra():
    result = allocate([inp("A", 100.0, 50.0), inp("B", 80.0, 20.0)], caps(120.0))
    by = result.by_farmer()
    assert by["A"].tier1 == 50.0 and by["B"].tier1 == 20.0
    assert math.isclose(result.total_allocated, 120.0, abs_tol=EPS)
    # Remaining 50 split in proportion to remaining need (50 and 60) with equal priority.
    assert by["A"].tier2 / 50.0 == pytest.approx(by["B"].tier2 / 60.0)


def test_single_farmer_receives_min_of_capacity_and_demand():
    assert allocate([inp("A", 100.0, 40.0)], caps(60.0)).totals()["A"] == pytest.approx(60.0)
    assert allocate([inp("A", 100.0, 40.0)], caps(160.0)).totals()["A"] == 100.0


def test_identical_farmers_receive_identical_allocations():
    inputs = [inp(f"F{i}", 100.0, 40.0, 1.2, 0.1) for i in range(5)]
    totals = allocate(inputs, caps(230.0)).totals()
    assert len(set(totals.values())) == 1
    assert math.fsum(totals.values()) == pytest.approx(230.0)


def test_urgency_and_history_raise_allocation():
    base = [inp("A", 100.0, 40.0, urgency=1.0), inp("B", 100.0, 40.0, urgency=1.6)]
    totals = allocate(base, caps(60.0)).totals()
    assert totals["B"] > totals["A"]
    hist = [inp("A", 100.0, 40.0, under_service=0.0), inp("B", 100.0, 40.0, under_service=0.3)]
    totals = allocate(hist, caps(150.0)).totals()
    assert totals["B"] > totals["A"]
    # history_boost = 0 disables history weighting.
    totals = allocate(hist, caps(150.0), history_boost=0.0).totals()
    assert totals["A"] == pytest.approx(totals["B"])


def test_priority_formula():
    result = allocate([inp("A", 10.0, 5.0, urgency=1.6, under_service=0.25)], caps(5.0), history_boost=2.0)
    assert result.allocations[0].priority == pytest.approx(1.6 * (1 + 2.0 * 0.25))


def test_result_is_independent_of_input_order():
    inputs = [inp("C", 300.0, 90.0, 1.6, 0.2), inp("A", 100.0, 50.0), inp("B", 80.0, 20.0, 1.2, 0.5)]
    forward = allocate(inputs, caps(250.0))
    backward = allocate(list(reversed(inputs)), caps(250.0))
    assert forward == backward
    assert [a.farmer_id for a in forward.allocations] == ["A", "B", "C"]


def test_weighted_fill_saturates_small_caps_and_shares_rest():
    out = weighted_fill(100.0, {"A": 10.0, "B": 100.0, "C": 100.0}, {"A": 1.0, "B": 1.0, "C": 1.0})
    assert out == {"A": 10.0, "B": pytest.approx(45.0), "C": pytest.approx(45.0)}


def test_weighted_fill_ignores_zero_cap_and_zero_budget():
    assert weighted_fill(50.0, {"A": 0.0, "B": 20.0}, {"A": 1.0, "B": 1.0}) == {"A": 0.0, "B": 20.0}
    assert weighted_fill(0.0, {"A": 5.0}, {"A": 1.0}) == {"A": 0.0}


@pytest.mark.parametrize(
    "inputs, limits, field",
    [
        ([inp("A", -1.0, 0.0)], caps(10.0), "demand"),
        ([inp("A", 10.0, -1.0)], caps(10.0), "essential"),
        ([inp("A", 10.0, 11.0)], caps(10.0), "essential"),
        ([inp("A", 10.0, 5.0, urgency=0.0)], caps(10.0), "urgency"),
        ([inp("A", 10.0, 5.0, under_service=1.5)], caps(10.0), "under_service"),
        ([inp("A", 10.0, 5.0), inp("A", 5.0, 1.0)], caps(10.0), "farmer_id"),
        ([inp("A", 10.0, 5.0)], CapacityInputs(-1.0, 10.0), "available_water"),
        ([inp("A", 10.0, 5.0)], CapacityInputs(10.0, -1.0), "extraction_limit"),
        ([inp("A", 10.0, 5.0)], CapacityInputs(10.0, 10.0, -5.0), "delivery_capacity"),
        ([inp("A", float("nan"), 0.0)], caps(10.0), "demand"),
    ],
)
def test_invalid_inputs_raise_validation_error(inputs, limits, field):
    with pytest.raises(ValidationError) as exc:
        allocate(inputs, limits)
    assert exc.value.field == field


def test_negative_history_boost_rejected():
    with pytest.raises(ValidationError) as exc:
        allocate([inp("A", 10.0, 5.0)], caps(10.0), history_boost=-1.0)
    assert exc.value.field == "history_boost"
