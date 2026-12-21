# Feature: fairflow-irrigation-fairness, Property 10: Allocation is monotone in Capacity
"""Property 10: for any valid allocation inputs and any two Capacities
``c1 <= c2``, every Farmer's allocation at ``c2`` is at least the allocation at
``c1`` (within EPS).

Capacities are drawn as fractions of total demand or total Essential_Demand in
[0, 1.5] (so both tiers and the tier boundary are exercised) or as raw volumes.
The Capacity is applied through one of the limits that make up
``min(Available_Water, Extraction_Limit[, Delivery_Capacity])``.

**Validates: Requirements 4.8**
"""
from __future__ import annotations

import math

from hypothesis import event, given
from hypothesis import strategies as st

from fairflow.allocator import CapacityInputs, allocate
from fairflow.models import EPS
from strategies import allocation_inputs, volumes

fractions = st.floats(min_value=0.0, max_value=1.5, allow_nan=False, allow_infinity=False)
LIMIT_MODES = ("both", "available_water", "extraction_limit", "delivery_capacity")


@st.composite
def capacity_value(draw, total_demand: float, total_essential: float) -> float:
    kind = draw(st.sampled_from(("demand", "essential", "raw")))
    if kind == "demand":
        return total_demand * draw(fractions)
    if kind == "essential":
        return total_essential * draw(fractions)
    return draw(volumes)


def _capacity_inputs(mode: str, c: float, slack: float) -> CapacityInputs:
    """CapacityInputs whose Capacity is exactly ``c``; other limits sit at ``slack >= c``."""
    if mode == "both":
        return CapacityInputs(available_water=c, extraction_limit=c)
    if mode == "available_water":
        return CapacityInputs(available_water=c, extraction_limit=slack)
    if mode == "extraction_limit":
        return CapacityInputs(available_water=slack, extraction_limit=c)
    return CapacityInputs(available_water=slack, extraction_limit=slack, delivery_capacity=c)


def _tier(c: float, total_demand: float, total_essential: float) -> str:
    if c < total_essential:
        return "below essential"
    if c < total_demand:
        return "between essential and demand"
    return "covers demand"


@given(data=st.data(), inputs=allocation_inputs(), mode=st.sampled_from(LIMIT_MODES))
def test_allocation_is_monotone_in_capacity(data, inputs, mode):
    """**Validates: Requirements 4.8**"""
    total_demand = math.fsum(i.demand for i in inputs)
    total_essential = math.fsum(i.essential for i in inputs)

    a = data.draw(capacity_value(total_demand, total_essential), label="capacity a")
    b = data.draw(capacity_value(total_demand, total_essential), label="capacity b")
    c1, c2 = sorted((a, b))
    slack = c2 + 1.0

    event(f"c1 {_tier(c1, total_demand, total_essential)}")
    event(f"c2 {_tier(c2, total_demand, total_essential)}")

    low = allocate(inputs, _capacity_inputs(mode, c1, slack)).totals()
    high = allocate(inputs, _capacity_inputs(mode, c2, slack)).totals()

    assert low.keys() == high.keys()
    for fid in low:
        assert high[fid] >= low[fid] - EPS, (fid, c1, c2, low[fid], high[fid])
