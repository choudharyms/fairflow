"""FairFlow Streamlit dashboard.

Run with ``streamlit run src/fairflow/dashboard.py`` after ``pip install -e .[dev]``.

The sidebar holds the seed, the farmer count, and the Cycle_Config values. The
app has one tab per view, each drawn by its own ``render_*`` function:

* Farmers: the simulated Farmer_Network and each Farmer's Water_Demand (Req 11.1).
* Baseline: runs the baseline cycle and shows allocations and a slot timeline (Req 11.2).
* Outage: applies one or two power cuts to the baseline on a forked ledger and
  shows the revised schedule, allocations, and comparison (Req 11.3).
* Shortage: re-runs the baseline cycle with reduced Available_Water and
  Extraction_Limit on the same history and shows the revised allocations,
  essential shortfall, and comparison (Req 11.4).
* Explain: the selected Farmer's explanation for the baseline or a scenario,
  with the change against the baseline for scenarios (Req 11.5).
* History: the records of the baseline or a scenario ledger and each
  Farmer's Under_Service_Score (Req 11.6).

All state lives in ``st.session_state`` so results survive Streamlit reruns.
When a library call raises a ``FairFlowError`` the message is shown with
``st.error`` and the previously stored results stay on screen.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, astuple, dataclass

import altair as alt
import pandas as pd
import streamlit as st

from fairflow.config import (
    DEFAULT_AVAILABLE_WATER,
    DEFAULT_CYCLE_DAYS,
    DEFAULT_DAILY_WINDOWS,
    DEFAULT_ET0_MM_PER_DAY,
    DEFAULT_EXTRACTION_LIMIT,
    DEFAULT_PUMP_RATE_M3_PER_H,
    daily_windows,
    validate_config,
)
from fairflow.demand import compute_demands
from fairflow.errors import FairFlowError
from fairflow.explain import CONSTRAINT_LABELS, Explanation, explain
from fairflow.ledger import DEFAULT_WINDOW, AllocationLedger, satisfaction_ratio
from fairflow.metrics import METRIC_NAMES, Comparison, compare
from fairflow.models import EPS, CycleConfig, Demand, Farmer
from fairflow.network import DEFAULT_FARMER_COUNT, MIN_FARMERS, generate_network
from fairflow.scenarios import (
    CycleResult,
    Outage,
    Shortage,
    apply_outages,
    apply_shortage,
    run_cycle,
)

DEFAULT_SEED = 42
BASELINE_CYCLE_ID = "C1"
SHORTAGE_CYCLE_ID = f"{BASELINE_CYCLE_ID}-shortage"
MINUTES_PER_HOUR = 60.0

# Session state keys.
KEY_NETWORK = "network"  # NetworkState for the current sidebar inputs
KEY_BASELINE = "baseline"  # BaselineState after "Run baseline"
KEY_LEDGER = "ledger"  # AllocationLedger holding the baseline cycle
KEY_OUTAGE = "outage"  # OutageState after "Run outage"
KEY_SHORTAGE = "shortage"  # ShortageState after "Run shortage"

# Choices on the Explain and History tabs.
EXPLAIN_BASELINE = "Baseline"
EXPLAIN_OUTAGE = "Outage"
EXPLAIN_SHORTAGE = "Shortage"
HISTORY_BASELINE = "Baseline ledger"
HISTORY_OUTAGE = "Outage ledger"
HISTORY_SHORTAGE = "Shortage ledger"


@dataclass(frozen=True)
class SidebarInputs:
    """Values entered in the sidebar."""

    seed: int
    count: int
    cycle_days: float
    et0_mm_per_day: float
    available_water: float
    extraction_limit: float
    pump_rate_m3_per_h: float


@dataclass(frozen=True)
class NetworkState:
    """The Farmer_Network, Cycle_Config, and demands built from one set of inputs."""

    inputs: SidebarInputs
    farmers: tuple[Farmer, ...]
    config: CycleConfig
    demands: Mapping[str, Demand]


@dataclass(frozen=True)
class BaselineState:
    """The baseline cycle and the network it was run on."""

    network: NetworkState
    result: CycleResult


@dataclass(frozen=True)
class OutageState:
    """An Outage run on the baseline, with its own forked ledger."""

    baseline: BaselineState
    outages: tuple[Outage, ...]
    result: CycleResult
    ledger: AllocationLedger  # fork of the baseline ledger plus the Outage revisions
    comparison: Comparison  # baseline (before) against the Outage result (after)

    @property
    def revisions_added(self) -> int:
        """Ledger revisions appended, one per Outage that overlapped a slot."""
        return self.result.revision - self.baseline.result.revision


@dataclass(frozen=True)
class ShortageState:
    """A shortage re-run of the baseline cycle, with its own ledger."""

    baseline: BaselineState
    shortage: Shortage
    result: CycleResult
    ledger: AllocationLedger  # history before the baseline cycle plus the shortage cycle
    comparison: Comparison  # baseline (before) against the shortage result (after)


# --------------------------------------------------------------------------- data frames


def farmers_frame(farmers: Sequence[Farmer], demands: Mapping[str, Demand]) -> pd.DataFrame:
    """One row per Farmer with the profile fields and Water_Demand (Req 11.1)."""
    rows = [
        {
            "Farmer": f.farmer_id,
            "Name": f.name,
            "Area (ha)": f.area_ha,
            "Crop": f.crop,
            "Growth stage": f.stage,
            "Position": f.position,
            "Soil moisture": f.soil_moisture,
            "Conveyance efficiency": f.conveyance_efficiency,
            "Water demand (m³)": demands[f.farmer_id].demand,
            "Essential demand (m³)": demands[f.farmer_id].essential,
        }
        for f in sorted(farmers, key=lambda f: f.farmer_id)
    ]
    return pd.DataFrame(rows)


def allocation_frame(result: CycleResult) -> pd.DataFrame:
    """One row per Farmer with demand, essential and extra volumes, and satisfaction."""
    unscheduled = result.schedule.unscheduled
    rows = [
        {
            "Farmer": a.farmer_id,
            "Water demand (m³)": a.demand,
            "Essential demand (m³)": a.essential,
            "Priority": a.priority,
            "Essential granted (m³)": a.tier1,
            "Extra granted (m³)": a.tier2,
            "Allocated (m³)": a.total,
            "Satisfaction": satisfaction_ratio(a.total, a.demand),
            "Unscheduled (m³)": unscheduled.get(a.farmer_id, 0.0),
        }
        for a in sorted(result.allocation.allocations, key=lambda a: a.farmer_id)
    ]
    return pd.DataFrame(rows)


def slots_frame(result: CycleResult) -> pd.DataFrame:
    """One row per pump slot, with times in hours from the start of the cycle."""
    rows = [
        {
            "Farmer": s.farmer_id,
            "Start (h)": s.start / MINUTES_PER_HOUR,
            "End (h)": s.end / MINUTES_PER_HOUR,
            "Duration (h)": (s.end - s.start) / MINUTES_PER_HOUR,
            "Volume (m³)": s.volume,
        }
        for s in sorted(result.schedule.slots, key=lambda s: (s.start, s.end))
    ]
    columns = ["Farmer", "Start (h)", "End (h)", "Duration (h)", "Volume (m³)"]
    return pd.DataFrame(rows, columns=columns)


def outage_allocation_frame(result: CycleResult) -> pd.DataFrame:
    """``allocation_frame`` plus delivered and re-allocated volumes for an Outage revision."""
    frame = allocation_frame(result)
    if result.revised_allocation is None:
        return frame
    revised = result.revised_allocation.totals()
    at = frame.columns.get_loc("Allocated (m³)")
    frame.insert(at, "Delivered before outage (m³)", [result.delivered.get(f, 0.0) for f in frame["Farmer"]])
    frame.insert(at + 1, "Re-allocated after outage (m³)", [revised.get(f, 0.0) for f in frame["Farmer"]])
    return frame


def shortage_allocation_frame(result: CycleResult) -> pd.DataFrame:
    """``allocation_frame`` plus each Farmer's Essential_Demand shortfall (Req 8.5)."""
    frame = allocation_frame(result)
    frame["Essential shortfall (m³)"] = [result.essential_shortfall.get(f, 0.0) for f in frame["Farmer"]]
    return frame


