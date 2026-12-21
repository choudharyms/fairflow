"""Example tests for the Scheduler (Requirement 6)."""

from __future__ import annotations

import pytest

from fairflow.errors import ValidationError
from fairflow.models import EPS
from fairflow.models import PowerWindow as ModelPowerWindow
from fairflow.scheduler import PowerWindow, Slot, delivery_capacity, schedule, validate_windows


def test_power_window_is_reexported_from_models():
    assert PowerWindow is ModelPowerWindow


def test_validate_windows_sorts_and_allows_touching_windows():
    windows = [PowerWindow(120, 180), PowerWindow(0, 60), PowerWindow(60, 120)]
    assert validate_windows(windows) == [PowerWindow(0, 60), PowerWindow(60, 120), PowerWindow(120, 180)]


@pytest.mark.parametrize(
    "windows",
    [
        [PowerWindow(10, 10)],
        [PowerWindow(20, 10)],
        [PowerWindow(0, 60), PowerWindow(30, 90)],
        [PowerWindow(-5, 10)],
        [PowerWindow(0, float("inf"))],
    ],
)
def test_malformed_or_overlapping_windows_raise(windows):
    with pytest.raises(ValidationError) as exc:
        schedule({"F00": 10.0}, {"F00": 1.0}, 60.0, windows)
    assert exc.value.field == "windows"


def test_delivery_capacity():
    windows = [PowerWindow(0, 60), PowerWindow(120, 150)]
    assert delivery_capacity(90.0, windows) == pytest.approx(135.0)
    assert delivery_capacity(0.0, windows) == 0.0
    assert delivery_capacity(90.0, []) == 0.0


def test_single_farmer_fits_in_one_window():
    result = schedule({"F00": 30.0}, {"F00": 1.0}, 60.0, [PowerWindow(100, 200)])
    assert result.slots == (Slot("F00", 100.0, 130.0, 30.0),)
    assert result.unscheduled == {"F00": 0.0}


def test_priority_order_with_id_tie_break_and_window_split():
    allocations = {"F02": 30.0, "F01": 30.0, "F00": 30.0}
    priorities = {"F00": 1.0, "F01": 2.0, "F02": 2.0}
    windows = [PowerWindow(0, 45), PowerWindow(60, 120)]
    result = schedule(allocations, priorities, 60.0, windows)

    assert [s.farmer_id for s in result.slots] == ["F01", "F02", "F02", "F00"]
    # F02 is split across the two windows.
    assert result.slots[1] == Slot("F02", 30.0, 45.0, 15.0)
    assert result.slots[2] == Slot("F02", 60.0, 75.0, 15.0)
    assert result.slots[3] == Slot("F00", 75.0, 105.0, 30.0)
    assert all(v == 0.0 for v in result.unscheduled.values())


def test_slots_lie_in_windows_do_not_overlap_and_match_rate():
    rate = 37.0
    windows = [PowerWindow(0, 13), PowerWindow(50, 71), PowerWindow(100, 140)]
    allocations = {f"F{i:02d}": 3.3 * (i + 1) for i in range(6)}
    result = schedule(allocations, {}, rate, windows)

    for slot in result.slots:
        assert any(w.start <= slot.start and slot.end <= w.end for w in windows)
        assert slot.volume == pytest.approx(rate * (slot.end - slot.start) / 60)
    for a, b in zip(result.slots, result.slots[1:]):
        assert a.end <= b.start
    scheduled = result.scheduled_by_farmer()
    for fid, alloc in allocations.items():
        assert scheduled.get(fid, 0.0) + result.unscheduled[fid] == pytest.approx(alloc, abs=EPS)
        assert scheduled.get(fid, 0.0) <= alloc + EPS


def test_insufficient_window_time_reports_unscheduled():
    # Delivery_Capacity is 60 m³; allocations total 100 m³.
    result = schedule({"F00": 50.0, "F01": 50.0}, {"F00": 2.0, "F01": 1.0}, 60.0, [PowerWindow(0, 60)])
    scheduled = result.scheduled_by_farmer()
    assert scheduled["F00"] == pytest.approx(50.0)
    assert scheduled["F01"] == pytest.approx(10.0)
    assert result.unscheduled["F00"] == 0.0
    assert result.unscheduled["F01"] == pytest.approx(40.0)


def test_exact_delivery_capacity_leaves_nothing_unscheduled():
    rate = 90.0
    windows = [PowerWindow(360 + d * 1440, 600 + d * 1440) for d in range(14)]
    cap = delivery_capacity(rate, windows)
    allocations = {f"F{i:02d}": cap / 7 for i in range(7)}
    result = schedule(allocations, {}, rate, windows)
    assert all(v <= EPS for v in result.unscheduled.values())


def test_zero_allocation_gets_no_slot_and_zero_unscheduled():
    result = schedule({"F00": 0.0, "F01": 10.0}, {"F00": 5.0}, 60.0, [PowerWindow(0, 60)])
    assert [s.farmer_id for s in result.slots] == ["F01"]
    assert result.unscheduled == {"F00": 0.0, "F01": 0.0}


@pytest.mark.parametrize("rate, windows", [(0.0, [PowerWindow(0, 60)]), (-5.0, [PowerWindow(0, 60)]), (60.0, [])])
def test_no_pump_or_no_windows_leaves_everything_unscheduled(rate, windows):
    allocations = {"F00": 12.0, "F01": 0.0}
    result = schedule(allocations, {}, rate, windows)
    assert result.slots == ()
    assert result.unscheduled == allocations


def test_negative_allocation_raises():
    with pytest.raises(ValidationError) as exc:
        schedule({"F00": -1.0}, {}, 60.0, [PowerWindow(0, 60)])
    assert exc.value.field == "allocations"
