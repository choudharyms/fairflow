"""Plain value types shared by the Web_App store, forms, and services.

They live in their own module so that ``forms`` and ``services`` can import
them without importing the SQLite ``store``.
"""

from __future__ import annotations

from dataclasses import dataclass

from fairflow.models import CycleConfig, Farmer


@dataclass(frozen=True)
class CycleSnapshot:
    """A committed Allocation_Cycle as stored in the Data_Store (Req 15.6).

    ``config`` holds the expanded Power_Windows exactly as they were used, and
    ``farmers`` the Farmers sorted by identifier, so re-running ``plan_cycle``
    on them reproduces the cycle (Req 15.7).
    """

    cycle_id: str
    seq: int
    committed_at: str  # ISO-8601 UTC
    committed_by: str
    history_boost: float
    config: CycleConfig
    farmers: tuple[Farmer, ...]


@dataclass(frozen=True)
class CycleSummary:
    """One row of the Cycles list, with totals from the revision-1 ledger records."""

    cycle_id: str
    seq: int
    committed_at: str
    committed_by: str
    farmer_count: int
    total_demand: float
    total_allocated: float


@dataclass(frozen=True)
class FarmerFields:
    """The editable fields of a Farmer, without the system-assigned identifier."""

    name: str
    area_ha: float
    crop: str
    stage: str
    soil_moisture: float
    position: float
    conveyance_efficiency: float


@dataclass(frozen=True)
class DailySettings:
    """The Cycle_Config as entered on the Settings page.

    ``daily_windows`` holds (start, end) pairs in whole minutes after midnight,
    each with ``0 <= start < end <= 1440``. They repeat on every day of the
    Allocation_Cycle (Req 13.5).
    """

    cycle_days: float
    et0_mm_per_day: float
    available_water: float
    extraction_limit: float
    pump_rate_m3_per_h: float
    daily_windows: tuple[tuple[int, int], ...]
