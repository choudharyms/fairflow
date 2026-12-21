# Feature: fairflow-irrigation-fairness, Property 9: Allocation is independent of input order
"""Property 9: Allocation is independent of input order.

For any valid allocation inputs and any permutation of them, each Farmer
receives the same allocation.

``fairflow.allocator.allocate`` sorts the inputs by ``farmer_id`` before any
arithmetic (including the ``math.fsum`` totals and ``weighted_fill``), so every
floating-point operation runs in the same order regardless of input order.
The comparison therefore uses exact equality, not a tolerance.

**Validates: Requirements 4.7**
"""

from hypothesis import given
from hypothesis import strategies as st

from fairflow.allocator import allocate
from strategies import allocation_inputs, capacity_inputs


@st.composite
def inputs_and_permutation(draw):
    inputs = draw(allocation_inputs())
    return inputs, draw(st.permutations(inputs))


@given(
    data=inputs_and_permutation(),
    cap=capacity_inputs(),
    history_boost=st.floats(min_value=0.0, max_value=5.0, allow_nan=False),
)
def test_allocation_is_independent_of_input_order(data, cap, history_boost):
    inputs, permuted = data

    original = allocate(inputs, cap, history_boost=history_boost)
    shuffled = allocate(permuted, cap, history_boost=history_boost)

    assert original.capacity == shuffled.capacity
    assert original.binding_constraint == shuffled.binding_constraint

    by_original = original.by_farmer()
    by_shuffled = shuffled.by_farmer()
    assert by_original.keys() == by_shuffled.keys()
    for fid, a in by_original.items():
        b = by_shuffled[fid]
        assert a.total == b.total, fid
        assert a.tier1 == b.tier1, fid
        assert a.tier2 == b.tier2, fid
        assert a.priority == b.priority, fid
