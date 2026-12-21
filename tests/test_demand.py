"""Example tests for the Demand_Calculator (Req 3.1, 3.2, 3.5, 3.6, 3.7)."""

import dataclasses

import pytest

from fairflow.config import DEFAULT_CONFIG
from fairflow.demand import compute_demand, compute_demands
from fairflow.errors import ValidationError
from fairflow.models import Demand, Farmer


def _farmer(**overrides) -> Farmer:
    base = Farmer(
        farmer_id="F01",
        name="Asha",
        area_ha=2.0,
        crop="wheat",
        stage="mid_season",
        soil_moisture=0.3,
        position=0.5,
        conveyance_efficiency=0.8,
    )
    return dataclasses.replace(base, **overrides)


def test_demand_matches_worked_example():
    # etc = 1.15 * 6 * 14 = 96.6 mm, soil = 30 mm, net = 66.6 mm
    # demand = 2 ha * 10 * 66.6 / 0.8 = 1665 m³, essential = 0.85 * demand
    d = compute_demand(_farmer(), DEFAULT_CONFIG)
    assert d.demand == pytest.approx(1665.0)
    assert d.essential == pytest.approx(1665.0 * 0.85)
    assert d.urgency == 1.6


def test_zero_demand_when_soil_covers_crop_et():
    # wheat initial: etc = 0.30 * 6 * 14 = 25.2 mm, soil = 0.3 * 100 = 30 mm
    d = compute_demand(_farmer(stage="initial"), DEFAULT_CONFIG)
    assert d == Demand(demand=0.0, essential=0.0, urgency=1.0)


def test_zero_et0_gives_zero_demand():
    cfg = dataclasses.replace(DEFAULT_CONFIG, et0_mm_per_day=0.0)
    d = compute_demand(_farmer(soil_moisture=0.0), cfg)
    assert d.demand == 0.0
    assert d.essential == 0.0


def test_lower_efficiency_raises_demand():
    high = compute_demand(_farmer(conveyance_efficiency=1.0), DEFAULT_CONFIG)
    low = compute_demand(_farmer(conveyance_efficiency=0.5), DEFAULT_CONFIG)
    assert low.demand == pytest.approx(2 * high.demand)


def test_essential_between_zero_and_demand():
    d = compute_demand(_farmer(stage="late", soil_moisture=0.0), DEFAULT_CONFIG)
    assert 0.0 <= d.essential <= d.demand
    assert d.essential == pytest.approx(d.demand * 0.40)


def test_compute_demands_keys_by_farmer_id():
    farmers = [_farmer(farmer_id="F01"), _farmer(farmer_id="F02", area_ha=1.0)]
    demands = compute_demands(farmers, DEFAULT_CONFIG)
    assert set(demands) == {"F01", "F02"}
    assert demands["F01"] == compute_demand(farmers[0], DEFAULT_CONFIG)
    assert demands["F02"].demand == pytest.approx(demands["F01"].demand / 2)


def test_compute_demands_empty():
    assert compute_demands([], DEFAULT_CONFIG) == {}


@pytest.mark.parametrize(
    ("field", "value"),
    [("cycle_days", 0.0), ("cycle_days", -1.0), ("et0_mm_per_day", -0.5)],
)
def test_invalid_config_raises_and_computes_nothing(field, value):
    cfg = dataclasses.replace(DEFAULT_CONFIG, **{field: value})
    with pytest.raises(ValidationError) as exc:
        compute_demands([_farmer()], cfg)
    assert exc.value.field == field
    with pytest.raises(ValidationError):
        compute_demand(_farmer(), cfg)


@pytest.mark.parametrize(("field", "value"), [("crop", "rice"), ("stage", "harvest")])
def test_unknown_crop_or_stage_raises(field, value):
    with pytest.raises(ValidationError) as exc:
        compute_demands([_farmer(), _farmer(farmer_id="F02", **{field: value})], DEFAULT_CONFIG)
    assert exc.value.field == field
