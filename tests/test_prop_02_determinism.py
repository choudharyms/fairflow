# Feature: fairflow-irrigation-fairness, Property 2: Determinism
"""Property 2: Determinism.

For any seed and count, generating the network twice gives equal results. For
any allocation inputs, running ``allocate`` and ``explain`` twice gives equal
results.

**Validates: Requirements 1.3, 10.7**
"""

from __future__ import annotations

import dataclasses

from hypothesis import given
from hypothesis import strategies as st

from fairflow.allocator import allocate
from fairflow.explain import explain
from fairflow.ledger import DEFAULT_WINDOW, AllocationLedger
from fairflow.network import MIN_FARMERS, generate_network
from fairflow.scenarios import plan_cycle, run_cycle

from strategies import allocation_inputs, capacity_inputs, cycle_configs, farmer_lists

seeds = st.integers(min_value=-(2**63), max_value=2**63 - 1)
counts = st.integers(min_value=MIN_FARMERS, max_value=60)
history_boosts = st.floats(min_value=0.0, max_value=5.0, allow_nan=False)


@given(seed=seeds, count=counts)
def test_network_generation_is_deterministic(seed: int, count: int) -> None:
    """Req 1.3: the same seed and count give identical Farmer_Networks."""
    first = generate_network(seed, count)
    second = generate_network(seed, count)
    assert first == second


@given(inputs=allocation_inputs(), cap=capacity_inputs(), beta=history_boosts)
def test_allocate_is_deterministic(inputs, cap, beta: float) -> None:
    """Running ``allocate`` twice on the same inputs gives equal results."""
    first = allocate(list(inputs), cap, history_boost=beta)
    second = allocate(list(inputs), cap, history_boost=beta)
    assert first == second


def _committed_cycle(farmers, history_cfg, cfg, beta):
    """Run a history cycle then the cycle under test on a fresh ledger.

    The first cycle gives some Farmers a non-zero Under_Service_Score, so the
    explanation text exercises the history branch as well.
    """
    ledger = AllocationLedger()
    run_cycle(farmers, history_cfg, ledger, "C1", history_boost=beta)
    result = run_cycle(farmers, cfg, ledger, "C2", history_boost=beta)
    scores = ledger.under_service_scores(sorted(result.demands), window=DEFAULT_WINDOW)
    cycles = min(len(ledger.cycle_ids()), DEFAULT_WINDOW)
    return result, scores, cycles


@given(
    farmers=farmer_lists(),
    history_cfg=cycle_configs(),
    cfg=cycle_configs(),
    baseline_cfg=st.one_of(st.none(), cycle_configs()),
    beta=history_boosts,
)
def test_explain_is_deterministic(farmers, history_cfg, cfg, baseline_cfg, beta: float) -> None:
    """Req 10.7: identical inputs produce identical explanations, text included."""
    result_a, scores_a, cycles_a = _committed_cycle(farmers, history_cfg, cfg, beta)
    result_b, scores_b, cycles_b = _committed_cycle(farmers, history_cfg, cfg, beta)
    assert result_a == result_b
    assert scores_a == scores_b and cycles_a == cycles_b

    baseline_a = baseline_b = None
    if baseline_cfg is not None:
        baseline_a = plan_cycle(farmers, baseline_cfg, AllocationLedger(), "B1", history_boost=beta)
        baseline_b = plan_cycle(farmers, baseline_cfg, AllocationLedger(), "B1", history_boost=beta)

    first = explain(result_a, scores_a, cycles_a, baseline=baseline_a)
    second = explain(result_b, scores_b, cycles_b, baseline=baseline_b)
    assert first == second
    assert list(first) == list(second)
    for fid in first:
        assert first[fid].text == second[fid].text
        assert dataclasses.asdict(first[fid]) == dataclasses.asdict(second[fid])