METRIC_LABELS = {
    "demand_satisfaction": "Total demand satisfaction",
    "utilization": "Water utilization",
    "fairness_index": "Fairness index (Jain)",
    "min_satisfaction": "Minimum satisfaction",
    "head_tail_gap": "Head-tail gap",
}


def metric_comparison_frame(comparison: Comparison) -> pd.DataFrame:
    """One row per scalar metric with before, after, and change (after minus before)."""
    before = comparison.before.scalars()
    after = comparison.after.scalars()
    rows = [
        {
            "Metric": METRIC_LABELS.get(name, name),
            "Before": before[name],
            "After": after[name],
            "Change": comparison.metric_delta[name],
        }
        for name in METRIC_NAMES
    ]
    return pd.DataFrame(rows)


def farmer_comparison_frame(comparison: Comparison) -> pd.DataFrame:
    """One row per Farmer with allocation and satisfaction before, after, and change."""
    rows = [
        {
            "Farmer": fid,
            "Allocated before (m³)": comparison.before.allocation[fid],
            "Allocated after (m³)": comparison.after.allocation[fid],
            "Allocation change (m³)": comparison.allocation_delta[fid],
            "Satisfaction before": comparison.before.satisfaction[fid],
            "Satisfaction after": comparison.after.satisfaction[fid],
            "Satisfaction change": comparison.satisfaction_delta[fid],
        }
        for fid in sorted(comparison.allocation_delta)
    ]
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- charts


