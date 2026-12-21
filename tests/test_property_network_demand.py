"""Property tests for network generation, stage advancement, and demand."""
from __future__ import annotations

import dataclasses

import pytest
from hypothesis import given, strategies as st

from fairflow.catalog import CATALOGUE, STAGES
from fairflow.config import DEFAULT_CONFIG
from fairflow.demand import compute_demand
from fairflow.models import Farmer
from fairflow.network import generate_network
from fairflow.registry import FarmRegistry, validate_farmer
from strategies import cycle_configs, farmers, unit_interval


# Feature: fairflow-irrigation-fairness, Property 1: Generated networks are valid and diverse
@given(seed=st.integers(), count=st.integers(min_value=10, max_value=50))
def test_generated_networks_are_valid_and_diverse(seed: int, count: int) -> None:
    generated = generate_network(seed, count)

    assert len(generated) == count
    assert len({farmer.farmer_id for farmer in generated}) == count
    assert len({farmer.crop for farmer in generated}) >= 3
    assert any(farmer.position < 1 / 3 for farmer in generated)
    assert any(1 / 3 <= farmer.position < 2 / 3 for farmer in generated)
    assert any(farmer.position >= 2 / 3 for farmer in generated)

    for farmer in generated:
        validate_farmer(farmer)


# Feature: fairflow-irrigation-fairness, Property 4: Advancing a stage changes only the stage
@given(farmer=farmers().filter(lambda value: value.stage != STAGES[-1]))
def test_advancing_stage_changes_only_the_stage(farmer: Farmer) -> None:
    registry = FarmRegistry()
    registry.add(farmer)

    original = registry.get(farmer.farmer_id)
    updated = registry.advance_stage(farmer.farmer_id)
    expected = dataclasses.replace(original, stage=STAGES[STAGES.index(original.stage) + 1])

    assert updated == expected
    assert registry.get(farmer.farmer_id) == expected
    assert dataclasses.replace(updated, stage=original.stage) == original


# Feature: fairflow-irrigation-fairness, Property 5: Demand matches the reference formula and stays within bounds
@given(farmer=farmers(), cfg=cycle_configs())
def test_demand_matches_reference_formula_and_bounds(farmer: Farmer, cfg) -> None:
    params = CATALOGUE[farmer.crop][farmer.stage]
    etc_mm = params.kc * cfg.et0_mm_per_day * cfg.cycle_days
    soil_mm = farmer.soil_moisture * 100.0
    net_mm = max(0.0, etc_mm - soil_mm)
    expected_demand = farmer.area_ha * 10.0 * net_mm / farmer.conveyance_efficiency
    expected_essential = expected_demand * params.essential_fraction

    demand = compute_demand(farmer, cfg)

    assert demand.demand == pytest.approx(expected_demand, rel=1e-12, abs=1e-9)
    assert demand.essential == pytest.approx(expected_essential, rel=1e-12, abs=1e-9)
    assert demand.urgency == params.urgency
    assert demand.demand >= 0.0
    assert 0.0 <= demand.essential <= demand.demand


@st.composite
def _ordered_unit_pair(draw):
    left = draw(unit_interval)
    right = draw(unit_interval)
    return min(left, right), max(left, right)


@st.composite
def _ordered_area_pair(draw):
    left = draw(st.floats(min_value=0.05, max_value=10.0, allow_nan=False, allow_infinity=False))
    right = draw(st.floats(min_value=0.05, max_value=10.0, allow_nan=False, allow_infinity=False))
    return min(left, right), max(left, right)


# Feature: fairflow-irrigation-fairness, Property 6: Demand is monotone in soil moisture and area
@given(
    farmer=farmers(),
    cfg=cycle_configs(),
    soil_pair=_ordered_unit_pair(),
    area_pair=_ordered_area_pair(),
)
def test_demand_is_monotone_in_soil_moisture_and_area(
    farmer: Farmer, cfg, soil_pair: tuple[float, float], area_pair: tuple[float, float]
) -> None:
    lower_soil, higher_soil = soil_pair
    lower_area, higher_area = area_pair

    lower_soil_demand = compute_demand(dataclasses.replace(farmer, soil_moisture=lower_soil), cfg)
    higher_soil_demand = compute_demand(dataclasses.replace(farmer, soil_moisture=higher_soil), cfg)
    lower_area_demand = compute_demand(dataclasses.replace(farmer, area_ha=lower_area), cfg)
    higher_area_demand = compute_demand(dataclasses.replace(farmer, area_ha=higher_area), cfg)

    assert higher_soil_demand.demand <= lower_soil_demand.demand
    assert higher_area_demand.demand >= lower_area_demand.demand
