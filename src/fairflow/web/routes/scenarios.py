"""Scenarios pages (Req 11.7, 11.8, 11.9, 11.11, 16.1).

* ``GET /scenarios`` lists the committed cycles with links to both what-if
  pages. With no cycles it links to the Cycles page.
* ``GET /cycles/{cycle_id}/outage?start=&end=&start2=&end2=&farmer=`` applies
  one or two Outages, given in hours from the cycle start, to the committed
  cycle and shows the revised slots, the revised allocations, the comparison
  with the committed cycle, and one Farmer's explanation.
* ``GET /cycles/{cycle_id}/shortage?available_pct=&extraction_pct=&farmer=``
  re-plans the committed cycle with reduced source limits and shows the
  reduced Capacity, the allocations with each Farmer's Essential_Demand
  shortfall, the comparison, and one Farmer's explanation.

Both scenario pages are GET forms open to Visitors. They run on in-memory
ledgers through ``web.services`` and never write to the Data_Store. Without
query values the page shows only the form. Invalid values re-render the form
with status 422, the submitted values, and the message next to the field.
Unknown cycles give 404 and inconsistent cycles the 409 page of the cycle
pages. The explanation selector repeats the scenario values as hidden inputs,
so choosing another Farmer keeps the scenario.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from fairflow.errors import ValidationError
from fairflow.explain import CONSTRAINT_LABELS
from fairflow.metrics import METRIC_NAMES
from fairflow.models import EPS
from fairflow.web.charts import allocation_chart, timeline_chart
from fairflow.web.deps import get_store, render
from fairflow.web.forms import (
    OUTAGE_FIELDS,
    SHORTAGE_FIELDS,
    error_message,
    format_time,
    parse_outage_query,
    parse_shortage_query,
)
from fairflow.web.routes.cycles import MINUTES_PER_DAY, _clock
from fairflow.web.services import (
    CycleNotFound,
    InconsistentCycle,
    ScenarioView,
    run_outage,
    run_shortage,
)
from fairflow.web.types import CycleSnapshot

router = APIRouter()

METRIC_LABELS: Mapping[str, str] = {
    "demand_satisfaction": "Total demand satisfaction",
    "utilization": "Water utilization",
    "fairness_index": "Fairness index",
    "min_satisfaction": "Lowest satisfaction",
    "head_tail_gap": "Head–tail gap",
}
"""Display names of the scalar metrics, in ``METRIC_NAMES`` order."""

FRACTION_METRICS = frozenset({"demand_satisfaction", "utilization", "min_satisfaction", "head_tail_gap"})
"""Metrics shown as percentages; the others are shown as plain numbers."""


def _clean(value: float, tolerance: float = EPS) -> float:
    """``value`` with rounding noise below ``tolerance`` shown as 0 (avoids "-0.0")."""
    return 0.0 if abs(value) <= tolerance else float(value)


def _inconsistent(request: Request, cycle_id: str, exc: Exception) -> Response:
    return render(
        request,
        "cycles/inconsistent.html",
        {"cycle_id": cycle_id, "message": str(exc)},
        status_code=409,
        nav="scenarios",
    )


def _snapshot_or_404(request: Request, cycle_id: str) -> CycleSnapshot:
    snapshot = get_store(request).get_cycle(cycle_id)
    if snapshot is None:
        raise HTTPException(status_code=404)
    return snapshot


def _comparison_context(view: ScenarioView, names: Mapping[str, str]) -> dict[str, Any]:
    """Rows of the per-metric and per-Farmer comparison tables."""
    comparison = view.comparison
    before, after = comparison.before.scalars(), comparison.after.scalars()
    metric_rows = [
        {
            "key": name,
            "label": METRIC_LABELS.get(name, name),
            "fraction": name in FRACTION_METRICS,
            "before": before[name],
            "after": after[name],
            "delta": _clean(comparison.metric_delta[name], 1e-9),
        }
        for name in METRIC_NAMES
    ]
    farmer_rows = [
        {
            "farmer_id": fid,
            "name": names.get(fid, fid),
            "allocation_before": comparison.before.allocation[fid],
            "allocation_after": comparison.after.allocation[fid],
            "allocation_delta": _clean(comparison.allocation_delta[fid]),
            "satisfaction_before": comparison.before.satisfaction[fid],
            "satisfaction_after": comparison.after.satisfaction[fid],
            "satisfaction_delta": _clean(comparison.satisfaction_delta[fid], 1e-9),
        }
        for fid in sorted(comparison.allocation_delta)
    ]
    return {"metric_rows": metric_rows, "comparison_rows": farmer_rows}


def _explanation_context(
    view: ScenarioView, names: Mapping[str, str], farmer: str | None
) -> dict[str, Any]:
    farmer_ids = sorted(view.explanations)
    selected = farmer if farmer in view.explanations else (farmer_ids[0] if farmer_ids else None)
    return {
        "farmer_options": [(fid, f"{names.get(fid, fid)} ({fid})") for fid in farmer_ids],
        "selected": selected,
        "selected_name": names.get(selected, selected) if selected else None,
        "explanation": view.explanations.get(selected) if selected else None,
    }


def _base_context(request: Request, snapshot: CycleSnapshot) -> dict[str, Any]:
    existing = {f.farmer_id for f in get_store(request).list_farmers()}
    return {
        "cycle_id": snapshot.cycle_id,
        "snapshot": snapshot,
        "names": {f.farmer_id: f.name for f in snapshot.farmers},
        "existing": existing,
        "errors": {},
        "raw": {},
        "submitted": False,
        "view": None,
    }


def _run(
    request: Request,
    template: str,
    context: dict[str, Any],
    runner: Callable[[], ScenarioView],
    error_field: str,
) -> ScenarioView | Response:
    """Run the scenario; return the view, or the 409 / 422 response."""
    try:
        return runner()
    except CycleNotFound:
        raise HTTPException(status_code=404) from None
    except InconsistentCycle as exc:
        return _inconsistent(request, context["cycle_id"], exc)
    except ValidationError as exc:
        context["errors"] = {error_field: error_message(exc)}
        return render(request, template, context, status_code=422, nav="scenarios")


# --------------------------------------------------------------------------- chooser


@router.get("/scenarios")
def scenario_index(request: Request) -> Response:
    cycles = list(reversed(get_store(request).list_cycles()))
    return render(request, "scenarios/index.html", {"cycles": cycles}, nav="scenarios")


# --------------------------------------------------------------------------- outage


def _daily_windows(snapshot: CycleSnapshot) -> list[dict[str, str]]:
    """The Power_Windows of the first day, as clock times and hours from the cycle start."""
    rows = []
    for w in sorted(snapshot.config.windows, key=lambda w: (w.start, w.end)):
        if w.start >= MINUTES_PER_DAY:
            break
        end = min(w.end, MINUTES_PER_DAY)
        rows.append(
            {
                "clock": f"{format_time(int(round(w.start)))}–{format_time(int(round(end)))}",
                "hours": f"{w.start / 60:g}–{end / 60:g}",
            }
        )
    return rows


@router.get("/cycles/{cycle_id}/outage")
def outage_page(request: Request, cycle_id: str, farmer: str | None = None) -> Response:
    snapshot = _snapshot_or_404(request, cycle_id)
    template = "scenarios/outage.html"
    context = _base_context(request, snapshot)
    context.update(
        {
            "cycle_hours": snapshot.config.cycle_days * 24,
            "daily_windows": _daily_windows(snapshot),
        }
    )
    parsed = parse_outage_query(request.query_params)
    context.update({"raw": dict(parsed.raw), "submitted": parsed.submitted})
    hidden = {name: parsed.raw.get(name, "") for name in OUTAGE_FIELDS}
    context["hidden"] = hidden
    if not parsed.submitted:
        return render(request, template, context, nav="scenarios")
    if not parsed.ok:
        context["errors"] = dict(parsed.errors)
        return render(request, template, context, status_code=422, nav="scenarios")

    outages = parsed.value or []
    store = get_store(request)
    outcome = _run(request, template, context, lambda: run_outage(store, cycle_id, outages), "start")
    if isinstance(outcome, Response):
        return outcome
    view = outcome
    context["view"] = view
    context["outages"] = [
        {"start": _clock(o.start), "end": _clock(o.end, is_end=True)}
        for o in sorted(outages, key=lambda o: (o.start, o.end))
    ]
    if not view.changed:
        return render(request, template, context, nav="scenarios")

    names = context["names"]
    result, baseline = view.result, view.baseline
    baseline_totals = baseline.totals()
    final_totals = result.totals()
    revised_totals = result.revised_allocation.totals() if result.revised_allocation else {}
    rows = [
        {
            "farmer_id": fid,
            "name": names.get(fid, fid),
            "exists": fid in context["existing"],
            "original": baseline_totals.get(fid, 0.0),
            "delivered": result.delivered.get(fid, 0.0),
            "revised": revised_totals.get(fid, 0.0),
            "final": final_totals.get(fid, 0.0),
            "change": _clean(final_totals.get(fid, 0.0) - baseline_totals.get(fid, 0.0)),
        }
        for fid in sorted(final_totals)
    ]
    slots = [
        {
            "name": names.get(s.farmer_id, s.farmer_id),
            "farmer_id": s.farmer_id,
            "start": _clock(s.start),
            "end": _clock(s.end, is_end=True),
            "volume": s.volume,
        }
        for s in sorted(result.schedule.slots, key=lambda s: (s.start, s.farmer_id))
    ]
    unscheduled = result.schedule.unscheduled
    context.update(
        {
            "rows": rows,
            "slots": slots,
            "revision": result.revision,
            "applied": result.revision - baseline.revision,
            "delivered_total": math.fsum(result.delivered.values()),
            "revised_capacity": result.revised_capacity or 0.0,
            "original_capacity": baseline.allocation.capacity,
            "baseline_total": baseline.allocation.total_allocated,
            "final_total": result.allocation.total_allocated,
            "unscheduled_total": math.fsum(unscheduled.values()),
            "constraint_label": CONSTRAINT_LABELS.get(
                result.allocation.binding_constraint, result.allocation.binding_constraint
            ),
            "timeline_chart": timeline_chart(result, names, outages),
        }
    )
    context.update(_comparison_context(view, names))
    context.update(_explanation_context(view, names, farmer))
    return render(request, template, context, nav="scenarios")


# --------------------------------------------------------------------------- shortage


@router.get("/cycles/{cycle_id}/shortage")
def shortage_page(request: Request, cycle_id: str, farmer: str | None = None) -> Response:
    snapshot = _snapshot_or_404(request, cycle_id)
    template = "scenarios/shortage.html"
    context = _base_context(request, snapshot)
    parsed = parse_shortage_query(request.query_params)
    context.update({"raw": dict(parsed.raw), "submitted": parsed.submitted})
    context["hidden"] = {name: parsed.raw.get(name, "") for name in SHORTAGE_FIELDS}
    if not parsed.submitted:
        return render(request, template, context, nav="scenarios")
    if not parsed.ok:
        context["errors"] = dict(parsed.errors)
        return render(request, template, context, status_code=422, nav="scenarios")

    shortage = parsed.value
    store = get_store(request)
    outcome = _run(
        request, template, context, lambda: run_shortage(store, cycle_id, shortage), "available_pct"
    )
    if isinstance(outcome, Response):
        return outcome
    view = outcome
    names = context["names"]
    result, baseline = view.result, view.baseline
    baseline_totals = baseline.totals()
    rows = [
        {
            "farmer_id": a.farmer_id,
            "name": names.get(a.farmer_id, a.farmer_id),
            "exists": a.farmer_id in context["existing"],
            "demand": a.demand,
            "essential": a.essential,
            "baseline": baseline_totals.get(a.farmer_id, 0.0),
            "allocated": a.total,
            "change": _clean(a.total - baseline_totals.get(a.farmer_id, 0.0)),
            "shortfall": _clean(result.essential_shortfall.get(a.farmer_id, 0.0)),
        }
        for a in result.allocation.allocations
    ]
    context.update(
        {
            "view": view,
            "shortage": shortage,
            "rows": rows,
            "original_config": snapshot.config,
            "reduced_config": result.config,
            "original_capacity": baseline.allocation.capacity,
            "capacity": result.allocation.capacity,
            "constraint_label": CONSTRAINT_LABELS.get(
                result.allocation.binding_constraint, result.allocation.binding_constraint
            ),
            "total_essential": math.fsum(a.essential for a in result.allocation.allocations),
            "total_allocated": result.allocation.total_allocated,
            "shortfall_total": math.fsum(row["shortfall"] for row in rows),
            "no_water": result.no_water,
            "allocation_chart": allocation_chart(result, names),
        }
    )
    context.update(_comparison_context(view, names))
    context.update(_explanation_context(view, names, farmer))
    return render(request, template, context, nav="scenarios")