def allocation_chart(frame: pd.DataFrame) -> alt.Chart:
    """Stacked bars of essential and extra volume per Farmer."""
    long = frame.melt(
        id_vars=["Farmer"],
        value_vars=["Essential granted (m³)", "Extra granted (m³)"],
        var_name="Part",
        value_name="Volume (m³)",
    )
    return (
        alt.Chart(long)
        .mark_bar()
        .encode(
            x=alt.X("Farmer:N", sort=None),
            y=alt.Y("Volume (m³):Q", stack="zero"),
            color=alt.Color("Part:N", legend=alt.Legend(orient="bottom")),
            tooltip=["Farmer", "Part", alt.Tooltip("Volume (m³):Q", format=",.1f")],
        )
    )


def timeline_chart(frame: pd.DataFrame) -> alt.Chart:
    """Gantt-style chart of pump slots, one row per Farmer."""
    return (
        alt.Chart(frame)
        .mark_bar()
        .encode(
            x=alt.X("Start (h):Q", title="Hours from cycle start"),
            x2="End (h):Q",
            y=alt.Y("Farmer:N", sort="ascending"),
            color=alt.Color("Farmer:N", legend=None),
            tooltip=[
                "Farmer",
                alt.Tooltip("Start (h):Q", format=".2f"),
                alt.Tooltip("End (h):Q", format=".2f"),
                alt.Tooltip("Volume (m³):Q", format=",.1f"),
            ],
        )
    )


def outage_timeline_chart(frame: pd.DataFrame, outages: Sequence[Outage]) -> alt.LayerChart:
    """The slot timeline with the Outage intervals shaded."""
    bands = pd.DataFrame(
        [
            {"Outage start (h)": o.start / MINUTES_PER_HOUR, "Outage end (h)": o.end / MINUTES_PER_HOUR}
            for o in outages
        ]
    )
    band = (
        alt.Chart(bands)
        .mark_rect(color="red", opacity=0.15)
        .encode(x="Outage start (h):Q", x2="Outage end (h):Q", tooltip=["Outage start (h)", "Outage end (h)"])
    )
    return alt.layer(band, timeline_chart(frame))


# --------------------------------------------------------------------------- state


def build_network(inputs: SidebarInputs) -> NetworkState:
    """Generate the Farmer_Network and Cycle_Config for ``inputs``.

    Raises ``FairFlowError`` (usually ``ValidationError``) for invalid inputs.
    """
    farmers = tuple(generate_network(inputs.seed, inputs.count))
    config = validate_config(
        CycleConfig(
            cycle_days=inputs.cycle_days,
            et0_mm_per_day=inputs.et0_mm_per_day,
            available_water=inputs.available_water,
            extraction_limit=inputs.extraction_limit,
            pump_rate_m3_per_h=inputs.pump_rate_m3_per_h,
            windows=daily_windows(inputs.cycle_days),
        )
    )
    demands = compute_demands(farmers, config)
    return NetworkState(inputs=inputs, farmers=farmers, config=config, demands=demands)


def same_inputs(a: SidebarInputs, b: SidebarInputs) -> bool:
    """Compare sidebar inputs by value.

    Streamlit re-executes this script on every rerun, which redefines
    ``SidebarInputs``. Dataclass ``==`` requires the same class object, so
    values stored in session state by an earlier run never compare equal.
    """
    return astuple(a) == astuple(b)


def current_network(inputs: SidebarInputs) -> NetworkState | None:
    """Return the network for ``inputs``, rebuilding it only when the inputs change.

    On a ``FairFlowError`` the message is shown and the previous network (if
    any) is kept.
    """
    previous: NetworkState | None = st.session_state.get(KEY_NETWORK)
    if previous is not None and same_inputs(previous.inputs, inputs):
        return previous
    try:
        network = build_network(inputs)
    except FairFlowError as exc:
        st.error(str(exc))
        return previous
    st.session_state[KEY_NETWORK] = network
    return network


def run_baseline(network: NetworkState) -> None:
    """Run the baseline cycle on a fresh ledger and store it in session state.

    On a ``FairFlowError`` the message is shown and the previous baseline is kept.
    """
    ledger = AllocationLedger()
    try:
        result = run_cycle(network.farmers, network.config, ledger, BASELINE_CYCLE_ID)
    except FairFlowError as exc:
        st.error(str(exc))
        return
    st.session_state[KEY_LEDGER] = ledger
    st.session_state[KEY_BASELINE] = BaselineState(network=network, result=result)


def positions_of(farmers: Sequence[Farmer]) -> dict[str, float]:
    return {f.farmer_id: f.position for f in farmers}


def ledger_before_cycle(ledger: AllocationLedger, cycle_id: str) -> AllocationLedger:
    """A new ledger holding the records appended before ``cycle_id`` first appeared.

    The ledger is append-only, so this is the history the cycle was planned on.
    """
    records = ledger.records()
    first = next((i for i, r in enumerate(records) if r.cycle_id == cycle_id), len(records))
    return AllocationLedger(records[:first])


