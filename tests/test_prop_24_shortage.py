# Feature: fairflow-irrigation-fairness, Property 24: Shortage reduces limits by the given percentage and reports essential shortfall
"""Property 24: Shortage reduces limits by the given percentage and reports essential shortfall.

For any Cycle_Config and percentages from 0 to 100, the reduced Available_Water
and Extraction_Limit equal the original times (1 - pct/100), the original
Cycle_Config is unchanged, and each Farmer's reported Essential_Demand
shortfall equals max(0, essential - allocated).

**Validates: Requirements 8.1, 8.2, 8.5**
"""

from __future__ import annotations

import copy
import math

from hypothesis import given
from hypothesis import strategies as st

from fairflow.ledger import AllocationLedger
from fairflow.models import EPS
from fairflow.scenarios import Shortage, apply_shortage
from strategies import cycle_configs, farmer_lists

percentages = st.floats(min_value=0.0, max_value=100.0, allow_nan=False, allow_infinity=False)


@given(
    farmers=farmer_lists(min_size=1, max_size=6),
    cfg=cycle_configs(max_windows=4),
    available_pct=percentages,
    extraction_pct=percentages,
)
def test_shortage_reduces_limits_and_reports_shortfall(farmers, cfg, available_pct, extraction_pct):
    original = copy.deepcopy(cfg)
    ledger = AllocationLedger()

    result = apply_shortage(
        farmers,
        cfg,
        Shortage(available_reduction_pct=available_pct, extraction_reduction_pct=extraction_pct),
        ledger,
        "C1",
    )

    # Req 8.1, 8.2: limits cut by exactly the given percentages.
    expected_available = original.available_water * (1 - available_pct / 100)
    expected_extraction = original.extraction_limit * (1 - extraction_pct / 100)
    assert math.isclose(result.config.available_water, expected_available, rel_tol=1e-12, abs_tol=1e-9)
    assert math.isclose(result.config.extraction_limit, expected_extraction, rel_tol=1e-12, abs_tol=1e-9)

    # The caller's Cycle_Config is never modified.
    assert cfg == original

    # Req 8.5: per-Farmer Essential_Demand shortfall.
    totals = result.totals()
    farmer_ids = {f.farmer_id for f in farmers}
    assert set(result.essential_shortfall) == farmer_ids
    for fid in farmer_ids:
        expected = max(0.0, result.demands[fid].essential - totals[fid])
        assert abs(result.essential_shortfall[fid] - expected) <= EPS
