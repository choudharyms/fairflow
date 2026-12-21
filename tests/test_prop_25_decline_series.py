# Feature: fairflow-irrigation-fairness, Property 25: A declining series runs one cycle per value
"""Property 25: A declining series runs one cycle per value.

For any non-increasing series of Available_Water values, run_decline_series
returns one cycle result per value in order (result i has
config.available_water == series[i] and cycle id f"{prefix}-{i+1}"), and the
ledger contains records for exactly that many new cycles (one record per
Farmer per cycle, revision 1), appended in order after any existing records
(existing records unchanged).

**Validates: Requirements 8.6**
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from fairflow.ledger import AllocationLedger
from fairflow.scenarios import run_cycle, run_decline_series
from strategies import cycle_configs, farmer_lists, volumes

declining_series = st.lists(volumes, min_size=1, max_size=5).map(lambda xs: sorted(xs, reverse=True))

PREFIX = "S"


@given(
    farmers=farmer_lists(min_size=1, max_size=5),
    cfg=cycle_configs(max_windows=4),
    series=declining_series,
    pre_existing=st.booleans(),
)
def test_declining_series_runs_one_cycle_per_value(farmers, cfg, series, pre_existing):
    ledger = AllocationLedger()
    if pre_existing:
        run_cycle(farmers, cfg, ledger, "PRE")
    before = ledger.records()

    results = run_decline_series(farmers, cfg, series, ledger, PREFIX)

    # One result per value, in order, with the matching Available_Water and cycle id.
    assert len(results) == len(series)
    expected_ids = [f"{PREFIX}-{i + 1}" for i in range(len(series))]
    for i, result in enumerate(results):
        assert result.cycle_id == expected_ids[i]
        assert result.revision == 1
        assert result.config.available_water == series[i]

    # Existing records are unchanged and new records follow them.
    after = ledger.records()
    assert after[: len(before)] == before
    new_records = after[len(before):]

    # Exactly one record per Farmer per new cycle, all revision 1, cycles in order.
    farmer_ids = sorted(f.farmer_id for f in farmers)
    n = len(farmer_ids)
    assert len(new_records) == n * len(series)
    for i, cid in enumerate(expected_ids):
        block = new_records[i * n : (i + 1) * n]
        assert all(r.cycle_id == cid and r.revision == 1 for r in block)
        assert sorted(r.farmer_id for r in block) == farmer_ids
    assert ledger.cycle_ids() == (("PRE",) if pre_existing else ()) + tuple(expected_ids)