def run_outage_scenario(baseline: BaselineState, outages: Sequence[Outage]) -> None:
    """Apply ``outages`` to the baseline on a fork of the baseline ledger.

    The baseline ledger is never modified. On a ``FairFlowError`` the message is
    shown and the previous Outage result is kept.
    """
    ledger = st.session_state[KEY_LEDGER].fork()
    try:
        result = apply_outages(baseline.result, outages, ledger)
        comparison = compare(baseline.result, result, positions_of(baseline.network.farmers))
    except FairFlowError as exc:
        # The library reports Outage times in minutes; the inputs are in hours.
        st.error(f"{exc} (times in minutes from the cycle start)")
        return
    st.session_state[KEY_OUTAGE] = OutageState(
        baseline=baseline, outages=tuple(outages), result=result, ledger=ledger, comparison=comparison
    )


def run_shortage_scenario(baseline: BaselineState, shortage: Shortage) -> None:
    """Re-run the baseline cycle with reduced Available_Water and Extraction_Limit.

    The shortage cycle is a what-if alternative to the baseline cycle, so it is
    planned on the same history (the baseline ledger without the baseline cycle)
    and compared directly with the baseline. The baseline ledger is never
    modified. On a ``FairFlowError`` the message is shown and the previous
    shortage result is kept.
    """
    ledger = ledger_before_cycle(st.session_state[KEY_LEDGER], baseline.result.cycle_id)
    try:
        result = apply_shortage(
            baseline.network.farmers,
            baseline.result.config,
            shortage,
            ledger,
            SHORTAGE_CYCLE_ID,
            history_boost=baseline.result.history_boost,
        )
        comparison = compare(baseline.result, result, positions_of(baseline.network.farmers))
    except FairFlowError as exc:
        st.error(str(exc))
        return
    st.session_state[KEY_SHORTAGE] = ShortageState(
        baseline=baseline, shortage=shortage, result=result, ledger=ledger, comparison=comparison
    )


# --------------------------------------------------------------------------- sidebar


def _daily_windows_label() -> str:
    def hhmm(minutes: float) -> str:
        return f"{int(minutes // 60):02d}:{int(minutes % 60):02d}"

    return ", ".join(f"{hhmm(s)}-{hhmm(e)}" for s, e in DEFAULT_DAILY_WINDOWS)


def render_sidebar() -> SidebarInputs:
    """Draw the sidebar inputs and return their values."""
    sb = st.sidebar
    sb.header("Network")
    seed = sb.number_input("Seed", min_value=0, value=DEFAULT_SEED, step=1, key="seed")
    count = sb.number_input(
        "Farmer count", min_value=MIN_FARMERS, max_value=60, value=DEFAULT_FARMER_COUNT, step=1, key="count"
    )
    sb.header("Cycle configuration")
    cycle_days = sb.number_input(
        "Cycle length (days)", min_value=1, max_value=60, value=int(DEFAULT_CYCLE_DAYS), step=1, key="cycle_days"
    )
    et0 = sb.number_input(
        "Reference evapotranspiration (mm/day)",
        min_value=0.0,
        value=DEFAULT_ET0_MM_PER_DAY,
        step=0.5,
        key="et0",
    )
    available = sb.number_input(
        "Available water (m³)", min_value=0.0, value=DEFAULT_AVAILABLE_WATER, step=500.0, key="available_water"
    )
    extraction = sb.number_input(
        "Extraction limit (m³)", min_value=0.0, value=DEFAULT_EXTRACTION_LIMIT, step=500.0, key="extraction_limit"
    )
    pump_rate = sb.number_input(
        "Pump rate (m³/h)", min_value=0.0, value=DEFAULT_PUMP_RATE_M3_PER_H, step=10.0, key="pump_rate"
    )
    sb.caption(f"Power windows every day: {_daily_windows_label()}")
    return SidebarInputs(
        seed=int(seed),
        count=int(count),
        cycle_days=float(cycle_days),
        et0_mm_per_day=float(et0),
        available_water=float(available),
        extraction_limit=float(extraction),
        pump_rate_m3_per_h=float(pump_rate),
    )


# --------------------------------------------------------------------------- tabs


