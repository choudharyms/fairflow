"""Scheduler: turns allocations into pump time slots inside Power_Windows.

All times are minutes from the start of the Allocation_Cycle and all volumes
are cubic metres. There is one pump, so Farmers are served one after another:
they are ordered by ``(-priority, farmer_id)`` and a cursor walks the sorted
Power_Windows. A Farmer's allocation is split across windows when it does not
fit in the rest of the current window. Volume that does not fit in any window
is reported as unscheduled.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from fairflow.errors import ValidationError
from fairflow.models import EPS, PowerWindow

__all__ = [
    "PowerWindow",
    "Slot",
    "Schedule",
    "validate_windows",
    "delivery_capacity",
    "schedule",
]

MINUTES_PER_HOUR = 60.0

# Remainders below this volume are treated as floating point drift, not water.
_DRIFT = EPS * 1e-3


@dataclass(frozen=True)
class Slot:
    farmer_id: str
    start: float  # minutes from cycle start
    end: float  # minutes from cycle start, > start
    volume: float  # pump rate x duration, m³


@dataclass(frozen=True)
class Schedule:
    slots: tuple[Slot, ...]
    unscheduled: Mapping[str, float] = field(default_factory=dict)

    def scheduled_by_farmer(self) -> dict[str, float]:
        """Total scheduled volume per Farmer that has at least one slot."""
        totals: dict[str, float] = {}
        for slot in self.slots:
            totals[slot.farmer_id] = totals.get(slot.farmer_id, 0.0) + slot.volume
        return totals


def validate_windows(windows: Sequence[PowerWindow]) -> list[PowerWindow]:
    """Return the windows sorted by start time.

    Raises ``ValidationError("windows")`` if a window has a non-finite or
    negative time, an end not after its start, or overlaps another window.
    Windows that only touch (one ends where the next starts) do not overlap.
    """
    for w in windows:
        if not (math.isfinite(w.start) and math.isfinite(w.end)):
            raise ValidationError("windows", f"Power_Window {w} has a non-finite time")
        if w.start < 0:
            raise ValidationError("windows", f"Power_Window {w} starts before the cycle start")
        if w.end <= w.start:
            raise ValidationError("windows", f"Power_Window {w} must end after it starts")
    ordered = sorted(windows, key=lambda w: (w.start, w.end))
    for prev, nxt in zip(ordered, ordered[1:]):
        if nxt.start < prev.end:
            raise ValidationError("windows", f"Power_Windows {prev} and {nxt} overlap")
    return ordered


def _validate_pump_rate(pump_rate_m3_per_h: float) -> None:
    if not math.isfinite(pump_rate_m3_per_h):
        raise ValidationError("pump_rate_m3_per_h", "pump rate must be a finite number")


def delivery_capacity(pump_rate_m3_per_h: float, windows: Sequence[PowerWindow]) -> float:
    """Volume the pump can deliver: pump rate x total Power_Window time.

    A pump rate at or below zero delivers nothing.
    """
    _validate_pump_rate(pump_rate_m3_per_h)
    ordered = validate_windows(windows)
    if pump_rate_m3_per_h <= 0:
        return 0.0
    total_minutes = sum(w.end - w.start for w in ordered)
    return pump_rate_m3_per_h * total_minutes / MINUTES_PER_HOUR


def _validate_allocations(allocations: Mapping[str, float]) -> None:
    for fid, volume in allocations.items():
        if not math.isfinite(volume) or volume < 0:
            raise ValidationError("allocations", f"allocation for {fid} must be a finite volume >= 0")


def schedule(
    allocations: Mapping[str, float],
    priorities: Mapping[str, float],
    pump_rate_m3_per_h: float,
    windows: Sequence[PowerWindow],
) -> Schedule:
    """Place each Farmer's allocation into non-overlapping slots inside the windows.

    Farmers are served in ``(-priority, farmer_id)`` order; a Farmer missing
    from ``priorities`` has priority 0. Farmers with zero allocation get no
    slots and 0 unscheduled. With a pump rate at or below zero or no windows,
    no slots are produced and every allocation is unscheduled.
    """
    ordered_windows = validate_windows(windows)
    _validate_pump_rate(pump_rate_m3_per_h)
    _validate_allocations(allocations)

    if pump_rate_m3_per_h <= 0 or not ordered_windows:
        return Schedule(slots=(), unscheduled={fid: float(v) for fid, v in allocations.items()})

    rate = pump_rate_m3_per_h
    order = sorted(allocations, key=lambda fid: (-priorities.get(fid, 0.0), fid))

    slots: list[Slot] = []
    unscheduled: dict[str, float] = {}
    w_index = 0
    cursor = ordered_windows[0].start

    for fid in order:
        remaining = float(allocations[fid])
        while remaining > _DRIFT and w_index < len(ordered_windows):
            window = ordered_windows[w_index]
            cursor = max(cursor, window.start)
            if cursor >= window.end:
                w_index += 1
                continue
            window_volume = rate * (window.end - cursor) / MINUTES_PER_HOUR
            if remaining <= window_volume + _DRIFT:
                end = min(window.end, cursor + remaining / rate * MINUTES_PER_HOUR)
            else:
                end = window.end
            if end <= cursor:
                # The remainder is below the time resolution at this cursor.
                break
            volume = rate * (end - cursor) / MINUTES_PER_HOUR
            slots.append(Slot(farmer_id=fid, start=cursor, end=end, volume=volume))
            remaining -= volume
            cursor = end
            if cursor >= window.end:
                w_index += 1
        unscheduled[fid] = remaining if remaining > _DRIFT else 0.0

    return Schedule(slots=tuple(slots), unscheduled=unscheduled)
