# Feature: fairflow-irrigation-fairness, Property 22: An Outage that overlaps no slot changes nothing
"""Property 22: for any cycle result and Outage interval that overlaps no slot,
the returned result equals the input and the ledger has no new revision.

A slot overlaps an Outage when ``slot.start < outage.end`` and
``slot.end > outage.start``, so an Outage that only touches a slot endpoint
does not overlap it.

**Validates: Requirements 7.10**
"""

from __future__ import annotations

import dataclasses

from hypothesis import assume, event, given
from hypothesis import strategies as st

from fairflow.ledger import AllocationLedger
from fairflow.scenarios import Outage, apply_outage, run_cycle
from strategies import MINUTES_PER_DAY, cycle_configs, farmer_lists

positive_volumes = st.floats(min_value=1.0, max_value=1e5, allow_nan=False, allow_infinity=False)
pump_rates = st.floats(min_value=0.5, max_value=500.0, allow_nan=False, allow_infinity=False)
fractions = st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False)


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


def overlaps(slot, outage: Outage) -> bool:
    return slot.start < outage.end and slot.end > outage.start


def free_gaps(slots, cycle_end: float) -> list[tuple[str, float, float]]:
    """Closed intervals of time that no slot covers, labelled by where they lie.

    Touching slots are merged first, so every gap has positive length. The
    "before" and "after" gaps extend past the cycle so the Outage can also lie
    before time 0 or entirely beyond the cycle end.
    """
    merged: list[list[float]] = []
    for s in sorted(slots, key=lambda s: (s.start, s.end)):
        if merged and s.start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], s.end)
        else:
            merged.append([s.start, s.end])

    first, last = merged[0][0], merged[-1][1]
    gaps = [
        ("before first slot", first - MINUTES_PER_DAY, first),
        ("after last slot", last, max(last, cycle_end) + MINUTES_PER_DAY),
        ("beyond cycle", max(last, cycle_end), max(last, cycle_end) + 2 * MINUTES_PER_DAY),
    ]
    for (_, prev_end), (next_start, _) in zip(merged, merged[1:]):
        if next_start > prev_end:
            gaps.append(("between slots", prev_end, next_start))
    return gaps


def outage_inside(data, lo: float, hi: float) -> Outage:
    """An Outage with ``lo <= start < end <= hi``; endpoints may touch the gap edges."""
    if data.draw(st.booleans(), label="whole gap"):
        return Outage(start=lo, end=hi)  # touches the slots on both sides of the gap
    start = min(hi, lo + data.draw(fractions, label="start fraction") * (hi - lo))
    end = min(hi, start + data.draw(fractions, label="end fraction") * (hi - start))
    assume(end > start)
    return Outage(start=start, end=end)


@given(
    farmers=farmer_lists(min_size=1, max_size=6),
    cfg=scheduled_cycle_configs(),
    data=st.data(),
)
def test_outage_in_a_gap_changes_nothing(farmers, cfg, data):
    ledger = AllocationLedger()
    result = run_cycle(farmers, cfg, ledger, "C1")
    slots = result.schedule.slots
    assume(slots)

    gaps = free_gaps(slots, cfg.cycle_days * MINUTES_PER_DAY)
    label, lo, hi = data.draw(st.sampled_from(gaps), label="gap")
    outage = outage_inside(data, lo, hi)
    # Guard against float rounding in the generator: the case must truly overlap nothing.
    assume(not any(overlaps(s, outage) for s in slots))
    touches = any(s.end == outage.start or s.start == outage.end for s in slots)
    event(f"{label}{', touching a slot' if touches else ''}")

    records_before = ledger.records()
    revised = apply_outage(result, outage, ledger)

    assert revised == result, f"{outage} overlaps no slot but changed the cycle result"
    assert revised.revision == result.revision
    assert revised.schedule == result.schedule
    assert revised.allocation == result.allocation
    assert ledger.records() == records_before, f"{outage} overlaps no slot but changed the ledger"


@st.composite
def slotless_cycle_configs(draw):
    """A Cycle_Config that schedules no slots: zero pump rate, no windows, or no water."""
    cfg = draw(cycle_configs(min_windows=0, max_windows=4))
    mode = draw(st.sampled_from(["zero pump rate", "no windows", "no water"]))
    if mode == "zero pump rate":
        cfg = dataclasses.replace(cfg, pump_rate_m3_per_h=0.0)
    elif mode == "no windows":
        cfg = dataclasses.replace(cfg, windows=())
    else:
        cfg = dataclasses.replace(cfg, available_water=0.0)
    event(mode)
    return cfg


@given(
    farmers=farmer_lists(min_size=1, max_size=6),
    cfg=slotless_cycle_configs(),
    start=st.floats(min_value=-1e5, max_value=1e5, allow_nan=False, allow_infinity=False),
    length=st.floats(min_value=1e-3, max_value=1e5, allow_nan=False, allow_infinity=False),
)
def test_any_outage_on_a_slotless_cycle_changes_nothing(farmers, cfg, start, length):
    ledger = AllocationLedger()
    result = run_cycle(farmers, cfg, ledger, "C1")
    assert not result.schedule.slots, "the configuration was built to schedule no slots"

    outage = Outage(start=start, end=start + length)
    assume(outage.end > outage.start)

    records_before = ledger.records()
    revised = apply_outage(result, outage, ledger)

    assert revised == result, f"{outage} on a cycle without slots changed the cycle result"
    assert ledger.records() == records_before, f"{outage} on a cycle without slots changed the ledger"
