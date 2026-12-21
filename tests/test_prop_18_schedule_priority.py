# Feature: fairflow-irrigation-fairness, Property 18: Higher-priority Farmers are scheduled earlier
"""Property 18: for any allocations and priorities, the first slot of a Farmer
that comes earlier in ``(-priority, farmer_id)`` order starts no later than the
first slot of a Farmer that comes later. A Farmer missing from the priorities
has priority 0. Only Farmers that received at least one slot are compared.
**Validates: Requirements 6.6**
"""

from __future__ import annotations

from hypothesis import event, given
from hypothesis import strategies as st

from fairflow.scheduler import schedule
from strategies import farmer_id, power_windows

allocation_volumes = st.one_of(
    st.just(0.0),
    st.floats(min_value=0.0, max_value=1e4, allow_nan=False, allow_infinity=False),
)
pump_rates = st.floats(min_value=0.01, max_value=500.0, allow_nan=False, allow_infinity=False)
# A small integer pool makes priority ties common; the float range covers the rest.
priority_values = st.one_of(
    st.sampled_from([-1.0, 0.0, 1.0, 2.0]),
    st.floats(min_value=-10.0, max_value=10.0, allow_nan=False, allow_infinity=False),
)


@st.composite
def allocations_and_priorities(draw):
    """Allocations keyed in shuffled order, with priorities for a subset of the Farmers."""
    # At least two Farmers so there is a pair to compare.
    indices = draw(st.lists(st.integers(0, 99), unique=True, min_size=2, max_size=12))
    ids = [farmer_id(i) for i in indices]
    ids = draw(st.permutations(ids))  # insertion order must not affect the tie-break
    allocations = {fid: draw(allocation_volumes) for fid in ids}
    with_priority = draw(st.lists(st.sampled_from(ids), unique=True))
    priorities = {fid: draw(priority_values) for fid in with_priority}
    return allocations, priorities


@given(
    inputs=allocations_and_priorities(),
    pump_rate=pump_rates,
    windows=power_windows(min_size=1),
)
def test_higher_priority_farmers_are_scheduled_earlier(inputs, pump_rate, windows):
    allocations, priorities = inputs
    result = schedule(allocations, priorities, pump_rate, windows)

    first_start: dict[str, float] = {}
    for slot in result.slots:
        first_start[slot.farmer_id] = min(slot.start, first_start.get(slot.farmer_id, slot.start))

    scheduled = sorted(first_start, key=lambda fid: (-priorities.get(fid, 0.0), fid))
    event(f"scheduled farmers={min(len(scheduled), 10)}")
    if len({priorities.get(fid, 0.0) for fid in scheduled}) < len(scheduled):
        event("priority tie among scheduled farmers")

    for earlier, later in zip(scheduled, scheduled[1:]):
        assert first_start[earlier] <= first_start[later], (
            f"{earlier} (priority {priorities.get(earlier, 0.0)}) starts at {first_start[earlier]}, "
            f"after {later} (priority {priorities.get(later, 0.0)}) at {first_start[later]}"
        )
