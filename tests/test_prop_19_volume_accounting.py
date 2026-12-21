# Feature: fairflow-irrigation-fairness, Property 19: Scheduled and unscheduled volumes account for the allocation
"""Property 19: Scheduled and unscheduled volumes account for the allocation.

For any allocations, pump rate, and Power_Windows, each Farmer's scheduled
volume plus unscheduled volume equals the allocation within EPS, and when the
total allocation is at most the Delivery_Capacity every unscheduled volume is 0.

**Validates: Requirements 6.7, 6.8**
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from fairflow.models import EPS
from fairflow.scheduler import delivery_capacity, schedule
from strategies import farmer_id, power_windows, unit_interval, volumes

pump_rates = st.one_of(
    st.just(0.0),
    st.floats(min_value=0.0, max_value=500.0, allow_nan=False, allow_infinity=False),
)


@st.composite
def allocation_maps(draw, min_size: int = 0, max_size: int = 10) -> dict[str, float]:
    n = draw(st.integers(min_size, max_size))
    return {farmer_id(i): draw(st.one_of(st.just(0.0), volumes)) for i in range(n)}


@st.composite
def priority_maps(draw, farmer_ids: list[str]) -> dict[str, float]:
    # Some Farmers are left out to exercise the default priority of 0.
    return {
        fid: draw(st.floats(min_value=0.0, max_value=10.0, allow_nan=False))
        for fid in farmer_ids
        if draw(st.booleans())
    }


def _assert_accounts(allocations: dict[str, float], result) -> None:
    scheduled = result.scheduled_by_farmer()
    assert set(result.unscheduled) == set(allocations)
    assert set(scheduled) <= set(allocations)
    for fid, allocated in allocations.items():
        total = scheduled.get(fid, 0.0) + result.unscheduled[fid]
        assert abs(total - allocated) <= EPS, (fid, allocated, scheduled.get(fid, 0.0), result.unscheduled[fid])
        assert result.unscheduled[fid] >= 0.0


@given(data=st.data(), allocations=allocation_maps(), rate=pump_rates, windows=power_windows())
def test_scheduled_plus_unscheduled_equals_allocation(data, allocations, rate, windows):
    priorities = data.draw(priority_maps(list(allocations)))
    result = schedule(allocations, priorities, rate, windows)

    _assert_accounts(allocations, result)

    # Req 6.9: no pump or no windows means nothing is scheduled.
    if rate <= 0 or not windows:
        assert result.slots == ()
        for fid, allocated in allocations.items():
            assert abs(result.unscheduled[fid] - allocated) <= EPS

    # Req 6.8: everything fits when the total is within the Delivery_Capacity.
    if sum(allocations.values()) <= delivery_capacity(rate, windows):
        assert all(v <= EPS for v in result.unscheduled.values()), result.unscheduled


@given(
    data=st.data(),
    allocations=allocation_maps(min_size=1),
    rate=st.floats(min_value=0.01, max_value=500.0, allow_nan=False),
    windows=power_windows(min_size=1),
    fill=st.one_of(st.just(1.0), unit_interval),
)
def test_allocations_within_capacity_are_fully_scheduled(data, allocations, rate, windows, fill):
    """Scale allocations so their total is ``fill`` x Delivery_Capacity (1.0 = exactly full)."""
    capacity = delivery_capacity(rate, windows)
    total = sum(allocations.values())
    if total > 0:
        scaled = {fid: v * fill * capacity / total for fid, v in allocations.items()}
    else:
        scaled = dict(allocations)
    priorities = data.draw(priority_maps(list(scaled)))

    result = schedule(scaled, priorities, rate, windows)

    _assert_accounts(scaled, result)
    for fid, left in result.unscheduled.items():
        assert left <= EPS, (fid, left, scaled[fid], capacity)


def test_zero_pump_rate_leaves_everything_unscheduled():
    from fairflow.models import PowerWindow

    allocations = {"F00": 10.0, "F01": 0.0}
    result = schedule(allocations, {}, 0.0, [PowerWindow(0.0, 60.0)])
    assert result.slots == ()
    assert dict(result.unscheduled) == allocations


def test_empty_windows_leave_everything_unscheduled():
    allocations = {"F00": 5.0}
    result = schedule(allocations, {}, 100.0, [])
    assert result.slots == ()
    assert dict(result.unscheduled) == allocations


def test_exact_capacity_is_fully_scheduled():
    from fairflow.models import PowerWindow

    windows = [PowerWindow(0.0, 60.0), PowerWindow(120.0, 180.0)]  # 2 h at 30 m³/h = 60 m³
    allocations = {"F00": 25.0, "F01": 35.0}
    result = schedule(allocations, {"F01": 2.0}, 30.0, windows)
    _assert_accounts(allocations, result)
    assert all(v == 0.0 for v in result.unscheduled.values())
