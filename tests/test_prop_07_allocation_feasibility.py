# Feature: fairflow-irrigation-fairness, Property 7: Allocation respects Capacity and demand
"""Property 7: for any valid allocation inputs and capacity inputs, Capacity
equals the minimum of the configured limits, the total allocation is at most
Capacity, every allocation lies between 0 and that Farmer's demand, and the
total equals ``min(Capacity, total demand)`` within EPS. A shortage scenario
likewise never allocates more than the reduced Capacity.

Tolerance: the shared strategies bound every volume (limits <= 1e5 m3, demands
<= 1e4 m3 for at most 15 Farmers, Delivery_Capacity <= 3.6e5 m3), so double
precision rounding stays around 1e-10 m3 and the absolute EPS (1e-6 m3) from
the requirements is used without scaling.

**Validates: Requirements 4.1, 4.2, 4.3, 4.4, 8.3**
"""

from __future__ import annotations

import math

from hypothesis import given
from hypothesis import strategies as st

from fairflow.allocator import allocate, compute_capacity
from fairflow.config import DEFAULT_CONFIG
from fairflow.ledger import AllocationLedger
from fairflow.models import EPS
from fairflow.network import MIN_FARMERS, generate_network
from fairflow.scenarios import Shortage, apply_shortage
from fairflow.scheduler import delivery_capacity
from strategies import allocation_inputs, capacity_inputs, cycle_configs


def _expected_capacity(cap) -> float:
    limits = [cap.available_water, cap.extraction_limit]
    if cap.delivery_capacity is not None:
        limits.append(cap.delivery_capacity)
    return min(limits)


@given(inputs=allocation_inputs(), cap=capacity_inputs())
def test_allocation_respects_capacity_and_demand(inputs, cap):
    """**Validates: Requirements 4.1, 4.2, 4.3, 4.4**"""
    expected_capacity = _expected_capacity(cap)

    # Req 4.1: Capacity is the minimum of the configured limits.
    assert compute_capacity(cap) == expected_capacity
    result = allocate(inputs, cap)
    assert result.capacity == expected_capacity

    totals = result.totals()
    assert set(totals) == {i.farmer_id for i in inputs}

    # Req 4.3: 0 <= allocation <= demand for every Farmer.
    for item in inputs:
        assert 0.0 <= totals[item.farmer_id] <= item.demand

    # Req 4.2: total allocation never exceeds Capacity.
    total = result.total_allocated
    assert total <= expected_capacity + EPS

    # Req 4.4: total equals min(Capacity, total demand) within EPS.
    total_demand = math.fsum(i.demand for i in inputs)
    assert abs(total - min(expected_capacity, total_demand)) <= EPS


percentages = st.floats(min_value=0.0, max_value=100.0, allow_nan=False, allow_infinity=False)


@given(
    seed=st.integers(min_value=0, max_value=2**31 - 1),
    cfg=st.one_of(st.just(DEFAULT_CONFIG), cycle_configs()),
    available_pct=percentages,
    extraction_pct=percentages,
)
def test_shortage_allocation_within_reduced_capacity(seed, cfg, available_pct, extraction_pct):
    """**Validates: Requirements 8.3**"""
    # The smallest allowed network keeps this scenario-level test cheap.
    farmers = generate_network(seed, count=MIN_FARMERS)
    shortage = Shortage(available_reduction_pct=available_pct, extraction_reduction_pct=extraction_pct)

    result = apply_shortage(farmers, cfg, shortage, AllocationLedger(), "shortage-1")

    reduced_capacity = min(
        cfg.available_water * (1 - available_pct / 100),
        cfg.extraction_limit * (1 - extraction_pct / 100),
        delivery_capacity(cfg.pump_rate_m3_per_h, cfg.windows),
    )
    assert abs(result.allocation.capacity - reduced_capacity) <= EPS
    assert result.allocation.total_allocated <= reduced_capacity + EPS
