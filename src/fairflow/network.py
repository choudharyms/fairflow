"""Network_Generator: a seeded, simulated Farmer_Network (Req 1).

Generation rules:

* Positions are evenly spaced as ``i / (count - 1)`` and then shuffled across
  identifiers, so head, middle, and tail segments are always populated.
* Crops are assigned cyclically from a shuffled copy of the catalogue crops,
  so at least three distinct crops appear when ``count >= 10``.
* Growth_Stages are drawn with weights that favour mid-season (the peak
  irrigation period), so most Farmers have a non-zero Water_Demand, the
  default Cycle_Config is scarce for the default network, and Urgency_Weights
  still vary.
* Area is uniform in [0.3, 3.0] ha and Soil_Moisture is uniform in [0.1, 0.6].
* Conveyance_Efficiency is ``clamp(0.95 - 0.25 * position + noise, 0.6, 0.95)``
  with noise uniform in [-0.03, 0.03], so tail Farmers lose more water.

All randomness comes from one ``random.Random(seed)``, so the same seed and
count always give the same network.
"""
from __future__ import annotations

import random

from fairflow.catalog import CATALOGUE, STAGES
from fairflow.errors import ValidationError
from fairflow.models import Farmer
from fairflow.registry import validate_farmer

MIN_FARMERS = 10
DEFAULT_FARMER_COUNT = 12

AREA_RANGE_HA = (0.3, 3.0)
SOIL_MOISTURE_RANGE = (0.1, 0.6)
EFFICIENCY_RANGE = (0.6, 0.95)
EFFICIENCY_NOISE = 0.03

STAGE_WEIGHTS: tuple[float, ...] = (0.5, 1.5, 6.0, 0.5)
"""Relative draw weights for STAGES (initial, development, mid_season, late)."""


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def generate_network(seed: int, count: int = DEFAULT_FARMER_COUNT) -> list[Farmer]:
    """Return ``count`` simulated Farmers sorted by identifier.

    Raises ``ValidationError("count")`` when ``count`` is below 10 or not an
    integer. Every returned Farmer passes ``validate_farmer``.
    """
    if isinstance(count, bool) or not isinstance(count, int):
        raise ValidationError("count", f"farmer count must be an integer, got {count!r}")
    if count < MIN_FARMERS:
        raise ValidationError("count", f"farmer count must be at least {MIN_FARMERS}, got {count}")

    rng = random.Random(seed)
    width = max(2, len(str(count)))

    positions = [i / (count - 1) for i in range(count)]
    rng.shuffle(positions)

    crops = sorted(CATALOGUE)
    rng.shuffle(crops)

    farmers: list[Farmer] = []
    for i in range(count):
        number = str(i + 1).zfill(width)
        position = positions[i]
        stage = rng.choices(STAGES, weights=STAGE_WEIGHTS, k=1)[0]
        area = round(rng.uniform(*AREA_RANGE_HA), 2)
        soil = round(rng.uniform(*SOIL_MOISTURE_RANGE), 3)
        noise = rng.uniform(-EFFICIENCY_NOISE, EFFICIENCY_NOISE)
        efficiency = round(_clamp(0.95 - 0.25 * position + noise, *EFFICIENCY_RANGE), 3)
        farmer = Farmer(
            farmer_id=f"F{number}",
            name=f"Farmer {number}",
            area_ha=area,
            crop=crops[i % len(crops)],
            stage=stage,
            soil_moisture=soil,
            position=position,
            conveyance_efficiency=efficiency,
        )
        validate_farmer(farmer)
        farmers.append(farmer)
    return farmers
