# Feature: fairflow-irrigation-fairness, Property 17: Schedules are valid
"""Property 17: for any allocations, positive pump rate, and valid
Power_Windows, every slot lies inside one Power_Window, no two slots overlap,
each slot volume equals pump rate times duration, and each Farmer's scheduled
total is at most that Farmer's allocation plus EPS.
**Validates: Requirements 6.1, 6.2, 6.3, 6.4, 6.5**
"""

from __future__ import annotations

import math

from hypothesis import event, given
from hypothesis import strategies as st

from fairflow.models import EPS
from fairflow.scheduler import MINUTES_PER_HOUR, Slot, schedule
from strategies import farmer_id, power_windows

TIME_TOL = 1e-9

allocation_volumes = st.one_of(
    st.just(0.0),
    st.floats(min_value=0.0, max_value=1e5, allow_nan=False, allow_infinity=False),
)
pump_rates = st.floats(min_value=0.01, max_value=500.0, allow_nan=False, allow_infinity=False)
priority_values = st.floats(min_value=-10.0, max_value=10.0, allow_nan=False, allow_infinity=False)


@st.composite
def allocations_and_priorities(draw):
    """Allocations (zeros included) and priorities for a subset of the Farmers."""
    n = draw(st.integers(0, 12))
    ids = [farmer_id(i) for i in range(n)]
    allocations = {fid: draw(allocation_volumes) for fid in ids}
    with_priority = draw(st.lists(st.sampled_from(ids), unique=True)) if ids else []
    priorities = {fid: draw(priority_values) for fid in with_priority}
    return allocations, priorities


@given(
    inputs=allocations_and_priorities(),
    pump_rate=pump_rates,
    windows=power_windows(),
)
def test_schedules_are_valid(inputs, pump_rate, windows):
    allocations, priorities = inputs
    result = schedule(allocations, priorities, pump_rate, windows)
    event(f"slots={min(len(result.slots), 10)}")

    for slot in result.slots:
        # Req 6.1: each slot carries a known Farmer, start, end (end > start), volume.
        assert isinstance(slot, Slot)
        assert slot.farmer_id in allocations
        assert math.isfinite(slot.start) and math.isfinite(slot.end)
        assert slot.end > slot.start
        assert math.isfinite(slot.volume)

        # Req 6.2: the slot lies entirely inside one Power_Window.
        assert any(
            w.start - TIME_TOL <= slot.start and slot.end <= w.end + TIME_TOL for w in windows
        ), f"{slot} is not inside any of {windows}"

        # Req 6.4: volume = pump rate x duration.
        expected = pump_rate * (slot.end - slot.start) / MINUTES_PER_HOUR
        assert math.isclose(slot.volume, expected, rel_tol=1e-9, abs_tol=1e-9)

    # Req 6.3: no two slots overlap.
    ordered = sorted(result.slots, key=lambda s: (s.start, s.end))
    for prev, nxt in zip(ordered, ordered[1:]):
        assert nxt.start >= prev.end - TIME_TOL, f"{prev} overlaps {nxt}"

    # Req 6.5: scheduled total never exceeds the allocation (within EPS).
    for fid, total in result.scheduled_by_farmer().items():
        assert total <= allocations[fid] + EPS, f"{fid}: scheduled {total} > {allocations[fid]}"
