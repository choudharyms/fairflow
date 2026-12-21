"""Cycles pages (Req 11.5, 11.6, 14.11, 15.6, 16.2).

* ``GET /cycles`` lists the committed cycles, newest first. Committee_Members
  see a "Run cycle" form; Visitors see a sign-in hint.
* ``POST /cycles`` checks the anti-forgery token, requires a Committee_Member,
  and commits the next Allocation_Cycle. Success answers 303 to the new
  cycle's page. With no stored Farmers the list is re-rendered with status
  422 and the message, and nothing is committed (Req 14.11).
* ``GET /cycles/{cycle_id}`` rebuilds a committed cycle from its snapshot and
  shows the summary, the allocation chart and table, the timeline and slot
  table, and the explanation of one Farmer chosen with ``?farmer=`` (a GET
  form, so no JavaScript is needed). Unknown cycles give 404. A cycle that
  does not rebuild to its stored records shows an error page with status 409
  and no numbers.

Farmer names come from the cycle's snapshot, because Farmers may have been
edited or deleted since. Names link to the Farmer page only while the Farmer
still exists.
"""

from __future__ import annotations

import math
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from fairflow.errors import ValidationError
from fairflow.explain import CONSTRAINT_LABELS
from fairflow.metrics import compute_metrics
from fairflow.web.auth import check_csrf, require_member
from fairflow.web.charts import allocation_chart, timeline_chart
from fairflow.web.deps import flash, get_store, redirect, render
from fairflow.web.services import CycleNotFound, InconsistentCycle, commit_cycle, cycle_explanations
from fairflow.web.store import Store

router = APIRouter()

MINUTES_PER_DAY = 1440.0


def _clock(minutes: float, *, is_end: bool = False) -> str:
    """``Day N HH:MM`` for minutes from the cycle start.

    An end time at exactly midnight is shown as 24:00 of the day it closes.
    """
    total = int(round(minutes))
    day, rest = divmod(total, int(MINUTES_PER_DAY))
    if is_end and rest == 0 and day > 0:
        day, rest = day - 1, int(MINUTES_PER_DAY)
    return f"Day {day + 1} {rest // 60:02d}:{rest % 60:02d}"


def _list_context(store: Store, error: str | None = None) -> dict[str, Any]:
    return {
        "cycles": list(reversed(store.list_cycles())),
        "farmer_count": len(store.list_farmers()),
        "error": error,
    }


@router.get("/cycles")
def cycle_list(request: Request) -> Response:
    return render(request, "cycles/list.html", _list_context(get_store(request)), nav="cycles")


@router.post("/cycles")
async def cycle_run(request: Request) -> Response:
    form = await request.form()
    check_csrf(request, form)
    user = require_member(request)
    store = get_store(request)
    try:
        result = await run_in_threadpool(commit_cycle, store, user)
    except ValidationError as exc:
        context = await run_in_threadpool(_list_context, store, exc.message)
        return render(request, "cycles/list.html", context, status_code=422, nav="cycles")
    flash(request, f"Cycle {result.cycle_id} committed.")
    return redirect(f"/cycles/{result.cycle_id}")


@router.get("/cycles/{cycle_id}")
def cycle_detail(request: Request, cycle_id: str, farmer: str | None = None) -> Response:
    store = get_store(request)
    snapshot = store.get_cycle(cycle_id)
    if snapshot is None:
        raise HTTPException(status_code=404)
    try:
        result, explanations = cycle_explanations(store, cycle_id)
    except CycleNotFound:
        raise HTTPException(status_code=404) from None
    except InconsistentCycle as exc:
        return render(
            request,
            "cycles/inconsistent.html",
            {"cycle_id": cycle_id, "message": str(exc)},
            status_code=409,
            nav="cycles",
        )

    names = {f.farmer_id: f.name for f in snapshot.farmers}
    positions = {f.farmer_id: f.position for f in snapshot.farmers}
    existing = {f.farmer_id for f in store.list_farmers()}
    metrics = compute_metrics(result, positions)
    unscheduled = result.schedule.unscheduled

    rows = [
        {
            "farmer_id": a.farmer_id,
            "name": names.get(a.farmer_id, a.farmer_id),
            "exists": a.farmer_id in existing,
            "demand": a.demand,
            "essential": a.essential,
            "priority": a.priority,
            "allocated": a.total,
            "satisfaction": metrics.satisfaction.get(a.farmer_id, 1.0),
            "unscheduled": unscheduled.get(a.farmer_id, 0.0),
        }
        for a in result.allocation.allocations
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

    farmer_ids = [row["farmer_id"] for row in rows]
    selected = farmer if farmer in explanations else (farmer_ids[0] if farmer_ids else None)

    head_tail_gap = metrics.head_tail_gap
    context = {
        "snapshot": snapshot,
        "cycle_id": cycle_id,
        "capacity": result.allocation.capacity,
        "constraint_label": CONSTRAINT_LABELS.get(
            result.allocation.binding_constraint, result.allocation.binding_constraint
        ),
        "total_demand": math.fsum(a.demand for a in result.allocation.allocations),
        "total_allocated": result.allocation.total_allocated,
        "fairness_index": metrics.fairness_index,
        "head_tail_gap": head_tail_gap if math.isfinite(head_tail_gap) else None,
        "history_boost": snapshot.history_boost,
        "rows": rows,
        "slots": slots,
        "unscheduled_total": math.fsum(unscheduled.values()),
        "allocation_chart": allocation_chart(result, names),
        "timeline_chart": timeline_chart(result, names),
        "farmer_options": [(fid, f"{names.get(fid, fid)} ({fid})") for fid in farmer_ids],
        "selected": selected,
        "selected_name": names.get(selected, selected) if selected else None,
        "explanation": explanations.get(selected) if selected else None,
    }
    return render(request, "cycles/detail.html", context, nav="cycles")
