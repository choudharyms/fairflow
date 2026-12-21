"""Crop_Catalogue: per-crop, per-Growth_Stage parameters.

Crop coefficients (kc) follow FAO-56 style values. FAO-56 gives kc for the
initial, mid-season, and late stages; the development value here is the
midpoint of the initial and mid-season values, rounded to 0.05.

Essential fractions and Urgency_Weights depend only on the Growth_Stage, so
mid-season (flowering and fruiting) is the most protected stage for every crop.
All values live in the tables below so they can be tuned in one place.
"""
from __future__ import annotations

from dataclasses import dataclass

STAGES: tuple[str, ...] = ("initial", "development", "mid_season", "late")


@dataclass(frozen=True)
class StageParams:
    kc: float                  # crop coefficient > 0
    essential_fraction: float  # 0..1
    urgency: float             # >= 1


# Stage-level values shared by all crops, in STAGES order.
_ESSENTIAL_FRACTIONS: tuple[float, ...] = (0.50, 0.60, 0.85, 0.40)
_URGENCY_WEIGHTS: tuple[float, ...] = (1.0, 1.2, 1.6, 1.0)

# Crop coefficients per crop, in STAGES order.
_KC: dict[str, tuple[float, float, float, float]] = {
    "wheat": (0.30, 0.70, 1.15, 0.40),
    "maize": (0.30, 0.75, 1.20, 0.60),
    "tomato": (0.60, 0.85, 1.15, 0.80),
    "cotton": (0.35, 0.75, 1.15, 0.60),
    "onion": (0.70, 0.85, 1.05, 0.75),
    "chickpea": (0.40, 0.70, 1.00, 0.35),
}

CATALOGUE: dict[str, dict[str, StageParams]] = {
    crop: {
        stage: StageParams(kc=kc, essential_fraction=frac, urgency=urg)
        for stage, kc, frac, urg in zip(STAGES, kcs, _ESSENTIAL_FRACTIONS, _URGENCY_WEIGHTS)
    }
    for crop, kcs in _KC.items()
}
