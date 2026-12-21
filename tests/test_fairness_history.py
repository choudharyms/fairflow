"""Multi-cycle fairness example test for history weighting (Req 5.10).

The default simulated Farmer_Network (seed 42, 12 Farmers) is run for several
Allocation_Cycles under the default Cycle_Config, which is scarce (Capacity
7500 m³ is below total Water_Demand). Conditions are identical in every cycle,
so the only thing that differs between cycles is the Allocation_Ledger: with
history weighting on (``history_boost=2.0``) each cycle reads the
Under_Service_Scores left by the previous cycles, and with it off
(``history_boost=0.0``) every cycle repeats the same allocation.

The per-cycle Head_Tail_Gap (mean Satisfaction_Ratio of head-segment Farmers
minus that of tail-segment Farmers) comes from ``compute_metrics``, and the
cumulative gap is the sum over cycles.

Req 5.10 compares the cumulative absolute Head_Tail_Gap, the sum of
``abs(gap)`` over cycles. On this network the gap is negative in every cycle
(tail Farmers are slightly better served than head Farmers, because of crop
and stage urgency differences), about -0.032 per cycle without history.
History weighting pulls every Farmer toward the network mean
Satisfaction_Ratio, so it moves each cycle's gap toward zero (about -0.025).
The cumulative absolute gap is about 0.209 with history and 0.257 without it.

The test asserts, within ``EPS``:

1. the cumulative absolute Head_Tail_Gap with history is no greater than
   without it (Req 5.10 as worded), and
2. the cumulative head-end advantage, the sum of ``max(gap, 0)``, with history
   is no greater than without it (an additional check that head Farmers do
   not gain ground over the cycles).
"""

from __future__ import annotations

from fairflow.config import DEFAULT_CONFIG
from fairflow.ledger import AllocationLedger
from fairflow.metrics import compute_metrics
from fairflow.models import EPS
from fairflow.network import generate_network
from fairflow.scenarios import run_cycle

CYCLES = 8
SEED = 42
FARMER_COUNT = 12


def _per_cycle_gaps(history_boost: float) -> list[float]:
    """Run ``CYCLES`` committed cycles on a fresh ledger and return each Head_Tail_Gap."""
    farmers = generate_network(SEED, FARMER_COUNT)
    positions = {f.farmer_id: f.position for f in farmers}
    ledger = AllocationLedger()
    gaps = []
    for i in range(CYCLES):
        result = run_cycle(farmers, DEFAULT_CONFIG, ledger, f"C{i + 1}", history_boost=history_boost)
        gaps.append(compute_metrics(result, positions).head_tail_gap)
    return gaps


def test_default_network_is_scarce_with_head_and_tail_farmers():
    """Preconditions of Req 5.10: constant scarcity and non-empty head and tail segments."""
    farmers = generate_network(SEED, FARMER_COUNT)
    result = run_cycle(farmers, DEFAULT_CONFIG, AllocationLedger(), "C1")
    total_demand = sum(d.demand for d in result.demands.values())
    assert result.allocation.capacity < total_demand
    assert any(f.position < 1 / 3 for f in farmers)
    assert any(f.position >= 2 / 3 for f in farmers)


def test_history_weighting_does_not_increase_cumulative_head_tail_gap():
    """Req 5.10: cumulative absolute Head_Tail_Gap with history is no greater than without it."""
    with_history = _per_cycle_gaps(history_boost=2.0)
    without_history = _per_cycle_gaps(history_boost=0.0)
    detail = f"per-cycle gaps with history {with_history}, without history {without_history}"

    abs_with = sum(abs(g) for g in with_history)
    abs_without = sum(abs(g) for g in without_history)
    assert abs_with <= abs_without + EPS, detail

    head_advantage_with = sum(max(g, 0.0) for g in with_history)
    head_advantage_without = sum(max(g, 0.0) for g in without_history)
    assert head_advantage_with <= head_advantage_without + EPS, detail
