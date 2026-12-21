# Feature: fairflow-irrigation-fairness, Property 27: Comparison deltas equal after minus before
"""Property 27: Comparison deltas equal after minus before.

For any two cycle results over the same Farmers, every per-Farmer and
per-metric delta equals the after value minus the before value.

**Validates: Requirements 9.2**
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from fairflow.ledger import AllocationLedger
from fairflow.metrics import METRIC_NAMES, compare, compute_metrics
from fairflow.scenarios import run_cycle
from strategies import cycle_configs, farmer_lists


@st.composite
def comparison_cases(draw):
    """One Farmer list with two independently drawn Cycle_Configs."""
    farmers = draw(farmer_lists(min_size=1, max_size=8))
    before_cfg = draw(cycle_configs(max_windows=4))
    after_cfg = draw(cycle_configs(max_windows=4))
    return farmers, before_cfg, after_cfg


@given(comparison_cases())
def test_comparison_deltas_equal_after_minus_before(case):
    farmers, before_cfg, after_cfg = case
    before = run_cycle(farmers, before_cfg, AllocationLedger(), "C1")
    after = run_cycle(farmers, after_cfg, AllocationLedger(), "C1")
    positions = {f.farmer_id: f.position for f in farmers}

    cmp = compare(before, after, positions)

    # The Comparison's metrics match independently computed metrics.
    m_before = compute_metrics(before, positions)
    m_after = compute_metrics(after, positions)
    assert dict(cmp.before.allocation) == dict(m_before.allocation)
    assert dict(cmp.after.allocation) == dict(m_after.allocation)
    assert cmp.before.scalars() == m_before.scalars()
    assert cmp.after.scalars() == m_after.scalars()

    ids = {f.farmer_id for f in farmers}
    assert set(cmp.allocation_delta) == ids
    assert set(cmp.satisfaction_delta) == ids
    assert set(cmp.metric_delta) == set(METRIC_NAMES)

    for fid in ids:
        assert cmp.allocation_delta[fid] == m_after.allocation[fid] - m_before.allocation[fid], fid
        assert cmp.satisfaction_delta[fid] == m_after.satisfaction[fid] - m_before.satisfaction[fid], fid

    before_scalars = m_before.scalars()
    after_scalars = m_after.scalars()
    for name in METRIC_NAMES:
        assert cmp.metric_delta[name] == after_scalars[name] - before_scalars[name], name


@given(farmer_lists(min_size=1, max_size=8), cycle_configs(max_windows=4))
def test_comparing_a_result_with_itself_gives_zero_deltas(farmers, cfg):
    result = run_cycle(farmers, cfg, AllocationLedger(), "C1")
    positions = {f.farmer_id: f.position for f in farmers}

    cmp = compare(result, result, positions)

    assert all(d == 0.0 for d in cmp.allocation_delta.values()), dict(cmp.allocation_delta)
    assert all(d == 0.0 for d in cmp.satisfaction_delta.values()), dict(cmp.satisfaction_delta)
    assert all(d == 0.0 for d in cmp.metric_delta.values()), dict(cmp.metric_delta)
