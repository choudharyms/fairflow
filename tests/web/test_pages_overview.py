"""HTTP tests for the Overview page (Req 11.2)."""

from __future__ import annotations

import dataclasses

from fastapi import FastAPI
from fastapi.testclient import TestClient

from fairflow.demand import compute_demands
from fairflow.ledger import AllocationLedger
from fairflow.scenarios import plan_cycle
from fairflow.web import services
from fairflow.web.store import Store


def _filters(app: FastAPI):
    return app.state.templates.env.filters


def test_overview_empty_store(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    html = response.text
    assert '<p class="stat">0</p>' in html
    assert "No allocation cycle has been committed yet." in html
    assert '<a href="/farmers">Add farmers</a>' in html
    assert "Fairness_Index" not in html


def test_overview_with_farmers_shows_demand_capacity_and_limit(
    client: TestClient, store: Store, app: FastAPI
) -> None:
    farmers = store.load_demo_network(42, 12)
    config = store.get_config()
    total = sum(d.demand for d in compute_demands(farmers, config).values())
    m3 = _filters(app)["m3"]

    html = client.get("/").text
    assert '<p class="stat">12</p>' in html
    assert m3(total) in html
    # Default config: the Extraction_Limit (7500 m³) sets Capacity (Req 13.3).
    assert m3(config.extraction_limit) in html
    assert "Limited by the Extraction_Limit." in html
    assert '<a href="/cycles">Run a cycle</a>' in html
    assert "No allocation cycle has been committed yet." in html


def test_overview_after_cycle_shows_latest_metrics(
    client: TestClient, store: Store, app: FastAPI
) -> None:
    store.load_demo_network(42, 12)
    services.commit_cycle(store, "member")
    stats = services.overview(store)
    num = _filters(app)["num"]

    html = client.get("/").text
    assert 'href="/cycles/C1"' in html
    assert "Fairness_Index" in html and "Head_Tail_Gap" in html
    assert num(stats.fairness_index, 3) in html
    assert num(stats.head_tail_gap, 3) in html
    assert '<a href="/scenarios">Try a scenario</a>' in html


def test_overview_inconsistent_cycle_shows_notice_not_crash(
    client: TestClient, store: Store
) -> None:
    farmers = store.load_demo_network(42, 12)
    config = store.get_config()
    result = plan_cycle(farmers, config, store.ledger(), "C1")
    scratch = AllocationLedger()
    scratch.append_revision("C1", 1, result.allocation.allocations)
    tampered = [
        dataclasses.replace(r, allocated=r.allocated / 2, satisfaction=r.satisfaction / 2)
        for r in scratch.records()
    ]
    store.insert_cycle("C1", "member", 2.0, config, farmers, tampered)

    response = client.get("/")
    assert response.status_code == 200
    assert "does not match its stored snapshot" in response.text
    assert '<p class="stat">12</p>' in response.text
