"""Demand_Calculator: Water_Demand and Essential_Demand per Farmer.

Formula (1 mm of water on 1 ha equals 10 m³)::

    etc_mm    = kc(stage) * et0_mm_per_day * cycle_days
    soil_mm   = soil_moisture * ROOT_ZONE_TAW_MM
    net_mm    = max(0, etc_mm - soil_mm)
    demand    = area_ha * 10 * net_mm / conveyance_efficiency
    essential = demand * essential_fraction(stage)

Water_Demand is measured at the Water_Source, so conveyance losses raise it.
"""

from __future__ import annotations

from collections.abc import Sequence

from fairflow.catalog import CATALOGUE, StageParams
from fairflow.config import validate_config
from fairflow.errors import ValidationError
from fairflow.models import CycleConfig, Demand, Farmer

ROOT_ZONE_TAW_MM = 100.0
"""Root-zone total available water in mm; Soil_Moisture 1.0 stores this much."""

M3_PER_MM_PER_HA = 10.0
"""Cubic metres of water in 1 mm depth over 1 ha."""


def _stage_params(farmer: Farmer) -> StageParams:
    stages = CATALOGUE.get(farmer.crop)
    if stages is None:
        raise ValidationError("crop", f"unknown crop {farmer.crop!r}")
    params = stages.get(farmer.stage)
    if params is None:
        raise ValidationError("stage", f"unknown growth stage {farmer.stage!r} for crop {farmer.crop!r}")
    return params


def _demand(farmer: Farmer, cfg: CycleConfig) -> Demand:
    params = _stage_params(farmer)
    etc_mm = params.kc * cfg.et0_mm_per_day * cfg.cycle_days
    soil_mm = farmer.soil_moisture * ROOT_ZONE_TAW_MM
    net_mm = max(0.0, etc_mm - soil_mm)
    demand = max(0.0, farmer.area_ha * M3_PER_MM_PER_HA * net_mm / farmer.conveyance_efficiency)
    essential = min(demand, max(0.0, demand * params.essential_fraction))
    return Demand(demand=demand, essential=essential, urgency=params.urgency)


def compute_demand(farmer: Farmer, cfg: CycleConfig) -> Demand:
    """Return the Water_Demand, Essential_Demand, and Urgency_Weight of one Farmer.

    Raises ``ValidationError`` for an invalid Cycle_Config (for example a
    non-positive cycle length or a negative reference evapotranspiration) or an
    unknown crop or Growth_Stage.
    """
    validate_config(cfg)
    return _demand(farmer, cfg)


def compute_demands(farmers: Sequence[Farmer], cfg: CycleConfig) -> dict[str, Demand]:
    """Return a mapping of farmer_id to Demand for every Farmer.

    The Cycle_Config and every Farmer's crop and stage are checked before any
    result is returned, so an invalid input yields no demands.
    """
    validate_config(cfg)
    return {f.farmer_id: _demand(f, cfg) for f in farmers}
