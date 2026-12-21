# Feature: fairflow-irrigation-fairness, Property 6: Demand is monotone in soil moisture and area
"""Property 6: raising Soil_Moisture never increases Water_Demand, and raising
land area never decreases it, with every other input unchanged.

**Validates: Requirements 3.3, 3.4**
"""

from __future__ import annotations

from dataclasses import replace

from hypothesis import given
from hypothesis import strategies as st

from fairflow.demand import compute_demand
from strategies import cycle_configs, farmers, unit_interval

TOL = 1e-9


def _tol(a: float, b: float) -> float:
    """Absolute tolerance of 1e-9, scaled up for large volumes."""
    return TOL * max(1.0, abs(a), abs(b))


@given(farmer=farmers(), cfg=cycle_configs(), m1=unit_interval, m2=unit_interval)
def test_higher_soil_moisture_does_not_increase_demand(farmer, cfg, m1, m2):
    """**Validates: Requirements 3.3**"""
    low, high = sorted((m1, m2))
    dry = compute_demand(replace(farmer, soil_moisture=low), cfg).demand
    wet = compute_demand(replace(farmer, soil_moisture=high), cfg).demand
    assert wet <= dry + _tol(wet, dry)


areas = st.floats(min_value=0.05, max_value=10.0, allow_nan=False, allow_infinity=False)


@given(farmer=farmers(), cfg=cycle_configs(), a1=areas, a2=areas)
def test_larger_area_does_not_decrease_demand(farmer, cfg, a1, a2):
    """**Validates: Requirements 3.4**"""
    small, large = sorted((a1, a2))
    d_small = compute_demand(replace(farmer, area_ha=small), cfg).demand
    d_large = compute_demand(replace(farmer, area_ha=large), cfg).demand
    assert d_large >= d_small - _tol(d_large, d_small)