def render_farmers_tab(network: NetworkState | None) -> None:
    """Farmer table with land area, crop, Growth_Stage, Position, and Water_Demand."""
    st.subheader("Simulated farmers")
    if network is None:
        st.info("Fix the sidebar inputs to generate a farmer network.")
        return
    frame = farmers_frame(network.farmers, network.demands)
    total = frame["Water demand (m³)"].sum()
    st.caption(
        f"{len(frame)} farmers, total water demand {total:,.0f} m³. "
        "Position runs from 0 (head-end, next to the source) to 1 (tail-end)."
    )
    st.dataframe(
        frame,
        hide_index=True,
        column_config={
            "Area (ha)": st.column_config.NumberColumn(format="%.2f"),
            "Position": st.column_config.NumberColumn(format="%.2f"),
            "Soil moisture": st.column_config.NumberColumn(format="%.2f"),
            "Conveyance efficiency": st.column_config.NumberColumn(format="%.2f"),
            "Water demand (m³)": st.column_config.NumberColumn(format="%.1f"),
            "Essential demand (m³)": st.column_config.NumberColumn(format="%.1f"),
        },
    )


def render_baseline_tab(network: NetworkState | None) -> None:
    """Run button, per-Farmer allocation table and chart, and the slot timeline."""
    st.subheader("Baseline allocation")
    clicked = st.button("Run baseline", key="run_baseline", type="primary", disabled=network is None)
    if clicked and network is not None:
        run_baseline(network)

    baseline: BaselineState | None = st.session_state.get(KEY_BASELINE)
    if baseline is None:
        st.info("Click **Run baseline** to allocate water and build the pump schedule.")
        return
    if network is not None and not same_inputs(baseline.network.inputs, network.inputs):
        st.warning("The sidebar settings changed after this baseline was run. Click **Run baseline** to refresh it.")

    result = baseline.result
    alloc = allocation_frame(result)
    cols = st.columns(4)
    cols[0].metric("Capacity (m³)", f"{result.allocation.capacity:,.0f}")
    cols[1].metric("Allocated (m³)", f"{alloc['Allocated (m³)'].sum():,.0f}")
    cols[2].metric("Total demand (m³)", f"{alloc['Water demand (m³)'].sum():,.0f}")
    cols[3].metric("Binding constraint", result.allocation.binding_constraint.replace("_", " "))
    if result.no_water:
        st.warning("Capacity is zero, so no water can be allocated in this cycle.")

    st.markdown("**Allocation per farmer**")
    st.altair_chart(allocation_chart(alloc))
    st.dataframe(
        alloc,
        hide_index=True,
        column_config={
            name: st.column_config.NumberColumn(format="%.1f")
            for name in alloc.columns
            if name.endswith("(m³)")
        }
        | {
            "Priority": st.column_config.NumberColumn(format="%.3f"),
            "Satisfaction": st.column_config.NumberColumn(format="%.2f"),
        },
    )

    st.markdown("**Pump schedule**")
    slots = slots_frame(result)
    if slots.empty:
        st.info("No pump slots: there is no pump time or no water to deliver.")
    else:
        st.altair_chart(timeline_chart(slots))
        with st.expander(f"Slot list ({len(slots)} slots)"):
            st.dataframe(slots, hide_index=True)


def _number_columns(frame: pd.DataFrame) -> dict[str, st.column_config.NumberColumn]:
    """Display formats: volumes with one decimal, other numbers with three."""
    config: dict[str, st.column_config.NumberColumn] = {}
    for name in frame.columns:
        if name.endswith("(m³)"):
            config[name] = st.column_config.NumberColumn(format="%.1f")
        elif pd.api.types.is_float_dtype(frame[name]):
            config[name] = st.column_config.NumberColumn(format="%.3f")
    return config


def _show_frame(frame: pd.DataFrame) -> None:
    st.dataframe(frame, hide_index=True, column_config=_number_columns(frame))


def render_comparison(comparison: Comparison) -> None:
    """Per-Farmer and per-metric before-and-after tables (Req 11.3, 11.4)."""
    st.markdown("**Before and after: metrics**")
    _show_frame(metric_comparison_frame(comparison))
    st.markdown("**Before and after: farmers**")
    _show_frame(farmer_comparison_frame(comparison))


def _baseline_or_info(action: str) -> BaselineState | None:
    baseline: BaselineState | None = st.session_state.get(KEY_BASELINE)
    if baseline is None:
        st.info(f"Run the baseline allocation on the **Baseline** tab first, then {action}.")
    return baseline


def _warn_if_stale(state: OutageState | ShortageState, baseline: BaselineState, button: str) -> None:
    if state.baseline is not baseline:
        st.warning(f"The baseline was re-run after this scenario. Click **{button}** to refresh it.")


