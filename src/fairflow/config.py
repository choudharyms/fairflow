"""Cycle_Config validation and the documented default Cycle_Config.

Default Cycle_Config (Req 13.3):

* cycle length 14 days
* reference evapotranspiration 6.0 mm per day
* Available_Water 9000 m³
* Extraction_Limit 7500 m³
* pump rate 90 m³ per hour
* two Power_Windows each day, 06:00-10:00 and 20:00-22:00

That gives 6 hours of power per day, 84 hours per cycle, and a Delivery_Capacity
of 7560 m³, so the Extraction_Limit (7500 m³) is the binding limit by default.
These values are chosen so that Capacity stays below total Water_Demand for the
default simulated network (seed 42, 12 Farmers).

All times are minutes from the start of the Allocation_Cycle.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from fairflow.errors import ValidationError
from fairflow.models import CycleConfig, PowerWindow

MINUTES_PER_DAY = 24 * 60

DEFAULT_CYCLE_DAYS = 14.0
DEFAULT_ET0_MM_PER_DAY = 6.0
DEFAULT_AVAILABLE_WATER = 9000.0
DEFAULT_EXTRACTION_LIMIT = 7500.0
DEFAULT_PUMP_RATE_M3_PER_H = 90.0
DEFAULT_DAILY_WINDOWS: tuple[tuple[float, float], ...] = (
    (6 * 60.0, 10 * 60.0),  # 06:00-10:00
    (20 * 60.0, 22 * 60.0),  # 20:00-22:00
)
"""Daily Power_Windows as (start, end) minutes after midnight."""


def daily_windows(
    cycle_days: float,
    daily: Sequence[tuple[float, float]] = DEFAULT_DAILY_WINDOWS,
) -> tuple[PowerWindow, ...]:
    """Repeat the ``daily`` (start, end) minute pairs on every day of the cycle.

    Windows are returned sorted by start. For a fractional ``cycle_days`` the
    windows of the last partial day are clipped to the end of the cycle, and
    any window that would become empty is dropped.
    """
    if not cycle_days > 0 or math.isinf(cycle_days):
        raise ValidationError("cycle_days", f"must be a finite number greater than 0, got {cycle_days!r}")
    for start, end in daily:
        if not (0 <= start < end <= MINUTES_PER_DAY):
            raise ValidationError(
                "windows", f"daily window ({start!r}, {end!r}) must satisfy 0 <= start < end <= {MINUTES_PER_DAY}"
            )

    horizon = cycle_days * MINUTES_PER_DAY
    ordered = sorted(daily)
    windows: list[PowerWindow] = []
    for day in range(math.ceil(cycle_days)):
        offset = day * MINUTES_PER_DAY
        for start, end in ordered:
            s = offset + start
            e = min(offset + end, horizon)
            if e > s:
                windows.append(PowerWindow(float(s), float(e)))
    return tuple(windows)


def _require(value: float, field: str, *, positive: bool) -> None:
    """Raise ``ValidationError(field)`` unless ``value`` is a finite number >= 0 (or > 0)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(field, f"must be a number, got {value!r}")
    if math.isnan(value) or math.isinf(value):
        raise ValidationError(field, f"must be finite, got {value!r}")
    if positive and value <= 0:
        raise ValidationError(field, f"must be greater than 0, got {value!r}")
    if not positive and value < 0:
        raise ValidationError(field, f"must not be negative, got {value!r}")


def validate_config(cfg: CycleConfig) -> CycleConfig:
    """Check a Cycle_Config and return it unchanged.

    Raises ``ValidationError`` naming the first invalid field for a non-positive
    cycle length, a negative reference evapotranspiration, or a negative
    Available_Water, Extraction_Limit, or pump rate. Power_Window ordering and
    overlap are checked by the Scheduler.
    """
    _require(cfg.cycle_days, "cycle_days", positive=True)
    _require(cfg.et0_mm_per_day, "et0_mm_per_day", positive=False)
    _require(cfg.available_water, "available_water", positive=False)
    _require(cfg.extraction_limit, "extraction_limit", positive=False)
    _require(cfg.pump_rate_m3_per_h, "pump_rate_m3_per_h", positive=False)
    return cfg


def default_config() -> CycleConfig:
    """Return the documented default Cycle_Config."""
    return CycleConfig(
        cycle_days=DEFAULT_CYCLE_DAYS,
        et0_mm_per_day=DEFAULT_ET0_MM_PER_DAY,
        available_water=DEFAULT_AVAILABLE_WATER,
        extraction_limit=DEFAULT_EXTRACTION_LIMIT,
        pump_rate_m3_per_h=DEFAULT_PUMP_RATE_M3_PER_H,
        windows=daily_windows(DEFAULT_CYCLE_DAYS),
    )


DEFAULT_CONFIG: CycleConfig = default_config()


def resolve_config(cfg: CycleConfig | None = None) -> CycleConfig:
    """Return ``cfg`` after validation, or the default Cycle_Config when ``cfg`` is None."""
    return DEFAULT_CONFIG if cfg is None else validate_config(cfg)
