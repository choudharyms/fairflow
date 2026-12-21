"""Example tests for the Crop_Catalogue (Req 2.8)."""
from __future__ import annotations

import dataclasses

import pytest

from fairflow.catalog import CATALOGUE, STAGES, StageParams

EXPECTED_CROPS = {"wheat", "maize", "tomato", "cotton", "onion", "chickpea"}


def test_stages_are_ordered():
    assert STAGES == ("initial", "development", "mid_season", "late")


def test_catalogue_covers_every_crop_and_stage():
    assert set(CATALOGUE) == EXPECTED_CROPS
    for crop, stages in CATALOGUE.items():
        assert tuple(stages) == STAGES, crop


@pytest.mark.parametrize("crop", sorted(EXPECTED_CROPS))
def test_stage_params_are_in_range(crop):
    for stage, params in CATALOGUE[crop].items():
        assert isinstance(params, StageParams)
        assert params.kc > 0, (crop, stage)
        assert 0.0 <= params.essential_fraction <= 1.0, (crop, stage)
        assert params.urgency >= 1.0, (crop, stage)


def test_mid_season_is_most_protected_stage():
    for crop, stages in CATALOGUE.items():
        mid = stages["mid_season"]
        assert mid.urgency == max(p.urgency for p in stages.values()), crop
        assert mid.essential_fraction == max(p.essential_fraction for p in stages.values()), crop


def test_wheat_matches_design_values():
    wheat = CATALOGUE["wheat"]
    assert [wheat[s].kc for s in STAGES] == [0.30, 0.70, 1.15, 0.40]
    assert [wheat[s].essential_fraction for s in STAGES] == [0.50, 0.60, 0.85, 0.40]
    assert [wheat[s].urgency for s in STAGES] == [1.0, 1.2, 1.6, 1.0]


def test_stage_params_are_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        CATALOGUE["wheat"]["initial"].kc = 2.0  # type: ignore[misc]