def render_outage_tab() -> None:
    """Outage inputs, revised schedule and allocations, and the comparison (Req 11.3)."""
    st.subheader("Electricity outage")
    baseline = _baseline_or_info("simulate a power cut on it")
    if baseline is None:
        return
    cycle_hours = baseline.result.config.cycle_days * 24
    st.caption(
        f"Times are hours from the start of the {cycle_hours:g}-hour cycle. Pump time at or after the "
        "outage start is cancelled, water pumped before it counts as delivered, and the remaining "
        "demand is re-allocated and rescheduled in the power windows after the outage ends."
    )
    c1, c2 = st.columns(2)
    start = c1.number_input("Outage start (h)", min_value=0.0, value=8.0, step=1.0, key="outage_start")
    end = c2.number_input("Outage end (h)", min_value=0.0, value=32.0, step=1.0, key="outage_end")
    outages = [Outage(float(start) * MINUTES_PER_HOUR, float(end) * MINUTES_PER_HOUR)]
    if st.checkbox("Add a second outage", key="outage2_enabled"):
        c3, c4 = st.columns(2)
        start2 = c3.number_input("Second outage start (h)", min_value=0.0, value=80.0, step=1.0, key="outage2_start")
        end2 = c4.number_input("Second outage end (h)", min_value=0.0, value=104.0, step=1.0, key="outage2_end")
        outages.append(Outage(float(start2) * MINUTES_PER_HOUR, float(end2) * MINUTES_PER_HOUR))

    if st.button("Run outage", key="run_outage", type="primary"):
        run_outage_scenario(baseline, tuple(outages))

    state: OutageState | None = st.session_state.get(KEY_OUTAGE)
    if state is None:
        st.info("Set the outage interval and click **Run outage**.")
        return
    _warn_if_stale(state, baseline, "Run outage")
    render_outage_result(state)


def render_outage_result(state: OutageState) -> None:
    result = state.result
    ordered = sorted(state.outages, key=lambda o: (o.start, o.end))
    intervals = ", ".join(
        f"{o.start / MINUTES_PER_HOUR:g}-{o.end / MINUTES_PER_HOUR:g} h" for o in ordered
    )
    applied = state.revisions_added
    if applied == 0:
        st.info(
            f"The outage ({intervals}) overlaps no pump slot, so the schedule and allocations "
            "are unchanged and no ledger revision was added."
        )
    else:
        skipped = len(state.outages) - applied
        message = (
            f"Outage {intervals} applied. Cycle {result.cycle_id} is now at revision "
            f"{result.revision} ({applied} new ledger revision{'s' if applied != 1 else ''})."
        )
        if skipped:
            message += f" {skipped} outage overlapped no remaining pump slot and was skipped."
        st.success(message)

    alloc = outage_allocation_frame(result)
    cols = st.columns(4)
    cols[0].metric("Delivered before outage (m³)", f"{sum(result.delivered.values()):,.0f}")
    revised_cap = "-" if result.revised_capacity is None else f"{result.revised_capacity:,.0f}"
    cols[1].metric("Revised capacity (m³)", revised_cap)
    cols[2].metric("Final allocated (m³)", f"{alloc['Allocated (m³)'].sum():,.0f}")
    cols[3].metric("Unscheduled (m³)", f"{alloc['Unscheduled (m³)'].sum():,.0f}")

    st.markdown("**Revised pump schedule**")
    slots = slots_frame(result)
    if slots.empty:
        st.info("No pump slots remain after the outage.")
    else:
        st.altair_chart(outage_timeline_chart(slots, ordered))
        with st.expander(f"Slot list ({len(slots)} slots)"):
            _show_frame(slots)

    st.markdown("**Revised allocation per farmer**")
    _show_frame(alloc)
    render_comparison(state.comparison)


def render_shortage_tab() -> None:
    """Shortage inputs, revised allocations, essential shortfall, and the comparison (Req 11.4)."""
    st.subheader("Groundwater shortage")
    baseline = _baseline_or_info("simulate a groundwater shortage")
    if baseline is None:
        return
    cfg = baseline.result.config
    st.caption(
        f"Cuts Available_Water ({cfg.available_water:,.0f} m³) and the Extraction_Limit "
        f"({cfg.extraction_limit:,.0f} m³) by the given percentages, from 0 to 100, and re-runs the "
        "baseline cycle for the same farmers with the same allocation history."
    )
    c1, c2 = st.columns(2)
    available_pct = c1.number_input("Available water reduction (%)", value=30.0, step=5.0, key="available_pct")
    extraction_pct = c2.number_input("Extraction limit reduction (%)", value=30.0, step=5.0, key="extraction_pct")

    if st.button("Run shortage", key="run_shortage", type="primary"):
        run_shortage_scenario(baseline, Shortage(float(available_pct), float(extraction_pct)))

    state: ShortageState | None = st.session_state.get(KEY_SHORTAGE)
    if state is None:
        st.info("Set the reduction percentages and click **Run shortage**.")
        return
    _warn_if_stale(state, baseline, "Run shortage")
    render_shortage_result(state)


