# Feature: fairflow-irrigation-fairness, Property 8: Essential needs come first
"""Property 8: when Capacity is below total Essential_Demand, no Farmer gets more
than their Essential_Demand; when Capacity covers total Essential_Demand, every
Farmer gets at least their Essential_Demand. The same holds for the allocation
produced by a groundwater shortage scenario.

**Validates: Requirements 4.5, 4.6, 8.4**
"""

from __future__ import annotations

import math

from hypothesis import event, given
from hypothesis import strategies as st

from fairflow.allocator import allocate, compute_capacity
from fairflow.ledger import AllocationLedger
from fairflow.models import EPS
from fairflow.scenarios import Shortage, apply_shortage
from strategies import allocation_inputs, capacity_inputs, cycle_configs, farmer_lists

percentages = st.floats(min_value=0.0, max_value=100.0, allow_nan=False, allow_infinity=False)


def _check_essential_first(allocations, capacity: float) -> None:
    total_essential = math.fsum(a.essential for a in allocations)
    if capacity < total_essential:
        event("capacity < total essential")
        for a in allocations:
            assert a.total <= a.essential + EPS, (a.farmer_id, a.total, a.essential)
    else:
        event("capacity >= total essential")
        for a in allocations:
            assert a.total >= a.essential - EPS, (a.farmer_id, a.total, a.essential)


@given(inputs=allocation_inputs(), cap=capacity_inputs())
def test_allocation_serves_essential_needs_first(inputs, cap):
    """**Validates: Requirements 4.5, 4.6**"""
    result = allocate(inputs, cap)
    capacity = compute_capacity(cap)
    assert result.capacity == capacity
    _check_essential_first(result.allocations, capacity)


@given(
    farmers=farmer_lists(max_size=8),
    cfg=cycle_configs(),
    available_pct=percentages,
    extraction_pct=percentages,
)
def test_shortage_allocation_serves_essential_needs_first(farmers, cfg, available_pct, extraction_pct):
    """**Validates: Requirements 8.4, 4.5**"""
    shortage = Shortage(available_reduction_pct=available_pct, extraction_reduction_pct=extraction_pct)
    result = apply_shortage(farmers, cfg, shortage, AllocationLedger(), "shortage-1")

    # The reduced Capacity also includes the pump's Delivery_Capacity.
    reduced_capacity = result.allocation.capacity
    assert reduced_capacity <= cfg.available_water * (1 - available_pct / 100) + EPS
    assert reduced_capacity <= cfg.extraction_limit * (1 - extraction_pct / 100) + EPS

    by_farmer = result.allocation.by_farmer()
    for fid, demand in result.demands.items():
        assert by_farmer[fid].essential == demand.essential
    _check_essential_first(result.allocation.allocations, reduced_capacity)
