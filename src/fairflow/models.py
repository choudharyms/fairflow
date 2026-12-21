"""Core immutable data models.

All times are minutes from the start of the Allocation_Cycle and all volumes
are cubic metres.
"""

from __future__ import annotations

from dataclasses import dataclass

EPS = 1e-6
"""Numeric tolerance in cubic metres used for volume comparisons."""


@dataclass(frozen=True)
class Farmer:
    farmer_id: str
    name: str
    area_ha: float  # > 0
    crop: str  # key of CATALOGUE
    stage: str  # one of STAGES
    soil_moisture: float  # 0..1
    position: float  # 0 head .. 1 tail
    conveyance_efficiency: float  # (0, 1]


@dataclass(frozen=True)
class PowerWindow:
    start: float  # minutes from cycle start
    end: float  # minutes from cycle start, > start


@dataclass(frozen=True)
class CycleConfig:
    cycle_days: float  # > 0
    et0_mm_per_day: float  # >= 0
    available_water: float  # >= 0
    extraction_limit: float  # >= 0
    pump_rate_m3_per_h: float  # >= 0
    windows: tuple[PowerWindow, ...] = ()


@dataclass(frozen=True)
class Demand:
    demand: float  # Water_Demand, >= 0
    essential: float  # Essential_Demand, 0 <= essential <= demand
    urgency: float  # Urgency_Weight, >= 1
