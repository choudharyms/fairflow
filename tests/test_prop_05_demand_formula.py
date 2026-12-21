# Feature: fairflow-irrigation-fairness, Property 5: Demand matches the reference formula and stays within bounds
"""Property 5: Demand matches the reference formula and stays within bounds.

**Validates: Requirements 3.1, 3.2, 3.6**

The oracle below restates the design formula in plain Python with its own
constants. It does not use any helper from ``fairflow.demand``.
"""

from __future__ import annotations

import math

from hypothesis import given

from fairflow.catalog import CATALOGUE
from fairflow.demand import compute_demand, compute_demands
from strategies import cycle_configs, farmer_lists, farmers

TAW_MM = 100.0  # root-zone total available water, mm
M3_PER_MM_HA = 10.0  # 1 mm over 1 ha = 10 m³


def _close(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


def reference_demand(farmer, cfg) -> tuple[float, float, float]:
    """Return (demand, essential, urgency) from the reference formula."""
    params = CATALOGUE[farmer.crop][farmer.stage]
    etc_mm = params.kc * cfg.et0_mm_per_day * cfg.cycle_days
    soil_mm = farmer.soil_moisture * TAW_MM
    net_mm = max(0.0, etc_mm - soil_mm)
    demand = farmer.area_ha * M3_PER_MM_HA * net_mm / farmer.conveyance_efficiency
    essential = demand * params.essential_fraction
    return demand, essential, params.urgency


def _check(result, farmer, cfg) -> None:
    exp_demand, exp_essential, exp_urgency = reference_demand(farmer, cfg)
    assert _close(result.demand, exp_demand), (result.demand, exp_demand)
    assert _close(result.essential, exp_essential), (result.essential, exp_essential)
    assert result.urgency == exp_urgency
    assert result.demand >= 0.0
    assert 0.0 <= result.essential <= result.demand


@given(farmer=farmers(), cfg=cycle_configs())
def test_compute_demand_matches_reference(farmer, cfg):
    _check(compute_demand(farmer, cfg), farmer, cfg)


@given(farmer_list=farmer_lists(min_size=1, max_size=12), cfg=cycle_configs(max_windows=2))
def test_compute_demands_matches_reference(farmer_list, cfg):
    results = compute_demands(farmer_list, cfg)
    assert set(results) == {f.farmer_id for f in farmer_list}
    for f in farmer_list:
        _check(results[f.farmer_id], f, cfg)
