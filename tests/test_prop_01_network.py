# Feature: fairflow-irrigation-fairness, Property 1: Generated networks are valid and diverse
"""Property 1: Generated networks are valid and diverse.

**Validates: Requirements 1.1, 1.4, 1.5**
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from fairflow.network import generate_network
from fairflow.registry import validate_farmer

seeds = st.integers(min_value=-(2**63), max_value=2**63 - 1)
counts = st.integers(min_value=10, max_value=40)


def _segment(position: float) -> str:
    if position < 1 / 3:
        return "head"
    if position < 2 / 3:
        return "middle"
    return "tail"


@given(seed=seeds, count=counts)
def test_generated_networks_are_valid_and_diverse(seed: int, count: int) -> None:
    farmers = generate_network(seed, count)

    # Req 1.1: exactly `count` Farmers with unique identifiers.
    assert len(farmers) == count
    ids = [f.farmer_id for f in farmers]
    assert len(set(ids)) == count

    # Req 1.1: every Farmer passes registry validation (raises on failure).
    for farmer in farmers:
        validate_farmer(farmer)

    # Req 1.4: at least three distinct crops.
    assert len({f.crop for f in farmers}) >= 3

    # Req 1.5: head, middle, and tail segments are all populated.
    assert {_segment(f.position) for f in farmers} == {"head", "middle", "tail"}
