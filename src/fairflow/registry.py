"""Farm_Registry: stores and validates Farmers and their Farms (Req 2)."""

from __future__ import annotations

import dataclasses
import math

from fairflow.catalog import CATALOGUE, STAGES
from fairflow.errors import ValidationError
from fairflow.models import Farmer


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def validate_farmer(farmer: Farmer) -> None:
    """Raise ``ValidationError`` naming the first invalid field of ``farmer``."""
    if not isinstance(farmer.farmer_id, str) or not farmer.farmer_id:
        raise ValidationError("farmer_id", "farmer identifier must be a non-empty string")
    if not _is_number(farmer.area_ha) or farmer.area_ha <= 0:
        raise ValidationError("area_ha", f"land area must be greater than 0, got {farmer.area_ha!r}")
    if not _is_number(farmer.position) or not 0 <= farmer.position <= 1:
        raise ValidationError("position", f"position must be from 0 to 1, got {farmer.position!r}")
    if not _is_number(farmer.soil_moisture) or not 0 <= farmer.soil_moisture <= 1:
        raise ValidationError(
            "soil_moisture", f"soil moisture must be from 0 to 1, got {farmer.soil_moisture!r}"
        )
    if not _is_number(farmer.conveyance_efficiency) or not 0 < farmer.conveyance_efficiency <= 1:
        raise ValidationError(
            "conveyance_efficiency",
            "conveyance efficiency must be greater than 0 and at most 1, "
            f"got {farmer.conveyance_efficiency!r}",
        )
    if farmer.crop not in CATALOGUE:
        raise ValidationError("crop", f"unknown crop {farmer.crop!r}")
    if farmer.stage not in STAGES or farmer.stage not in CATALOGUE[farmer.crop]:
        raise ValidationError("stage", f"unknown growth stage {farmer.stage!r}")


class FarmRegistry:
    """In-memory store of validated Farmers keyed by identifier."""

    def __init__(self) -> None:
        self._farmers: dict[str, Farmer] = {}

    def add(self, farmer: Farmer) -> None:
        """Validate and store ``farmer``. Duplicates are rejected and the registry is unchanged."""
        validate_farmer(farmer)
        if farmer.farmer_id in self._farmers:
            raise ValidationError("farmer_id", f"farmer {farmer.farmer_id!r} already exists")
        self._farmers[farmer.farmer_id] = farmer

    def get(self, farmer_id: str) -> Farmer:
        try:
            return self._farmers[farmer_id]
        except KeyError:
            raise ValidationError("farmer_id", f"unknown farmer {farmer_id!r}") from None

    def all(self) -> list[Farmer]:
        """Return all Farmers sorted by identifier."""
        return [self._farmers[fid] for fid in sorted(self._farmers)]

    def advance_stage(self, farmer_id: str) -> Farmer:
        """Move the Farmer to the next Growth_Stage, store it, and return it.

        Raises ``ValidationError("stage")`` and leaves the Farmer unchanged when
        the Farmer is already at the final stage.
        """
        farmer = self.get(farmer_id)
        index = STAGES.index(farmer.stage)
        if index == len(STAGES) - 1:
            raise ValidationError(
                "stage", f"farmer {farmer_id!r} is already at the final stage {farmer.stage!r}"
            )
        updated = dataclasses.replace(farmer, stage=STAGES[index + 1])
        self._farmers[farmer_id] = updated
        return updated
