"""History page (``GET /history``, Req 11.10, 16.1).

Shows each stored Farmer's Under_Service_Score as a chart and a table, with
the mean Satisfaction_Ratio over the cycles the score considers, and every
Allocation_Ledger record, newest cycle first. Optional query parameters
``cycle`` and ``farmer`` filter the records table; an empty value means all.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.responses import Response

from fairflow.ledger import DEFAULT_WINDOW, LedgerRecord
from fairflow.web.charts import score_chart
from fairflow.web.deps import get_store, render

router = APIRouter()


@dataclass(frozen=True)
class ScoreRow:
    farmer_id: str
    name: str
    score: float
    mean_satisfaction: float | None  # None when the Farmer has no considered records
    cycles_with_records: int


def _mean_satisfaction(
    records: tuple[LedgerRecord, ...], considered: tuple[str, ...]
) -> dict[str, list[float]]:
    """Satisfaction_Ratios per Farmer from the latest revision of each considered cycle."""
    latest: dict[str, int] = {}
    for r in records:
        if r.cycle_id in considered and r.revision > latest.get(r.cycle_id, 0):
            latest[r.cycle_id] = r.revision
    sats: dict[str, list[float]] = {}
    for r in records:
        if r.cycle_id in latest and r.revision == latest[r.cycle_id]:
            sats.setdefault(r.farmer_id, []).append(r.satisfaction)
    return sats


def _query(request: Request, name: str) -> str:
    return (request.query_params.get(name) or "").strip()


@router.get("/history")
def history(request: Request) -> Response:
    store = get_store(request)
    farmers = store.list_farmers()
    names = {f.farmer_id: f.name for f in farmers}
    ledger = store.ledger()
    records = ledger.records()
    cycle_ids = ledger.cycle_ids()
    considered = cycle_ids[-DEFAULT_WINDOW:]

    farmer_ids = [f.farmer_id for f in farmers]
    scores = ledger.under_service_scores(farmer_ids, window=DEFAULT_WINDOW)
    sats = _mean_satisfaction(records, considered)
    score_rows = [
        ScoreRow(
            farmer_id=fid,
            name=names[fid],
            score=scores[fid],
            mean_satisfaction=math.fsum(sats[fid]) / len(sats[fid]) if fid in sats else None,
            cycles_with_records=len(sats.get(fid, ())),
        )
        for fid in farmer_ids
    ]

    selected_cycle = _query(request, "cycle")
    selected_farmer = _query(request, "farmer")
    order = {cid: index for index, cid in enumerate(cycle_ids)}
    shown = [
        r
        for r in records
        if (not selected_cycle or r.cycle_id == selected_cycle)
        and (not selected_farmer or r.farmer_id == selected_farmer)
    ]
    shown.sort(key=lambda r: (-order[r.cycle_id], -r.revision, r.farmer_id))

    record_farmers = sorted({r.farmer_id for r in records} | set(farmer_ids))
    context = {
        "has_records": bool(records),
        "cycle_count": len(cycle_ids),
        "window": DEFAULT_WINDOW,
        "considered": considered,
        "score_rows": score_rows,
        "chart": score_chart(scores, names) if farmers else None,
        "records": shown,
        "total_records": len(records),
        "names": names,
        "cycle_options": [("", "All cycles")] + [(cid, cid) for cid in reversed(cycle_ids)],
        "farmer_options": [("", "All farmers")]
        + [(fid, f"{fid} {names[fid]}" if fid in names else f"{fid} (deleted)") for fid in record_farmers],
        "selected_cycle": selected_cycle,
        "selected_farmer": selected_farmer,
        "filtered": bool(selected_cycle or selected_farmer),
    }
    return render(request, "history.html", context, nav="history")
