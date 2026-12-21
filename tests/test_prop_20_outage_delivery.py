# Feature: fairflow-irrigation-fairness, Property 20: An Outage preserves delivered water and clears the Outage interval
"""Property 20: for any cycle result and valid Outage that overlaps a slot,
each Farmer's delivered volume equals the volume of that Farmer's original
slot portions before the Outage start, no retained original slot portion
extends past the Outage start, and every revised slot lies inside a
Power_Window that starts at or after the Outage end.
**Validates: Requirements 7.1, 7.2, 7.5**
"""

from __future__ import annotations

import dataclasses
import math

from hypothesis import assume, event, given
from hypothesis import strategies as st

from fairflow.ledger import AllocationLedger
from fairflow.scenarios import Outage, apply_outage, run_cycle
from fairflow.scheduler import MINUTES_PER_HOUR
from strategies import MINUTES_PER_DAY, cycle_configs, farmer_lists

TIME_TOL = 1e-9
VOLUME_TOL = 1e-6

positive_volumes = st.floats(min_value=1.0, max_value=1e5, allow_nan=False, allow_infinity=False)
pump_rates = st.floats(min_value=0.5, max_value=500.0, allow_nan=False, allow_infinity=False)
start_fractions = st.floats(min_value=0.0, max_value=1.0, exclude_max=True, allow_nan=False)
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


def oracle_delivered(slots, outage_start: float, rate: float) -> dict[str, float]:
    """Brute force: each original slot keeps rate x (minutes before the Outage start)."""
    kept: dict[str, float] = {}
    for slot in slots:
        minutes = max(0.0, min(slot.end, outage_start) - slot.start)
        kept[slot.farmer_id] = kept.get(slot.farmer_id, 0.0) + rate * minutes / MINUTES_PER_HOUR
    return kept


@given(
    farmers=farmer_lists(min_size=1, max_size=6),
    cfg=scheduled_cycle_configs(),
    data=st.data(),
)
def test_outage_preserves_delivered_water_and_clears_interval(farmers, cfg, data):
    ledger = AllocationLedger()
    result = run_cycle(farmers, cfg, ledger, "C1")
    slots = result.schedule.slots
    assume(slots)

    # Choose an Outage that overlaps a chosen slot: start inside it, end later in the cycle.
    slot = slots[data.draw(st.integers(0, len(slots) - 1), label="slot index")]
    start = slot.start + data.draw(start_fractions, label="start fraction") * (slot.end - slot.start)
    cycle_end = cfg.cycle_days * MINUTES_PER_DAY
    horizon = max(cycle_end, slot.end)
    end = start + data.draw(end_fractions, label="end fraction") * (horizon - start)
    assume(slot.start <= start < slot.end and end > start)
    outage = Outage(start=start, end=end)

    rate = cfg.pump_rate_m3_per_h
    expected = oracle_delivered(slots, outage.start, rate)
    revised = apply_outage(result, outage, ledger)

    assert revised.revision == result.revision + 1, "an overlapping Outage must add a revision"

    # Req 7.2: delivered volume per Farmer equals the oracle's kept volume.
    farmer_ids = {f.farmer_id for f in farmers}
    for fid in farmer_ids:
        got = revised.delivered.get(fid, 0.0)
        want = expected.get(fid, 0.0)
        assert math.isclose(got, want, rel_tol=1e-9, abs_tol=VOLUME_TOL), (
            f"{fid}: delivered {got} != oracle {want}"
        )

    kept_slots = [s for s in revised.schedule.slots if s.end <= outage.start + TIME_TOL]
    revised_slots = [s for s in revised.schedule.slots if s.end > outage.start + TIME_TOL]
    event(f"kept={min(len(kept_slots), 5)} revised={min(len(revised_slots), 5)}")

    # Req 7.1: retained portions end by the Outage start and sum to the delivered volume.
    kept_by_farmer: dict[str, float] = {}
    for s in kept_slots:
        assert s.start >= 0.0 - TIME_TOL and s.end > s.start
        kept_by_farmer[s.farmer_id] = kept_by_farmer.get(s.farmer_id, 0.0) + s.volume
    for fid in farmer_ids:
        assert math.isclose(
            kept_by_farmer.get(fid, 0.0), expected.get(fid, 0.0), rel_tol=1e-9, abs_tol=VOLUME_TOL
        ), f"{fid}: retained slot volume {kept_by_farmer.get(fid, 0.0)} != oracle {expected.get(fid, 0.0)}"

    # Req 7.1 / 7.5: nothing is scheduled inside the Outage; revised slots start
    # at or after the Outage end and sit inside an original Power_Window.
    for s in revised_slots:
        assert s.start >= outage.end - TIME_TOL, f"{s} starts before the Outage end {outage.end}"
        assert any(
            w.start - TIME_TOL <= s.start and s.end <= w.end + TIME_TOL for w in cfg.windows
        ), f"{s} is not inside any of {cfg.windows}"
