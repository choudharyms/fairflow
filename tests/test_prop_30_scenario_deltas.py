# Feature: fairflow-irrigation-fairness, Property 30: Scenario explanations report the change from baseline
"""Property 30: for any baseline and scenario results over the same Farmers,
each explanation's ``delta_vs_baseline`` equals the scenario allocation minus
the baseline allocation, and the text states the change relative to the
baseline. Without a baseline, ``delta_vs_baseline`` is None.
**Validates: Requirements 10.6**
"""

from __future__ import annotations

import dataclasses

from hypothesis import assume, event, given
from hypothesis import strategies as st

from fairflow.explain import explain
from fairflow.ledger import AllocationLedger
from fairflow.models import EPS
from fairflow.scenarios import Outage, Shortage, apply_outage, apply_shortage, run_cycle
from strategies import MINUTES_PER_DAY, cycle_configs, farmer_lists

DELTA_TOL = 1e-12

positive_volumes = st.floats(min_value=1.0, max_value=1e5, allow_nan=False, allow_infinity=False)
pump_rates = st.floats(min_value=0.5, max_value=500.0, allow_nan=False, allow_infinity=False)
start_fractions = st.floats(min_value=0.0, max_value=1.0, exclude_max=True, allow_nan=False)
end_fractions = st.floats(min_value=0.0, max_value=1.0, exclude_min=True, allow_nan=False)
percentages = st.floats(min_value=0.0, max_value=100.0, allow_nan=False, allow_infinity=False)


@st.composite
def scheduled_cycle_configs(draw):
    """A Cycle_Config with at least one Power_Window, positive pump rate, and water to give."""
    cfg = draw(cycle_configs(min_windows=1, max_windows=4))
    return dataclasses.replace(
        cfg,
        et0_mm_per_day=draw(st.floats(min_value=1.0, max_value=12.0, allow_nan=False)),
        available_water=draw(positive_volumes),
        extraction_limit=draw(positive_volumes),
        pump_rate_m3_per_h=draw(pump_rates),
    )


def check_deltas(scenario, baseline) -> None:
    """Every explanation's delta and text agree with the two results' totals."""
    scores = dict(scenario.under_service)
    with_baseline = explain(scenario, scores, 1, baseline=baseline)
    without_baseline = explain(scenario, scores, 1)

    scenario_totals = scenario.totals()
    baseline_totals = baseline.totals()
    assert set(with_baseline) == set(scenario.demands)

    for fid, e in with_baseline.items():
        expected = scenario_totals[fid] - baseline_totals[fid]
        assert e.delta_vs_baseline is not None, f"{fid}: delta missing with a baseline"
        assert abs(e.delta_vs_baseline - expected) <= DELTA_TOL, (
            f"{fid}: delta {e.delta_vs_baseline} != {scenario_totals[fid]} - {baseline_totals[fid]}"
        )
        assert "baseline" in e.text, f"{fid}: text does not mention the baseline: {e.text!r}"
        # The stated direction matches the sign of the change.
        if abs(expected) <= EPS:
            assert "unchanged" in e.text, e.text
        elif expected > 0:
            assert "rose by" in e.text, e.text
        else:
            assert "fell by" in e.text, e.text

    for fid, e in without_baseline.items():
        assert e.delta_vs_baseline is None, f"{fid}: delta {e.delta_vs_baseline} without a baseline"
        assert "baseline" not in e.text, f"{fid}: text mentions a baseline that was not given"


@given(
    farmers=farmer_lists(min_size=1, max_size=6),
    cfg=scheduled_cycle_configs(),
    data=st.data(),
)
def test_outage_explanations_report_delta_from_baseline(farmers, cfg, data):
    ledger = AllocationLedger()
    baseline = run_cycle(farmers, cfg, ledger, "C1")
    slots = baseline.schedule.slots
    assume(slots)

    # An Outage that starts inside a chosen slot and ends later in the cycle.
    slot = slots[data.draw(st.integers(0, len(slots) - 1), label="slot index")]
    start = slot.start + data.draw(start_fractions, label="start fraction") * (slot.end - slot.start)
    horizon = max(cfg.cycle_days * MINUTES_PER_DAY, slot.end)
    end = start + data.draw(end_fractions, label="end fraction") * (horizon - start)
    assume(slot.start <= start < slot.end and end > start)

    scenario = apply_outage(baseline, Outage(start=start, end=end), ledger.fork())
    assert scenario.revision == baseline.revision + 1
    changed = any(
        abs(scenario.totals()[f] - baseline.totals()[f]) > EPS for f in baseline.demands
    )
    event(f"outage changed allocation={changed}")

    check_deltas(scenario, baseline)


@given(
    farmers=farmer_lists(min_size=1, max_size=6),
    cfg=scheduled_cycle_configs(),
    available_pct=percentages,
    extraction_pct=percentages,
    with_history=st.booleans(),
)
def test_shortage_explanations_report_delta_from_baseline(
    farmers, cfg, available_pct, extraction_pct, with_history
):
    ledger = AllocationLedger()
    if with_history:
        run_cycle(farmers, cfg, ledger, "C0")

    baseline = run_cycle(farmers, cfg, ledger.fork(), "C1")
    shortage = Shortage(available_reduction_pct=available_pct, extraction_reduction_pct=extraction_pct)
    scenario = apply_shortage(farmers, cfg, shortage, ledger.fork(), "C1")
    changed = any(
        abs(scenario.totals()[f] - baseline.totals()[f]) > EPS for f in baseline.demands
    )
    event(f"shortage changed allocation={changed}")

    check_deltas(scenario, baseline)
