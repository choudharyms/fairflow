# Feature: fairflow-irrigation-fairness, Property 12: Historical under-service raises priority
"""Property 12: Historical under-service raises priority.

For any two Farmers with equal demand, essential demand, and Urgency_Weight,
the Farmer with the higher Under_Service_Score receives at least as much water.

**Validates: Requirements 5.6**
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from fairflow.allocator import AllocationInput, allocate
from fairflow.models import EPS
from strategies import allocation_inputs, capacity_inputs, unit_interval

history_boosts = st.one_of(
    st.just(0.0),
    st.just(2.0),
    st.floats(min_value=0.0, max_value=10.0, allow_nan=False, allow_infinity=False),
)


@st.composite
def history_pairs(draw):
    """Two AllocationInputs equal in demand, essential and urgency.

    ``PA`` has an Under_Service_Score at least as high as ``PB``.
    """
    demand = draw(st.one_of(st.just(0.0), st.floats(min_value=0.0, max_value=1e4, allow_nan=False)))
    essential = demand * draw(unit_interval)
    urgency = draw(st.floats(min_value=1.0, max_value=3.0, allow_nan=False))
    u_low, u_high = sorted((draw(unit_interval), draw(unit_interval)))
    a = AllocationInput("PA", demand, essential, urgency, u_high)
    b = AllocationInput("PB", demand, essential, urgency, u_low)
    return a, b


@given(
    base=allocation_inputs(min_size=0, max_size=10),
    pair=history_pairs(),
    cap=capacity_inputs(),
    history_boost=history_boosts,
)
def test_higher_under_service_gets_at_least_as_much(base, pair, cap, history_boost):
    a, b = pair
    assert a.under_service >= b.under_service

    result = allocate([*base, a, b], cap, history_boost=history_boost)
    totals = result.totals()

    assert totals["PA"] >= totals["PB"] - EPS
