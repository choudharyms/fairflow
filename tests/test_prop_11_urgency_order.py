# Feature: fairflow-irrigation-fairness, Property 11: Higher urgency never receives less
"""Property 11: for any two Farmers with equal demand, Essential_Demand and
Under_Service_Score, the Farmer with the higher Urgency_Weight receives at
least as much water (within EPS).

**Validates: Requirements 4.9**
"""

from __future__ import annotations

from hypothesis import event, given
from hypothesis import strategies as st

from fairflow.allocator import AllocationInput, allocate
from fairflow.models import EPS
from strategies import allocation_inputs, capacity_inputs, unit_interval

# Identifiers that never collide with the shared strategy's "F00", "F01", ...
ID_A = "PA"
ID_B = "PB"

urgencies = st.floats(min_value=1.0, max_value=3.0, allow_nan=False, allow_infinity=False)


@st.composite
def urgency_pairs(draw) -> tuple[AllocationInput, AllocationInput]:
    """Two inputs sharing demand, essential and under_service, with urgency_A >= urgency_B."""
    demand = draw(st.one_of(st.just(0.0), st.floats(min_value=0.0, max_value=1e4, allow_nan=False)))
    essential = demand * draw(unit_interval)
    under_service = draw(unit_interval)
    urgency_b = draw(urgencies)
    urgency_a = draw(st.one_of(st.just(urgency_b), st.floats(min_value=urgency_b, max_value=3.0, allow_nan=False)))
    a = AllocationInput(ID_A, demand, essential, urgency_a, under_service)
    b = AllocationInput(ID_B, demand, essential, urgency_b, under_service)
    return a, b


@given(
    base=st.one_of(st.just([]), allocation_inputs(max_size=10)),
    pair=urgency_pairs(),
    cap=capacity_inputs(),
)
def test_higher_urgency_never_receives_less(base, pair, cap):
    """**Validates: Requirements 4.9**"""
    a, b = pair
    event("equal urgency" if a.urgency == b.urgency else "urgency_A > urgency_B")
    totals = allocate([*base, a, b], cap).totals()
    assert totals[ID_A] >= totals[ID_B] - EPS, (totals[ID_A], totals[ID_B], a, b)
