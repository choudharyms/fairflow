"""Farmers pages: list, add, edit, detail, advance stage, delete, demo network.

Routes (Req 11.3, 11.4, 11.11, 14.1 to 14.5, 14.8 to 14.10, 16.2, 16.3):

* ``GET /farmers`` lists the stored Farmers with their Water_Demand under the
  stored Cycle_Config. When no Farmers are stored it shows the form that loads
  a simulated Farmer_Network (members) or a hint to sign in (Visitors).
* ``GET /farmers/new`` and ``POST /farmers`` add a Farmer (members).
* ``POST /farmers/demo`` loads a simulated network into an empty store (members).
* ``GET /farmers/{id}`` shows the stored fields, demands, ledger records,
  Under_Service_Score, and the explanation from the latest committed cycle
  that includes the Farmer.
* ``GET /farmers/{id}/edit`` and ``POST /farmers/{id}`` edit a Farmer (members).
* ``POST /farmers/{id}/advance-stage`` advances the Growth_Stage (members).
* ``GET /farmers/{id}/delete`` asks for confirmation and
  ``POST /farmers/{id}/delete`` deletes the Farmer (members).

POST handlers check, in this order: ``check_csrf`` (403, Req 16.9),
``require_member`` (a Visitor gets a 303 to ``/login?next=...``), the Farmer
exists (404), and then the submitted values (422 with field messages). Success answers with a
flash message and a 303 redirect.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from fairflow.catalog import CATALOGUE, STAGES
from fairflow.demand import compute_demand, compute_demands
from fairflow.errors import ValidationError
from fairflow.ledger import DEFAULT_WINDOW
from fairflow.models import Farmer
from fairflow.registry import FarmRegistry
from fairflow.web import services
from fairflow.web.auth import check_csrf, require_member
from fairflow.web.deps import flash, get_store, redirect, render
from fairflow.web.forms import (
    FARMER_FIELDS,
    error_message,
    farmer_form_values,
    parse_farmer_form,
)
from fairflow.web.store import Store
from fairflow.web.types import FarmerFields

router = APIRouter()

STAGE_LABELS: Mapping[str, str] = {
    "initial": "Initial",
    "development": "Development",
    "mid_season": "Mid-season",
    "late": "Late",
}
CROP_OPTIONS: tuple[tuple[str, str], ...] = tuple(
    (crop, crop.capitalize()) for crop in sorted(CATALOGUE)
)
STAGE_OPTIONS: tuple[tuple[str, str], ...] = tuple(
    (stage, STAGE_LABELS.get(stage, stage)) for stage in STAGES
)

DEMO_DEFAULT_SEED = 42
DEMO_DEFAULT_COUNT = 12
DEMO_MAX_COUNT = 100
DEMO_MAX_SEED = 2**31 - 1

INCONSISTENT_CYCLE = (
    "The stored cycle {cycle_id} does not match its snapshot, so its explanation cannot be shown."
)


def _labels() -> dict[str, Any]:
    return {
        "stage_labels": STAGE_LABELS,
        "crop_options": CROP_OPTIONS,
        "stage_options": STAGE_OPTIONS,
        "final_stage": STAGES[-1],
    }


def _farmer_or_404(store: Store, farmer_id: str) -> Farmer:
    farmer = store.get_farmer(farmer_id)
    if farmer is None:
        raise HTTPException(status_code=404)
    return farmer


def _farmer_from(farmer_id: str, fields: FarmerFields) -> Farmer:
    return Farmer(farmer_id=farmer_id, **dataclasses.asdict(fields))


def _field_for(exc: ValidationError) -> str:
    return exc.field if exc.field in FARMER_FIELDS else "name"


# --------------------------------------------------------------------------- list


def _list_context(store: Store) -> dict[str, Any]:
    farmers = store.list_farmers()
    demands = compute_demands(farmers, store.get_config()) if farmers else {}
    return {
        "farmers": farmers,
        "demands": demands,
        "total_demand": sum(d.demand for d in demands.values()),
        **_labels(),
    }


def _render_list(
    request: Request,
    store: Store,
    demo_values: Mapping[str, str] | None = None,
    demo_errors: Mapping[str, str] | None = None,
    status_code: int = 200,
) -> Response:
    context = _list_context(store)
    context["demo_values"] = demo_values or {
        "seed": str(DEMO_DEFAULT_SEED),
        "count": str(DEMO_DEFAULT_COUNT),
    }
    context["demo_errors"] = demo_errors or {}
    context["demo_max_count"] = DEMO_MAX_COUNT
    return render(request, "farmers/list.html", context, status_code=status_code, nav="farmers")


@router.get("/farmers")
def farmers_list(request: Request) -> Response:
    return _render_list(request, get_store(request))


# --------------------------------------------------------------------------- add


def _render_form(
    request: Request,
    *,
    farmer: Farmer | None,
    values: Mapping[str, str],
    errors: Mapping[str, str],
    status_code: int = 200,
) -> Response:
    context = {
        "farmer": farmer,
        "values": values,
        "errors": errors,
        "action": "/farmers" if farmer is None else f"/farmers/{farmer.farmer_id}",
        **_labels(),
    }
    return render(request, "farmers/form.html", context, status_code=status_code, nav="farmers")


@router.get("/farmers/new")
def farmer_new(request: Request) -> Response:
    require_member(request)
    empty = {name: "" for name in FARMER_FIELDS}
    return _render_form(request, farmer=None, values=empty, errors={})


@router.post("/farmers")
async def farmer_create(request: Request) -> Response:
    form = await request.form()
    check_csrf(request, form)
    require_member(request)
    parsed = parse_farmer_form(form)
    if not parsed.ok:
        return _render_form(request, farmer=None, values=parsed.raw, errors=parsed.errors, status_code=422)
    store = get_store(request)
    try:
        farmer = await run_in_threadpool(store.add_farmer, parsed.value)
    except ValidationError as exc:
        return _render_form(
            request,
            farmer=None,
            values=parsed.raw,
            errors={_field_for(exc): error_message(exc)},
            status_code=422,
        )
    flash(request, f"Added {farmer.name} as {farmer.farmer_id}.")
    return redirect("/farmers")


# --------------------------------------------------------------------------- demo network


def _parse_whole(
    text: str, name: str, low: int | None, high: int, errors: dict[str, str]
) -> int | None:
    """Parse a whole number at most ``high`` (and at least ``low`` when given)."""
    if text == "":
        errors[name] = "This field is required."
        return None
    try:
        value = int(text)
    except ValueError:
        errors[name] = "Enter a whole number."
        return None
    if value > high or (low is not None and value < low):
        errors[name] = (
            f"Enter a whole number from {low} to {high}."
            if low is not None
            else f"Enter a whole number of at most {high}."
        )
        return None
    return value


@router.post("/farmers/demo")
async def farmers_demo(request: Request) -> Response:
    form = await request.form()
    check_csrf(request, form)
    require_member(request)
    store = get_store(request)
    if await run_in_threadpool(store.list_farmers):
        flash(request, "A simulated network can only be loaded when no Farmers are stored.", kind="error")
        return redirect("/farmers")

    raw = {name: str(form.get(name) or "").strip() for name in ("seed", "count")}
    errors: dict[str, str] = {}
    seed = _parse_whole(raw["seed"], "seed", 0, DEMO_MAX_SEED, errors)
    # The lower bound of 10 is left to the Network_Generator (Req 1.2); the
    # upper bound keeps the request small.
    count = _parse_whole(raw["count"], "count", None, DEMO_MAX_COUNT, errors)
    if errors:
        return _render_list(request, store, demo_values=raw, demo_errors=errors, status_code=422)
    try:
        farmers = await run_in_threadpool(store.load_demo_network, seed, count)
    except ValidationError as exc:
        if exc.field == "farmers":
            flash(request, error_message(exc), kind="error")
            return redirect("/farmers")
        key = exc.field if exc.field in ("seed", "count") else "count"
        return _render_list(
            request, store, demo_values=raw, demo_errors={key: error_message(exc)}, status_code=422
        )
    flash(request, f"Loaded a simulated network of {len(farmers)} Farmers from seed {seed}.")
    return redirect("/farmers")


# --------------------------------------------------------------------------- detail


@router.get("/farmers/{farmer_id}")
def farmer_detail(request: Request, farmer_id: str) -> Response:
    store = get_store(request)
    farmer = _farmer_or_404(store, farmer_id)
    demand = compute_demand(farmer, store.get_config())
    ledger = store.ledger()
    score = ledger.under_service_scores([farmer_id])[farmer_id]
    cycles_considered = min(DEFAULT_WINDOW, len(ledger.cycle_ids()))
    records = store.farmer_records(farmer_id)

    explanation = None
    explanation_error = None
    cycle_id = services.latest_cycle_for_farmer(store, farmer_id)
    if cycle_id is not None:
        try:
            _, explanations = services.cycle_explanations(store, cycle_id)
            explanation = explanations.get(farmer_id)
        except services.InconsistentCycle:
            explanation_error = INCONSISTENT_CYCLE.format(cycle_id=cycle_id)

    context = {
        "farmer": farmer,
        "demand": demand,
        "score": score,
        "cycles_considered": cycles_considered,
        "records": records,
        "explanation": explanation,
        "explanation_cycle": cycle_id,
        "explanation_error": explanation_error,
        **_labels(),
    }
    return render(request, "farmers/detail.html", context, nav="farmers")


# --------------------------------------------------------------------------- edit


@router.get("/farmers/{farmer_id}/edit")
def farmer_edit(request: Request, farmer_id: str) -> Response:
    require_member(request)
    farmer = _farmer_or_404(get_store(request), farmer_id)
    return _render_form(request, farmer=farmer, values=farmer_form_values(farmer), errors={})


@router.post("/farmers/{farmer_id}")
async def farmer_update(request: Request, farmer_id: str) -> Response:
    form = await request.form()
    check_csrf(request, form)
    require_member(request)
    store = get_store(request)
    farmer = await run_in_threadpool(_farmer_or_404, store, farmer_id)
    parsed = parse_farmer_form(form)
    if not parsed.ok:
        return _render_form(request, farmer=farmer, values=parsed.raw, errors=parsed.errors, status_code=422)
    updated = _farmer_from(farmer_id, parsed.value)
    try:
        await run_in_threadpool(store.update_farmer, updated)
    except ValidationError as exc:
        if exc.field == "farmer_id":
            raise HTTPException(status_code=404) from None
        return _render_form(
            request,
            farmer=farmer,
            values=parsed.raw,
            errors={_field_for(exc): error_message(exc)},
            status_code=422,
        )
    flash(request, f"Saved {updated.name} ({farmer_id}).")
    return redirect(f"/farmers/{farmer_id}")


# --------------------------------------------------------------------------- advance stage


@router.post("/farmers/{farmer_id}/advance-stage")
async def farmer_advance_stage(request: Request, farmer_id: str) -> Response:
    form = await request.form()
    check_csrf(request, form)
    require_member(request)
    store = get_store(request)
    farmer = await run_in_threadpool(_farmer_or_404, store, farmer_id)
    registry = FarmRegistry()
    registry.add(farmer)
    try:
        updated = registry.advance_stage(farmer_id)  # Req 2.6, 2.7
    except ValidationError:
        label = STAGE_LABELS.get(farmer.stage, farmer.stage)
        flash(request, f"{farmer.name} is already at the final stage ({label}).", kind="error")
        return redirect(f"/farmers/{farmer_id}")
    try:
        await run_in_threadpool(store.update_farmer, updated)
    except ValidationError as exc:
        if exc.field == "farmer_id":
            raise HTTPException(status_code=404) from None
        raise
    label = STAGE_LABELS.get(updated.stage, updated.stage)
    flash(request, f"{updated.name} advanced to the {label} stage.")
    return redirect(f"/farmers/{farmer_id}")


# --------------------------------------------------------------------------- delete


@router.get("/farmers/{farmer_id}/delete")
def farmer_delete_confirm(request: Request, farmer_id: str) -> Response:
    require_member(request)
    farmer = _farmer_or_404(get_store(request), farmer_id)
    return render(request, "farmers/delete.html", {"farmer": farmer}, nav="farmers")


@router.post("/farmers/{farmer_id}/delete")
async def farmer_delete(request: Request, farmer_id: str) -> Response:
    form = await request.form()
    check_csrf(request, form)
    require_member(request)
    store = get_store(request)
    farmer = await run_in_threadpool(_farmer_or_404, store, farmer_id)
    try:
        await run_in_threadpool(store.delete_farmer, farmer_id)
    except ValidationError:
        raise HTTPException(status_code=404) from None
    flash(request, f"Deleted {farmer.name} ({farmer_id}).")
    return redirect("/farmers")