def render_shortage_result(state: ShortageState) -> None:
    result = state.result
    cfg = result.config
    st.caption(
        f"Reductions applied: Available_Water {state.shortage.available_reduction_pct:g}%, "
        f"Extraction_Limit {state.shortage.extraction_reduction_pct:g}%."
    )
    cols = st.columns(4)
    cols[0].metric("Reduced available water (m³)", f"{cfg.available_water:,.0f}")
    cols[1].metric("Reduced extraction limit (m³)", f"{cfg.extraction_limit:,.0f}")
    cols[2].metric("Capacity (m³)", f"{result.allocation.capacity:,.0f}")
    cols[3].metric("Binding constraint", result.allocation.binding_constraint.replace("_", " "))

    alloc = shortage_allocation_frame(result)
    shortfall = alloc["Essential shortfall (m³)"]
    if result.no_water:
        st.warning("No water is available: the reduced Capacity is zero, so every allocation is zero.")
    elif shortfall.sum() > EPS:
        st.warning(
            f"Capacity is below total essential demand ({alloc['Essential demand (m³)'].sum():,.0f} m³). "
            f"{int((shortfall > EPS).sum())} farmers fall short of their essential demand by "
            f"{shortfall.sum():,.1f} m³ in total."
        )
    else:
        st.success("Every farmer still receives at least their essential demand.")

    st.markdown("**Revised allocation per farmer**")
    st.altair_chart(allocation_chart(alloc))
    _show_frame(alloc)
    render_comparison(state.comparison)


@dataclass(frozen=True)
class ExplainSource:
    """One result that the Explain tab can explain."""

    result: CycleResult
    ledger: AllocationLedger  # ledger the result was recorded in
    baseline: CycleResult | None  # result to compare against, None for the baseline itself


def explain_sources(baseline: BaselineState) -> dict[str, ExplainSource]:
    """The Baseline result plus the Outage and Shortage results that have been run.

    A scenario is explained against the baseline it was run on, so its
    ``delta_vs_baseline`` matches its own comparison table (Req 10.6).
    """
    sources = {
        EXPLAIN_BASELINE: ExplainSource(baseline.result, st.session_state[KEY_LEDGER], None),
    }
    outage: OutageState | None = st.session_state.get(KEY_OUTAGE)
    if outage is not None:
        sources[EXPLAIN_OUTAGE] = ExplainSource(outage.result, outage.ledger, outage.baseline.result)
    shortage: ShortageState | None = st.session_state.get(KEY_SHORTAGE)
    if shortage is not None:
        sources[EXPLAIN_SHORTAGE] = ExplainSource(shortage.result, shortage.ledger, shortage.baseline.result)
    return sources


def cycles_considered(ledger: AllocationLedger, cycle_id: str, window: int = DEFAULT_WINDOW) -> int:
    """Number of ledger cycles used for the Under_Service_Score of ``cycle_id``.

    These are the cycles recorded before ``cycle_id`` first appeared, capped at ``window``.
    """
    return min(window, len(ledger_before_cycle(ledger, cycle_id).cycle_ids()))


def explain_source(source: ExplainSource) -> dict[str, Explanation]:
    """Explanations for every Farmer of ``source``. Raises ``FairFlowError``."""
    history = ledger_before_cycle(source.ledger, source.result.cycle_id)
    scores = history.under_service_scores(sorted(source.result.demands), window=DEFAULT_WINDOW)
    considered = cycles_considered(source.ledger, source.result.cycle_id)
    return explain(source.result, scores, considered, baseline=source.baseline)


def explanation_frame(e: Explanation) -> pd.DataFrame:
    """Key-value table of the fields of one explanation."""
    label = CONSTRAINT_LABELS.get(e.binding_constraint, e.binding_constraint)
    rows = [
        ("Water demand (m³)", f"{e.demand:,.1f}"),
        ("Essential demand (m³)", f"{e.essential:,.1f}"),
        ("Urgency weight", f"{e.urgency:.2f}"),
        ("Under-service score", f"{e.under_service:.3f}"),
        ("History priority increase (%)", f"{e.history_boost_pct:.1f}"),
        ("Cycles considered", str(e.cycles_considered)),
        ("Priority weight", f"{e.priority:.3f}"),
        ("Essential granted (m³)", f"{e.essential_granted:,.1f}"),
        ("Granted beyond essential (m³)", f"{e.extra_granted:,.1f}"),
        ("Allocated (m³)", f"{e.allocated:,.1f}"),
        ("Binding constraint", label),
    ]
    if e.delta_vs_baseline is not None:
        rows.append(("Change vs baseline (m³)", f"{e.delta_vs_baseline:+,.1f}"))
    return pd.DataFrame(rows, columns=["Field", "Value"])


def render_explain_tab() -> None:
    """The selected Farmer's explanation for the chosen result (Req 11.5, 10.6)."""
    st.subheader("Explain an allocation")
    baseline = _baseline_or_info("pick a farmer to see why they received their water")
    if baseline is None:
        return
    sources = explain_sources(baseline)
    choice = st.radio("Result to explain", list(sources), horizontal=True, key="explain_scenario")
    source = sources.get(choice, sources[EXPLAIN_BASELINE])
    if source.baseline is not None and source.baseline is not baseline.result:
        st.warning("The baseline was re-run after this scenario. The change shown is against the baseline it was run on.")

    farmer_ids = sorted(source.result.demands)
    farmer_id = st.selectbox("Farmer", farmer_ids, key="explain_farmer")
    if farmer_id not in farmer_ids:
        farmer_id = farmer_ids[0]
    try:
        explanations = explain_source(source)
    except FairFlowError as exc:
        st.error(str(exc))
        return
    explanation = explanations[farmer_id]
    st.markdown(f"**{choice}: farmer {farmer_id}**")
    st.write(explanation.text)
    st.dataframe(explanation_frame(explanation), hide_index=True)


