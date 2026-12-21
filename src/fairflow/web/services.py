"""Services: the Web_App's bridge between the Data_Store and the library.

Routes call these functions instead of combining store queries and library
calls themselves.

* ``commit_cycle`` plans the next Allocation_Cycle on the stored Farmers,
  Cycle_Config, and ledger, and stores its Cycle_Snapshot together with its
  revision-1 ledger records (Req 14.11, 15.6).
* ``rebuild_cycle`` re-runs ``plan_cycle`` on a stored snapshot and the ledger
  of the cycles committed before it, and checks the result against the stored
  ledger records (Req 15.7).
* ``run_outage`` and ``run_shortage`` run what-if scenarios on in-memory
  ledgers. They never write to the Data_Store (Req 11.7, 11.8).
* ``cycle_explanations``, ``latest_cycle_for_farmer``, and ``overview`` gather
  what the cycle, Farmer detail, and Overview pages show.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from fairflow.allocator import CapacityInputs, compute_capacity
from fairflow.demand import compute_demands
from fairflow.errors import FairFlowError, ValidationError
from fairflow.explain import Explanation, explain
from fairflow.ledger import DEFAULT_WINDOW, AllocationLedger, LedgerRecord
from fairflow.metrics import Comparison, compare, compute_metrics
from fairflow.models import EPS, Farmer
from fairflow.scenarios import (
    DEFAULT_HISTORY_BOOST,
    CycleResult,
    Outage,
    Shortage,
    apply_outages,
    apply_shortage,
    plan_cycle,
)
from fairflow.scheduler import delivery_capacity, validate_windows
from fairflow.web.store import Store
from fairflow.web.types import CycleSnapshot

__all__ = [
    "COMMIT_ATTEMPTS",
    "CycleNotFound",
    "InconsistentCycle",
    "OverviewStats",
    "ScenarioView",
    "commit_cycle",
    "cycle_explanations",
    "latest_cycle_for_farmer",
    "overview",
    "rebuild_cycle",
    "run_outage",
    "run_shortage",
]

COMMIT_ATTEMPTS = 3
"""How often ``commit_cycle`` re-plans when another commit took its cycle identifier."""


class CycleNotFound(FairFlowError):
    """No committed cycle has the requested identifier."""


class InconsistentCycle(FairFlowError):
    """A stored cycle does not rebuild to its stored ledger records."""


@dataclass(frozen=True)
class ScenarioView:
    """A what-if scenario run against a committed cycle."""

    baseline: CycleResult  # the committed cycle, rebuilt
    result: CycleResult  # the scenario state
    comparison: Comparison  # result compared with baseline
    explanations: Mapping[str, Explanation]  # delta_vs_baseline is set
    changed: bool  # False when no Outage overlapped a slot
    cycles_considered: int  # ledger cycles behind the Under_Service_Scores
    scores: Mapping[str, float]  # Under_Service_Scores used by the plan


@dataclass(frozen=True)
class OverviewStats:
    """The figures on the Overview page (Req 11.2)."""

    farmer_count: int
    total_demand: float  # under the stored Cycle_Config
    capacity: float  # under the stored Cycle_Config, including Delivery_Capacity
    latest_cycle_id: str | None
    fairness_index: float | None  # of the latest committed cycle
    head_tail_gap: float | None  # of the latest committed cycle


@dataclass(frozen=True)
class _Rebuilt:
    snapshot: CycleSnapshot
    history: AllocationLedger  # ledger of the cycles committed before this one
    result: CycleResult

    @property
    def cycles_considered(self) -> int:
        return min(DEFAULT_WINDOW, len(self.history.cycle_ids()))

    @property
    def positions(self) -> dict[str, float]:
        return {f.farmer_id: f.position for f in self.snapshot.farmers}


# --------------------------------------------------------------------------- commit


def _revision_one_records(result: CycleResult) -> list[LedgerRecord]:
    """The records ``run_cycle`` would append for ``result``, built by the ledger itself."""
    scratch = AllocationLedger()
    scratch.append_revision(result.cycle_id, result.revision, result.allocation.allocations)
    return list(scratch.records())


def commit_cycle(store: Store, user: str, history_boost: float = DEFAULT_HISTORY_BOOST) -> CycleResult:
    """Plan the next Allocation_Cycle on the stored data and commit it.

    Raises ``ValidationError("farmers")`` when no Farmers are stored, and
    commits nothing in that case (Req 14.11).

    Concurrency: the cycle identifier is read before the ledger. ``insert_cycle``
    checks inside its own write transaction that the identifier is still the
    next one, so if another commit landed in between, the insert fails with
    ``ValidationError("cycle_id")`` and this function re-plans on the updated
    ledger, up to ``COMMIT_ATTEMPTS`` times. A plan is therefore never stored
    against a ledger that is missing an earlier committed cycle.
    """
    for attempt in range(COMMIT_ATTEMPTS):
        farmers = store.list_farmers()
        if not farmers:
            raise ValidationError("farmers", "add farmers before running an allocation cycle")
        cycle_id = store.next_cycle_id()  # before the ledger, see the docstring
        ledger = store.ledger()
        config = store.get_config()
        result = plan_cycle(farmers, config, ledger, cycle_id, history_boost=history_boost)
        records = _revision_one_records(result)
        try:
            store.insert_cycle(cycle_id, user, history_boost, config, farmers, records)
        except ValidationError as exc:
            if exc.field == "cycle_id" and attempt + 1 < COMMIT_ATTEMPTS:
                continue
            raise
        return result
    raise AssertionError("unreachable")  # pragma: no cover


# --------------------------------------------------------------------------- rebuild


def _rebuild(store: Store, cycle_id: str) -> _Rebuilt:
    snapshot = store.get_cycle(cycle_id)
    if snapshot is None:
        raise CycleNotFound(f"no committed cycle {cycle_id!r}")
    history = store.ledger(before_cycle=cycle_id)
    result = plan_cycle(
        snapshot.farmers, snapshot.config, history, cycle_id, history_boost=snapshot.history_boost
    )
    stored = {r.farmer_id: r for r in store.ledger_records(cycle_id) if r.revision == 1}
    planned = result.allocation.by_farmer()
    if set(stored) != set(planned):
        raise InconsistentCycle("stored cycle does not match its snapshot")
    for fid, record in stored.items():
        a = planned[fid]
        if (
            abs(a.total - record.allocated) > EPS
            or abs(a.demand - record.demand) > EPS
            or abs(a.essential - record.essential) > EPS
        ):
            raise InconsistentCycle("stored cycle does not match its snapshot")
    return _Rebuilt(snapshot=snapshot, history=history, result=result)


def rebuild_cycle(store: Store, cycle_id: str) -> CycleResult:
    """Rebuild a committed cycle from its Cycle_Snapshot and the earlier ledger (Req 15.7).

    Raises ``CycleNotFound`` for an unknown cycle and ``InconsistentCycle`` when
    a rebuilt demand, essential demand, or allocation differs from the stored
    revision-1 record by more than ``EPS``, or the Farmer sets differ.
    """
    return _rebuild(store, cycle_id).result


def cycle_explanations(store: Store, cycle_id: str) -> tuple[CycleResult, dict[str, Explanation]]:
    """The rebuilt committed cycle and one explanation per Farmer."""
    rebuilt = _rebuild(store, cycle_id)
    result = rebuilt.result
    return result, explain(result, result.under_service, rebuilt.cycles_considered)


# --------------------------------------------------------------------------- scenarios


def _scenario_view(rebuilt: _Rebuilt, result: CycleResult) -> ScenarioView:
    baseline = rebuilt.result
    return ScenarioView(
        baseline=baseline,
        result=result,
        comparison=compare(baseline, result, rebuilt.positions),
        explanations=explain(
            result, baseline.under_service, rebuilt.cycles_considered, baseline=baseline
        ),
        changed=result is not baseline,
        cycles_considered=rebuilt.cycles_considered,
        scores=dict(baseline.under_service),
    )


def run_outage(store: Store, cycle_id: str, outages: Sequence[Outage]) -> ScenarioView:
    """Apply ``outages`` to a committed cycle in memory (Req 11.7, 11.9).

    The Outages run on an in-memory ledger holding the records up to and
    including the cycle, so the Data_Store is never written. ``changed`` is
    False when no Outage overlapped a slot. Raises ``ValidationError("outage")``
    for an interval whose end is not after its start.
    """
    rebuilt = _rebuild(store, cycle_id)
    scratch = store.ledger(through_cycle=cycle_id)
    result = apply_outages(rebuilt.result, outages, scratch)
    return _scenario_view(rebuilt, result)


def run_shortage(store: Store, cycle_id: str, shortage: Shortage) -> ScenarioView:
    """Re-plan a committed cycle with reduced source limits, in memory (Req 11.8, 11.9).

    The shortage cycle ``"{cycle_id}-shortage"`` is planned on a copy of the
    ledger from before the cycle, with the cycle's own snapshot and history
    weighting, so the comparison isolates the supply cut. Raises
    ``ValidationError("percentage")`` for a percentage outside 0 to 100.
    """
    rebuilt = _rebuild(store, cycle_id)
    snapshot = rebuilt.snapshot
    result = apply_shortage(
        snapshot.farmers,
        snapshot.config,
        shortage,
        rebuilt.history.fork(),
        f"{cycle_id}-shortage",
        history_boost=snapshot.history_boost,
    )
    return _scenario_view(rebuilt, result)


# --------------------------------------------------------------------------- page data


def latest_cycle_for_farmer(store: Store, farmer_id: str) -> str | None:
    """The latest committed cycle whose snapshot includes ``farmer_id``, or None.

    Every committed cycle stores exactly one revision-1 record per snapshot
    Farmer, and cycles are inserted in sequence, so the Farmer's last ledger
    record names that cycle.
    """
    records = store.farmer_records(farmer_id)
    return records[-1].cycle_id if records else None


def _current_capacity(farmers: Sequence[Farmer], store: Store) -> tuple[float, float]:
    config = store.get_config()
    windows = validate_windows(config.windows)
    demands = compute_demands(farmers, config)
    total_demand = math.fsum(d.demand for d in demands.values())
    capacity = compute_capacity(
        CapacityInputs(
            available_water=config.available_water,
            extraction_limit=config.extraction_limit,
            delivery_capacity=delivery_capacity(config.pump_rate_m3_per_h, windows),
        )
    )
    return total_demand, capacity


def overview(store: Store) -> OverviewStats:
    """Farmer count, total demand, and Capacity now, plus metrics of the latest cycle.

    Raises ``InconsistentCycle`` when the latest committed cycle does not
    rebuild to its stored records.
    """
    farmers = store.list_farmers()
    total_demand, capacity = _current_capacity(farmers, store)
    cycles = store.list_cycles()
    latest_id = cycles[-1].cycle_id if cycles else None
    fairness = gap = None
    if latest_id is not None:
        rebuilt = _rebuild(store, latest_id)
        metrics = compute_metrics(rebuilt.result, rebuilt.positions)
        fairness, gap = metrics.fairness_index, metrics.head_tail_gap
    return OverviewStats(
        farmer_count=len(farmers),
        total_demand=total_demand,
        capacity=capacity,
        latest_cycle_id=latest_id,
        fairness_index=fairness,
        head_tail_gap=gap,
    )
