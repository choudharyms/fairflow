"""Example tests for the Network_Generator (Req 1)."""
from __future__ import annotations

import pytest

from fairflow.config import DEFAULT_CONFIG
from fairflow.demand import compute_demands
from fairflow.errors import ValidationError
from fairflow.network import generate_network
from fairflow.registry import FarmRegistry, validate_farmer


def _segment(position: float) -> str:
    if position < 1 / 3:
        return "head"
    if position < 2 / 3:
        return "middle"
    return "tail"


@pytest.mark.parametrize("count", [10, 12, 25])
def test_generates_requested_count_of_valid_unique_farmers(count: int) -> None:
    farmers = generate_network(seed=7, count=count)
    assert len(farmers) == count
    ids = [f.farmer_id for f in farmers]
    assert len(set(ids)) == count
    registry = FarmRegistry()
    for farmer in farmers:
        validate_farmer(farmer)
        registry.add(farmer)
    assert len(registry.all()) == count


def test_default_count_is_12_with_zero_padded_ids() -> None:
    farmers = generate_network(42)
    assert [f.farmer_id for f in farmers] == [f"F{i:02d}" for i in range(1, 13)]
    assert farmers[0].name == "Farmer 01"


def test_same_seed_gives_identical_network() -> None:
    assert generate_network(42, 15) == generate_network(42, 15)


def test_different_seeds_give_different_networks() -> None:
    assert generate_network(1) != generate_network(2)


@pytest.mark.parametrize("seed", [0, 1, 42, 123])
def test_network_is_diverse(seed: int) -> None:
    farmers = generate_network(seed, 10)
    assert len({f.crop for f in farmers}) >= 3
    assert {_segment(f.position) for f in farmers} == {"head", "middle", "tail"}


def test_positions_are_evenly_spaced() -> None:
    farmers = generate_network(3, 12)
    assert sorted(f.position for f in farmers) == pytest.approx([i / 11 for i in range(12)])


@pytest.mark.parametrize("count", [9, 0, -1])
def test_count_below_10_is_rejected(count: int) -> None:
    with pytest.raises(ValidationError) as info:
        generate_network(42, count)
    assert info.value.field == "count"


def test_default_network_is_scarce_under_default_config() -> None:
    # Req 13.3: default Capacity = min(9000, 7500, 7560) = 7500 m3.
    demands = compute_demands(generate_network(42, 12), DEFAULT_CONFIG)
    assert sum(d.demand for d in demands.values()) > 7500.0
