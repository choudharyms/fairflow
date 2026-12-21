"""Settings page (Req 13.4, 13.5, 13.6, 16.1, 16.2).

* ``GET /settings`` shows the stored Cycle_Config. Committee_Members get an
  editable form; Visitors see the same values read-only with a sign-in hint.
  Both see the derived Delivery_Capacity, Capacity, and total Water_Demand of
  the stored Farmers under the stored Cycle_Config.
* ``POST /settings`` checks the anti-forgery token, requires a
  Committee_Member, and parses the form. Invalid values re-render the form
  with status 422, the submitted strings, and the message next to the field;
  the stored Cycle_Config is unchanged. Valid values are stored and the page
  redirects (303) to ``/settings``.

Power_Windows are entered as daily ``HH:MM`` start and end times and repeat
on every day of the Allocation_Cycle. The inputs are ``type="text"`` because
``<input type="time">`` cannot express the end time ``24:00``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from fairflow.allocator import (
    BINDING_AVAILABLE,
    BINDING_DELIVERY,
    BINDING_EXTRACTION,
    CapacityInputs,
    compute_capacity,
)
from fairflow.demand import compute_demands
from fairflow.models import CycleConfig
from fairflow.scheduler import delivery_capacity, validate_windows
from fairflow.web.auth import check_csrf, current_user, require_member
from fairflow.web.deps import flash, get_store, redirect, render
from fairflow.web.forms import (
    WINDOW_FIELDS,
    WINDOWS_KEY,
    parse_settings_form,
    settings_form_values,
)
from fairflow.web.store import MAX_DAILY_WINDOWS, Store

router = APIRouter()

LIMIT_LABELS = {
    BINDING_AVAILABLE: "Available water",
    BINDING_EXTRACTION: "Extraction limit",
    BINDING_DELIVERY: "Delivery capacity",
}


@dataclass(frozen=True)
class Derived:
    """Values computed from the stored Cycle_Config and the stored Farmers."""

    farmer_count: int
    total_demand: float
    total_essential: float
    delivery_capacity: float
    capacity: float
    limiting: str
    power_hours_per_day: float
    power_hours_total: float


def _derived(store: Store, cfg: CycleConfig, daily_windows: tuple[tuple[int, int], ...]) -> Derived:
    farmers = store.list_farmers()
    demands = compute_demands(farmers, cfg)
    windows = validate_windows(cfg.windows)
    delivery = delivery_capacity(cfg.pump_rate_m3_per_h, windows)
    capacity = compute_capacity(
        CapacityInputs(
            available_water=cfg.available_water,
            extraction_limit=cfg.extraction_limit,
            delivery_capacity=delivery,
        )
    )
    # Same order as the Allocation_Engine's binding-constraint rule.
    limits = (
        (BINDING_EXTRACTION, cfg.extraction_limit),
        (BINDING_AVAILABLE, cfg.available_water),
        (BINDING_DELIVERY, delivery),
    )
    limiting = next(key for key, value in limits if value == capacity)
    return Derived(
        farmer_count=len(farmers),
        total_demand=math.fsum(d.demand for d in demands.values()),
        total_essential=math.fsum(d.essential for d in demands.values()),
        delivery_capacity=delivery,
        capacity=capacity,
        limiting=LIMIT_LABELS[limiting],
        power_hours_per_day=sum(end - start for start, end in daily_windows) / 60.0,
        power_hours_total=sum(w.end - w.start for w in windows) / 60.0,
    )


def _page(
    request: Request,
    store: Store,
    values: dict[str, str] | None = None,
    errors: dict[str, str] | None = None,
    status_code: int = 200,
) -> Response:
    daily = store.get_daily_settings()
    cfg = store.get_config()
    stored_values = settings_form_values(daily)
    context = {
        "values": values if values is not None else stored_values,
        "stored_values": stored_values,
        "errors": errors or {},
        "windows_key": WINDOWS_KEY,
        "window_fields": [
            (index + 1, start_name, end_name) for index, (start_name, end_name) in enumerate(WINDOW_FIELDS)
        ],
        "stored_windows": sorted(daily.daily_windows),
        "max_windows": MAX_DAILY_WINDOWS,
        "derived": _derived(store, cfg, daily.daily_windows),
        "can_edit": current_user(request) is not None,
    }
    return render(request, "settings.html", context, status_code=status_code, nav="settings")


@router.get("/settings")
def settings_page(request: Request) -> Response:
    return _page(request, get_store(request))


@router.post("/settings")
async def settings_submit(request: Request) -> Response:
    form = await request.form()
    check_csrf(request, form)
    require_member(request)
    store = get_store(request)

    parsed = parse_settings_form(form)  # type: ignore[arg-type]
    if not parsed.ok:
        return await run_in_threadpool(
            _page, request, store, dict(parsed.raw), dict(parsed.errors), 422
        )
    # parse_settings_form already ran the same validation as save_config.
    await run_in_threadpool(store.save_config, parsed.value)
    flash(request, "Settings saved.")
    return redirect("/settings")
