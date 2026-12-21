# Feature: fairflow-irrigation-fairness, Property 28: Explanations reconcile with the allocation
"""Property 28: Explanations reconcile with the allocation.

For any cycle result, each Farmer has exactly one explanation whose demand,
essential demand, urgency, score, priority, and allocated volume equal the
allocation result, whose essential and extra volumes sum to the allocated
volume within EPS, and which includes the history increase and number of
cycles when the Under_Service_Score is above 0.

**Validates: Requirements 10.1, 10.3, 10.4**
"""

from __future__ import annotations

import dataclasses
import math

from hypothesis import event, given
from hypothesis import strategies as st

from fairflow.demand import compute_demands
from fairflow.explain import explain
from fairflow.ledger import DEFAULT_WINDOW, AllocationLedger
from fairflow.models import EPS
from fairflow.scenarios import plan_cycle, run_cycle
from strategies import cycle_configs, farmer_lists

# Fraction of total Water_Demand made available in the prior cycles, so some
# Farmers end up under-served and get a positive Under_Service_Score.
scarce_fractions = st.floats(min_value=0.0, max_value=0.6, allow_nan=False)


def _scarce(cfg, farmers, fraction):
    total = math.fsum(d.demand for d in compute_demands(farmers, cfg).values())
    return dataclasses.replace(cfg, available_water=total * fraction)


def _fmt(value: float, digits: int) -> str:
    r = round(value, digits)
    return f"{0.0 if r == 0 else r:.{digits}f}"


@given(
    farmers=farmer_lists(min_size=1, max_size=6),
    prior_cfg=cycle_configs(min_windows=1, max_windows=3),
    fractions=st.lists(scarce_fractions, min_size=1, max_size=3),
    cfg=cycle_configs(max_windows=3),
    history_boost=st.floats(min_value=0.0, max_value=5.0, allow_nan=False),
    commit=st.booleans(),
)
def test_explanations_reconcile_with_allocation(
    farmers, prior_cfg, fractions, cfg, history_boost, commit
):
    ledger = AllocationLedger()
    for i, fraction in enumerate(fractions):
        run_cycle(farmers, _scarce(prior_cfg, farmers, fraction), ledger, f"P{i + 1}",
                  history_boost=history_boost)
    cycles_considered = min(DEFAULT_WINDOW, len(fractions))
    scores = ledger.under_service_scores(sorted(f.farmer_id for f in farmers))

    run = run_cycle if commit else plan_cycle
    result = run(farmers, cfg, ledger, "C", history_boost=history_boost)

    explanations = explain(result, scores, cycles_considered)

    # Req 10.1: exactly one explanation per Farmer.
    farmer_ids = {f.farmer_id for f in farmers}
    assert set(explanations) == farmer_ids
    totals = result.totals()
    by_farmer = result.allocation.by_farmer()

    for fid in farmer_ids:
        e = explanations[fid]
        d = result.demands[fid]
        fa = by_farmer[fid]
        assert e.farmer_id == fid

        # Req 10.1: inputs and outputs match the allocation result.
        assert e.demand == d.demand
        assert e.essential == d.essential
        assert e.urgency == d.urgency
        assert e.under_service == result.under_service[fid]
        assert e.priority == fa.priority
        assert e.allocated == totals[fid]

        # Req 10.3: essential and extra parts sum to the allocated volume.
        assert e.essential_granted >= 0 and e.extra_granted >= -EPS
        assert abs(e.essential_granted + e.extra_granted - e.allocated) <= EPS

        # Req 10.4: history increase and cycles considered when the score is positive.
        if e.under_service > 0:
            event("farmer with positive Under_Service_Score")
            assert e.history_boost_pct == result.history_boost * e.under_service * 100.0
            assert e.cycles_considered == cycles_considered
            assert f"{_fmt(e.history_boost_pct, 1)}%" in e.text
            assert f"last {cycles_considered} cycles" in e.text
