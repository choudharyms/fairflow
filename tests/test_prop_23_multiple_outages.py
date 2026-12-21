# Feature: fairflow-irrigation-fairness, Property 23: Multiple Outages are applied in start-time order
"""Property 23: for any cycle result and list of valid Outages, applying the
list in any order gives the same final result as applying it sorted by start
time, and one ledger revision is appended for each applied Outage. An Outage
that overlaps no slot of the then-current schedule is skipped and adds no
revision.

The revision count is checked against a sequential replay: the sorted Outages
are applied one by one with ``apply_outage`` on a separate ledger fork, and
the Outages that changed the result are counted.
**Validates: Requirements 7.11**
"""

from __future__ import annotations

import dataclasses

from hypothesis import event, given
from hypothesis import strategies as st

from fairflow.ledger import AllocationLedger
from fairflow.scenarios import Outage, apply_outage, apply_outages, run_cycle
from strategies import MINUTES_PER_DAY, cycle_configs, farmer_lists

CYCLE_ID = "C1"

positive_volumes = st.floats(min_value=1.0, max_value=1e5, allow_nan=False, allow_infinity=False)
pump_rates = st.floats(min_value=0.5, max_value=500.0, allow_nan=False, allow_infinity=False)
fractions = st.floats(min_value=0.0, max_value=1.0, exclude_max=True, allow_nan=False)
end_fractions = st.floats(min_value=0.0, max_value=1.0, exclude_min=True, allow_nan=False)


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


@st.composite
def outage_in_cycle(draw, slots, cycle_end: float) -> Outage:
    """A valid Outage inside the cycle.

    About half start inside a slot, and about half are short (at most 5% of the
    remaining cycle), so several Outages in one list can each hit the schedule.
    """
    if slots and draw(st.booleans()):
        slot = draw(st.sampled_from(slots))
        start = slot.start + draw(fractions) * (slot.end - slot.start)
    else:
        start = draw(fractions) * cycle_end
    scale = 0.05 if draw(st.booleans()) else 1.0
    end = start + scale * draw(end_fractions) * (cycle_end - start)
    if end <= start:  # float rounding near the cycle end
        end = start + 1.0
    return Outage(start=start, end=end)


def revisions(ledger: AllocationLedger, cycle_id: str) -> set[int]:
    return {r.revision for r in ledger.records() if r.cycle_id == cycle_id}


@given(
    farmers=farmer_lists(min_size=1, max_size=6),
    cfg=scheduled_cycle_configs(),
    data=st.data(),
)
def test_multiple_outages_are_applied_in_start_time_order(farmers, cfg, data):
    ledger = AllocationLedger()
    result = run_cycle(farmers, cfg, ledger, CYCLE_ID)
    cycle_end = cfg.cycle_days * MINUTES_PER_DAY

    outages = data.draw(
        st.lists(outage_in_cycle(result.schedule.slots, cycle_end), min_size=1, max_size=4),
        label="outages",
    )
    permuted = data.draw(st.permutations(outages), label="permuted outages")
    ordered = sorted(outages, key=lambda o: (o.start, o.end))

    # apply_outages on a permuted list versus on the sorted list.
    ledger_perm = ledger.fork()
    from_permuted = apply_outages(result, permuted, ledger_perm)
    ledger_sorted = ledger.fork()
    from_sorted = apply_outages(result, ordered, ledger_sorted)

    assert from_permuted == from_sorted, "result depends on the order the Outages were given in"
    assert ledger_perm.records() == ledger_sorted.records()

    # Sequential replay: apply sorted Outages one at a time and count the applied ones.
    ledger_replay = ledger.fork()
    current = result
    applied = 0
    for outage in ordered:
        before = len(ledger_replay.records())
        nxt = apply_outage(current, outage, ledger_replay)
        if nxt.revision != current.revision:
            applied += 1
            assert nxt.revision == current.revision + 1
            assert len(ledger_replay.records()) > before
        else:
            # Skipped Outage: same result, nothing appended.
            assert nxt == current
            assert len(ledger_replay.records()) == before
        current = nxt
    event(f"outages={len(outages)} applied={applied}")

    new_revisions = revisions(ledger_perm, CYCLE_ID) - revisions(ledger, CYCLE_ID)
    assert len(new_revisions) == applied, (
        f"{len(new_revisions)} new revisions for {applied} applied Outages"
    )
    assert new_revisions == set(range(2, 2 + applied))
    assert from_permuted.revision == result.revision + applied
    assert from_permuted == current
    assert ledger_perm.records() == ledger_replay.records()

    # The original ledger is untouched by the forks.
    assert revisions(ledger, CYCLE_ID) == {1}