def ledger_frame(ledger: AllocationLedger) -> pd.DataFrame:
    """One row per ledger record, in insertion order (Req 11.6)."""
    columns = ["cycle_id", "revision", "farmer_id", "demand", "essential", "allocated", "satisfaction"]
    return pd.DataFrame([asdict(r) for r in ledger.records()], columns=columns)


def scores_frame(scores: Mapping[str, float]) -> pd.DataFrame:
    return pd.DataFrame(
        [{"Farmer": fid, "Under-service score": scores[fid]} for fid in sorted(scores)],
        columns=["Farmer", "Under-service score"],
    )


def history_ledgers(baseline: BaselineState) -> dict[str, AllocationLedger]:
    """The baseline ledger plus the ledgers of the scenarios that have been run."""
    ledgers = {HISTORY_BASELINE: st.session_state[KEY_LEDGER]}
    outage: OutageState | None = st.session_state.get(KEY_OUTAGE)
    if outage is not None:
        ledgers[HISTORY_OUTAGE] = outage.ledger
    shortage: ShortageState | None = st.session_state.get(KEY_SHORTAGE)
    if shortage is not None:
        ledgers[HISTORY_SHORTAGE] = shortage.ledger
    return ledgers


def render_history_tab() -> None:
    """Allocation_Ledger records and each Farmer's Under_Service_Score (Req 11.6)."""
    st.subheader("Allocation history")
    baseline = _baseline_or_info("open the allocation history")
    if baseline is None:
        return
    ledgers = history_ledgers(baseline)
    choice = st.radio("Ledger", list(ledgers), horizontal=True, key="history_ledger")
    ledger = ledgers.get(choice, ledgers[HISTORY_BASELINE])

    records = ledger_frame(ledger)
    farmer_ids = sorted({f.farmer_id for f in baseline.network.farmers} | set(records["farmer_id"]))
    try:
        scores = ledger.under_service_scores(farmer_ids, window=DEFAULT_WINDOW)
    except FairFlowError as exc:
        st.error(str(exc))
        return

    cycles = ledger.cycle_ids()
    st.caption(
        f"{len(records)} records over {len(cycles)} cycle{'s' if len(cycles) != 1 else ''}. "
        f"Records are only ever appended; an outage adds a new revision of the same cycle."
    )
    st.markdown("**Ledger records**")
    st.dataframe(
        records,
        hide_index=True,
        column_config={
            "demand": st.column_config.NumberColumn(format="%.1f"),
            "essential": st.column_config.NumberColumn(format="%.1f"),
            "allocated": st.column_config.NumberColumn(format="%.1f"),
            "satisfaction": st.column_config.NumberColumn(format="%.3f"),
        },
    )

    st.markdown(f"**Under-service score per farmer** (latest revision of the last {DEFAULT_WINDOW} cycles)")
    st.caption(
        "Network mean satisfaction minus the farmer's mean satisfaction, limited to 0..1. "
        "A higher score raises the farmer's priority in the next cycle."
    )
    score_table = scores_frame(scores)
    st.altair_chart(
        alt.Chart(score_table)
        .mark_bar()
        .encode(
            x=alt.X("Farmer:N", sort=None),
            y=alt.Y("Under-service score:Q", scale=alt.Scale(domain=[0, max(0.05, float(score_table["Under-service score"].max()))])),
            tooltip=["Farmer", alt.Tooltip("Under-service score:Q", format=".3f")],
        )
    )
    st.dataframe(
        score_table,
        hide_index=True,
        column_config={"Under-service score": st.column_config.NumberColumn(format="%.3f")},
    )


# --------------------------------------------------------------------------- app


def main() -> None:
    st.set_page_config(page_title="FairFlow", layout="wide")
    st.title("FairFlow: fair irrigation for shared water")
    inputs = render_sidebar()
    network = current_network(inputs)

    farmers_tab, baseline_tab, outage_tab, shortage_tab, explain_tab, history_tab = st.tabs(
        ["Farmers", "Baseline", "Outage", "Shortage", "Explain", "History"]
    )
    with farmers_tab:
        render_farmers_tab(network)
    with baseline_tab:
        render_baseline_tab(network)
    with outage_tab:
        render_outage_tab()
    with shortage_tab:
        render_shortage_tab()
    with explain_tab:
        render_explain_tab()
    with history_tab:
        render_history_tab()


main()
