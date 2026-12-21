# Feature: fairflow-irrigation-fairness, Property 26: Metrics stay within their bounds
"""Property 26: Metrics stay within their bounds.

For any cycle result, each Satisfaction_Ratio, the water utilization, and the
total demand satisfaction lie in 0..1, the Fairness_Index lies in [1/n, 1] and
equals 1 when all Satisfaction_Ratios are equal, utilization is 0 when Capacity
is 0, and demand satisfaction is 1 when total demand is 0.

**Validates: Requirements 9.3, 9.4, 9.5, 9.6**
"""

from __future__ import annotations

import dataclasses

from hypothesis import given
from hypothesis import strategies as st

from fairflow.ledger import AllocationLedger
from fairflow.metrics import compute_metrics, jain_index
from fairflow.scenarios import run_cycle
from strategies import cycle_configs, farmer_lists

TOL = 1e-9

VARIANTS = ("as_drawn", "zero_available", "zero_extraction", "zero_pump", "no_windows", "zero_demand")


@st.composite
def cycle_cases(draw):
    """Farmers and a Cycle_Config, sometimes forced to zero Capacity or zero demand."""
    farmers = draw(farmer_lists(min_size=1, max_size=8))
    cfg = draw(cycle_configs(max_windows=4))
    variant = draw(st.sampled_from(VARIANTS))
    if variant == "zero_available":
        cfg = dataclasses.replace(cfg, available_water=0.0)
    elif variant == "zero_extraction":
        cfg = dataclasses.replace(cfg, extraction_limit=0.0)
    elif variant == "zero_pump":
        cfg = dataclasses.replace(cfg, pump_rate_m3_per_h=0.0)
    elif variant == "no_windows":
        cfg = dataclasses.replace(cfg, windows=())
    elif variant == "zero_demand":
        cfg = dataclasses.replace(cfg, et0_mm_per_day=0.0)
    return farmers, cfg, variant


def _in_unit(value: float) -> bool:
    return -TOL <= value <= 1.0 + TOL


@given(cycle_cases())
def test_cycle_metrics_stay_within_bounds(case):
    farmers, cfg, variant = case
    result = run_cycle(farmers, cfg, AllocationLedger(), "C1")
    positions = {f.farmer_id: f.position for f in farmers}
    m = compute_metrics(result, positions)

    n = len(farmers)
    sats = list(m.satisfaction.values())
    assert len(sats) == n

    # Req 9.3: ratios in 0..1.
    for fid, s in m.satisfaction.items():
        assert _in_unit(s), f"Satisfaction_Ratio of {fid} out of bounds: {s}"
    assert _in_unit(m.utilization), m.utilization
    assert _in_unit(m.demand_satisfaction), m.demand_satisfaction

    # Req 9.4: Fairness_Index in [1/n, 1], and 1 when every ratio is equal.
    assert 1.0 / n - TOL <= m.fairness_index <= 1.0 + TOL, (m.fairness_index, n)
    if max(sats) == min(sats):
        assert abs(m.fairness_index - 1.0) <= TOL, (m.fairness_index, sats)

    # Req 9.5: utilization is 0 when Capacity is 0.
    capacity = result.allocation.capacity
    if variant in ("zero_available", "zero_extraction", "zero_pump", "no_windows"):
        assert capacity == 0, (variant, capacity)
    if capacity == 0:
        assert m.utilization == 0.0, m.utilization

    # Req 9.6: demand satisfaction is 1 when total demand is 0.
    total_demand = sum(d.demand for d in result.demands.values())
    if variant == "zero_demand":
        assert total_demand == 0, total_demand
    if total_demand == 0:
        assert m.demand_satisfaction == 1.0, m.demand_satisfaction


# Zero or values in a range where squaring neither underflows nor overflows.
jain_values = st.one_of(
    st.just(0.0),
    st.floats(min_value=1e-9, max_value=1e9, allow_nan=False, allow_infinity=False),
)


@given(st.lists(jain_values, min_size=1, max_size=30))
def test_jain_index_within_bounds(values):
    n = len(values)
    j = jain_index(values)
    assert 1.0 / n - TOL <= j <= 1.0 + TOL, (j, values)


@given(jain_values, st.integers(min_value=1, max_value=30))
def test_jain_index_is_one_for_constant_vectors(value, n):
    assert abs(jain_index([value] * n) - 1.0) <= TOL


@given(st.integers(min_value=1, max_value=30))
def test_jain_index_is_one_for_all_zero_vectors(n):
    assert jain_index([0.0] * n) == 1.0
