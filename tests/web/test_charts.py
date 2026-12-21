"""Example tests for the Web_App SVG charts (Req 11.5, 11.10, 11.13, 11.14)."""

from __future__ import annotations

import dataclasses
import re
import xml.etree.ElementTree as ET

import pytest
from markupsafe import Markup

from fairflow.config import DEFAULT_CONFIG
from fairflow.ledger import AllocationLedger
from fairflow.network import generate_network
from fairflow.scenarios import Outage, run_cycle
from fairflow.web.charts import allocation_chart, score_chart, timeline_chart

SVG_NS = "{http://www.w3.org/2000/svg}"
NASTY = '<b>&"x"'


@pytest.fixture(scope="module")
def farmers():
    return generate_network(42)


@pytest.fixture(scope="module")
def result(farmers):
    return run_cycle(farmers, DEFAULT_CONFIG, AllocationLedger(), "C1")


@pytest.fixture(scope="module")
def names(farmers):
    names = {f.farmer_id: f.name for f in farmers}
    names[farmers[0].farmer_id] = NASTY
    return names


def _parse(svg: Markup) -> ET.Element:
    return ET.fromstring(str(svg))


def _assert_accessible_svg(svg: Markup) -> ET.Element:
    assert isinstance(svg, Markup)
    root = _parse(svg)  # well-formed XML, so every value was escaped
    assert root.tag == f"{SVG_NS}svg"
    assert re.fullmatch(r"0 0 [\d.]+ [\d.]+", root.get("viewBox"))
    assert root.get("width") == "100%"
    assert root.get("role") == "img"
    title = root.find(f"{SVG_NS}title")
    assert title is not None and title.text
    labelled = root.get("aria-labelledby").split()
    assert title.get("id") in labelled
    text = str(svg)
    assert "<script" not in text and "http://" not in text.replace('xmlns="http://www.w3.org/2000/svg"', "")
    return root


def _rects(root: ET.Element, cls: str) -> list[ET.Element]:
    return [r for r in root.iter(f"{SVG_NS}rect") if r.get("class") == cls]


def test_allocation_chart_has_rows_and_escaped_names(result, names):
    svg = allocation_chart(result, names)
    root = _assert_accessible_svg(svg)
    n = len(result.allocation.allocations)
    assert len(_rects(root, "bar-essential")) == n
    assert len(_rects(root, "bar-extra")) == n
    assert len(_rects(root, "bar-demand")) == n
    assert "<b>" not in str(svg)
    assert "&lt;b&gt;&amp;&#34;x&#34;" in str(svg)
    labels = [t.text for t in root.iter(f"{SVG_NS}text") if t.get("class") == "label"]
    assert NASTY in labels


def test_allocation_chart_falls_back_to_farmer_id(result):
    root = _parse(allocation_chart(result, {}))
    labels = {t.text for t in root.iter(f"{SVG_NS}text") if t.get("class") == "label"}
    assert labels == set(result.demands)


def test_timeline_has_one_rect_per_slot_with_tooltips(result, names):
    svg = timeline_chart(result, names)
    root = _assert_accessible_svg(svg)
    slots = _rects(root, "slot")
    assert len(result.schedule.slots) > 0
    assert len(slots) == len(result.schedule.slots)
    for rect in slots:
        tip = rect.find(f"{SVG_NS}title").text
        assert re.search(r"Day \d+ \d\d:\d\d–", tip) and tip.endswith("m³")
    assert len(_rects(root, "window")) == len(DEFAULT_CONFIG.windows)
    assert _rects(root, "outage") == []
    assert "No pump slots" not in str(svg)
    assert "<b>" not in str(svg)


def test_timeline_shades_outages(result, names):
    outages = [Outage(start=6 * 60.0, end=30 * 60.0), Outage(start=3 * 1440.0, end=3 * 1440.0 + 120)]
    root = _assert_accessible_svg(timeline_chart(result, names, outages))
    shaded = _rects(root, "outage")
    assert len(shaded) == 2
    assert shaded[0].find(f"{SVG_NS}title").text == "Outage: Day 1 06:00–Day 2 06:00"


def test_timeline_renders_empty_schedule(farmers, names):
    no_power = dataclasses.replace(DEFAULT_CONFIG, windows=())
    empty = run_cycle(farmers, no_power, AllocationLedger(), "C1")
    assert empty.schedule.slots == ()
    root = _assert_accessible_svg(timeline_chart(empty, names))
    assert _rects(root, "slot") == []
    assert any(t.text == "No pump slots" for t in root.iter(f"{SVG_NS}text"))


def test_charts_render_with_no_farmers():
    result = run_cycle([], DEFAULT_CONFIG, AllocationLedger(), "C1")
    for svg in (allocation_chart(result, {}), timeline_chart(result, {}), score_chart({}, {})):
        root = _assert_accessible_svg(svg)
        assert any(t.text in ("No farmers", "No pump slots") for t in root.iter(f"{SVG_NS}text"))


def test_score_chart_bars_are_clamped_and_escaped(names, farmers):
    ids = [f.farmer_id for f in farmers[:3]]
    scores = {ids[0]: 0.5, ids[1]: 0.0, ids[2]: 1.0}
    svg = score_chart(scores, names)
    root = _assert_accessible_svg(svg)
    bars = _rects(root, "bar-score")
    assert len(bars) == 3
    widths = [float(b.get("width")) for b in bars]
    order = sorted(ids)
    full = widths[order.index(ids[2])]
    assert widths[order.index(ids[1])] == 0
    assert widths[order.index(ids[0])] == pytest.approx(full / 2, abs=0.01)
    assert "<b>" not in str(svg)


def test_charts_are_deterministic(result, names, farmers):
    reordered = dict(reversed(list(names.items())))
    assert allocation_chart(result, names) == allocation_chart(result, reordered)
    assert timeline_chart(result, names, [Outage(60, 600)]) == timeline_chart(result, reordered, [Outage(60, 600)])
    scores = {f.farmer_id: 0.1 for f in farmers}
    assert score_chart(scores, names) == score_chart(dict(reversed(list(scores.items()))), reordered)


def test_two_charts_on_one_page_have_distinct_title_ids(result, names):
    a = _parse(allocation_chart(result, names)).find(f"{SVG_NS}title").get("id")
    b = _parse(timeline_chart(result, names)).find(f"{SVG_NS}title").get("id")
    assert a != b
