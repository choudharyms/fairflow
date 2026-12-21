"""Overview page (``GET /``, Req 11.2).

Shows the Farmer count, total Water_Demand and Capacity under the stored
Cycle_Config with the limit that sets Capacity, and, once a cycle has been
committed, the Fairness_Index and Head_Tail_Gap of the latest committed cycle.
Next-step links point to adding Farmers, running a cycle, or viewing results.

When the latest committed cycle does not rebuild to its stored records
(``InconsistentCycle``), the page still shows the current figures and an
error notice in place of the cycle metrics.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import Response

from fairflow.allocator import (
    BINDING_AVAILABLE,
    BINDING_DELIVERY,
    BINDING_DEMAND_MET,
    BINDING_EXTRACTION,
)
from fairflow.demand import compute_demands
from fairflow.explain import CONSTRAINT_LABELS
from fairflow.scheduler import delivery_capacity, validate_windows
from fairflow.web import services
from fairflow.web.deps import get_store, render
from fairflow.web.store import Store

router = APIRouter()

INCONSISTENT_CYCLE = (
    "The latest committed cycle does not match its stored snapshot, so its metrics are not shown."
)


def _current_figures(store: Store) -> dict[str, object]:
    """Farmer count, total demand, the three source limits, Capacity, and the binding limit."""
    farmers = store.list_farmers()
    config = store.get_config()
    demands = compute_demands(farmers, config)
    total_demand = sum(d.demand for d in demands.values())
    limits = {
        BINDING_EXTRACTION: float(config.extraction_limit),
        BINDING_AVAILABLE: float(config.available_water),
        BINDING_DELIVERY: delivery_capacity(
            config.pump_rate_m3_per_h, validate_windows(config.windows)
        ),
    }
    capacity = min(limits.values())
    if total_demand <= capacity:
        binding = BINDING_DEMAND_MET
    else:
        # Same order as the Allocation_Engine uses to name the binding limit.
        binding = next(key for key, value in limits.items() if value == capacity)
    return {
        "farmer_count": len(farmers),
        "total_demand": total_demand,
        "capacity": capacity,
        "limits": limits,
        "binding": binding,
        "binding_label": CONSTRAINT_LABELS[binding],
    }


@router.get("/")
def overview(request: Request) -> Response:
    store = get_store(request)
    context = _current_figures(store)
    cycles = store.list_cycles()
    context.update(
        cycle_count=len(cycles),
        latest_cycle_id=cycles[-1].cycle_id if cycles else None,
        fairness_index=None,
        head_tail_gap=None,
        cycle_error=None,
        labels=CONSTRAINT_LABELS,
    )
    if cycles:
        try:
            stats = services.overview(store)
        except services.InconsistentCycle:
            context["cycle_error"] = INCONSISTENT_CYCLE
        else:
            context.update(
                latest_cycle_id=stats.latest_cycle_id,
                fairness_index=stats.fairness_index,
                head_tail_gap=stats.head_tail_gap,
            )
    return render(request, "overview.html", context, nav="overview")
