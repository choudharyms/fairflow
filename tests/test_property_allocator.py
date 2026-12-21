"""Property tests for allocation constraints and fairness behavior."""
from __future__ import annotations

import math

import pytest
from hypothesis import given, strategies as st

from fairflow.allocator import AllocationInput, CapacityInputs, allocate, compute_capacity
from fairflow.models import EPS
from strategies import allocation_inputs, capacity_inputs, unit_interval, volumes


# Feature: fairflow-irrigation-fairness, Property 7: Allocation respects Capacity and demand
@given(inputs=allocation_inputs(), cap=capacity_inputs())
def test_allocation_respects_capacity_and_demand(inputs, cap: CapacityInputs) -> None:
    result = allocate(inputs, cap)
    capacity = compute_capacity(cap)
    total_demand = math.fsum(item.demand for item in inputs)

    assert result.capacity == capacity
    assert result.total_allocated <= capacity + EPS
    assert result.total_allocated == pytest.approx(
        min(capacity, total_demand), rel=0.0, abs=EPS
    )
    for item in result.allocations:
        assert 0.0 <= item.total <= item.demand + EPS


# Feature: fairflow-irrigation-fairness, Property 8: Essential needs come first
@given(inputs=allocation_inputs(), cap=capacity_inputs())
def test_essential_needs_are_served_before_extra_demand(inputs, cap: CapacityInputs) -> None:
    result = allocate(inputs, cap)
    total_essential = math.fsum(item.essential for item in inputs)

    if result.capacity < total_essential:
        for item in result.allocations:
            assert item.total <= item.essential + EPS
    else:
        for item in result.allocations:
            assert item.total >= item.essential - EPS


# Feature: fairflow-irrigation-fairness, Property 9: Allocation is independent of input order
@given(inputs=allocation_inputs(), cap=capacity_inputs(), data=st.data())
def test_allocation_is_independent_of_input_order(inputs, cap: CapacityInputs, data) -> None:
    permutation = list(data.draw(st.permutations(inputs)))

    forward = allocate(inputs, cap)
    reordered = allocate(permutation, cap)

    assert forward.capacity == reordered.capacity
    assert forward.binding_constraint == reordered.binding_constraint
    assert forward.totals() == pytest.approx(reordered.totals(), rel=0.0, abs=EPS)


@st.composite
def _ordered_nonnegative_pair(draw):
    left = draw(volumes)
    right = draw(volumes)
    return min(left, right), max(left, right)


# Feature: fairflow-irrigation-fairness, Property 10: Allocation is monotone in Capacity
@given(inputs=allocation_inputs(), capacities=_ordered_nonnegative_pair())
def test_allocation_is_monotone_in_capacity(inputs, capacities: tuple[float, float]) -> None:
    lower, higher = capacities
    low_result = allocate(inputs, CapacityInputs(lower, lower))
    high_result = allocate(inputs, CapacityInputs(higher, higher))

    for farmer_id, low_total in low_result.totals().items():
        assert high_result.totals()[farmer_id] >= low_total - EPS


# Feature: fairflow-irrigation-fairness, Property 11: Higher urgency never receives less
@given(
    demand=volumes,
    essential_fraction=unit_interval,
    urgency_pair=st.tuples(
        st.floats(min_value=1.0, max_value=3.0, allow_nan=False, allow_infinity=False),
        st.floats(min_value=1.0, max_value=3.0, allow_nan=False, allow_infinity=False),
    ),
    under_service=unit_interval,
    capacity=volumes,
)
def test_higher_urgency_never_receives_less(
    demand: float,
    essential_fraction: float,
    urgency_pair: tuple[float, float],
    under_service: float,
    capacity: float,
) -> None:
    low_urgency, high_urgency = sorted(urgency_pair)
    essential = demand * essential_fraction
    inputs = [
        AllocationInput("low", demand, essential, low_urgency, under_service),
        AllocationInput("high", demand, essential, high_urgency, under_service),
    ]

    result = allocate(inputs, CapacityInputs(capacity, capacity))

    assert result.totals()["high"] >= result.totals()["low"] - EPS


# Feature: fairflow-irrigation-fairness, Property 12: Historical under-service raises priority
@given(
    demand=volumes,
    essential_fraction=unit_interval,
    under_service_pair=st.tuples(unit_interval, unit_interval),
    urgency=st.floats(min_value=1.0, max_value=3.0, allow_nan=False, allow_infinity=False),
    capacity=volumes,
)
def test_higher_under_service_score_never_receives_less(
    demand: float,
    essential_fraction: float,
    under_service_pair: tuple[float, float],
    urgency: float,
    capacity: float,
) -> None:
    lower_score, higher_score = sorted(under_service_pair)
    essential = demand * essential_fraction
    inputs = [
        AllocationInput("low", demand, essential, urgency, lower_score),
        AllocationInput("high", demand, essential, urgency, higher_score),
    ]

    result = allocate(inputs, CapacityInputs(capacity, capacity))

    assert result.totals()["high"] >= result.totals()["low"] - EPS
