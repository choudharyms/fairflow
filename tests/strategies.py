"""Shared Hypothesis strategies for FairFlow tests.

Modules that are implemented in later tasks (``fairflow.catalog`` and
``fairflow.allocator``) are imported inside the strategy bodies, so importing
this module never fails during test collection. The imports run only when a
test draws from the strategy.
"""

from __future__ import annotations

from hypothesis import strategies as st

from fairflow.models import CycleConfig, Farmer, PowerWindow

MINUTES_PER_DAY = 24 * 60
DEFAULT_HORIZON_MIN = 14 * MINUTES_PER_DAY

# Bounded, finite floats keep sums well inside double precision.
volumes = st.floats(min_value=0.0, max_value=1e5, allow_nan=False, allow_infinity=False)
unit_interval = st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False)


def farmer_id(index: int) -> str:
    return f"F{index:02d}"


# --------------------------------------------------------------------------- Farmers


@st.composite
def farmers(draw, farmer_id_value: str | None = None) -> Farmer:
    """A Farmer that passes registry validation."""
    from fairflow.catalog import CATALOGUE, STAGES

    fid = farmer_id_value if farmer_id_value is not None else farmer_id(draw(st.integers(0, 99)))
    return Farmer(
        farmer_id=fid,
        name=f"Farmer {fid}",
        area_ha=draw(st.floats(min_value=0.05, max_value=10.0, allow_nan=False)),
        crop=draw(st.sampled_from(sorted(CATALOGUE))),
        stage=draw(st.sampled_from(STAGES)),
        soil_moisture=draw(unit_interval),
        position=draw(unit_interval),
        conveyance_efficiency=draw(st.floats(min_value=0.05, max_value=1.0, allow_nan=False)),
    )


@st.composite
def farmer_lists(draw, min_size: int = 1, max_size: int = 15) -> list[Farmer]:
    """A list of valid Farmers with unique identifiers F00, F01, ..."""
    n = draw(st.integers(min_size, max_size))
    return [draw(farmers(farmer_id_value=farmer_id(i))) for i in range(n)]


# --------------------------------------------------------------------------- Power_Windows


@st.composite
def power_windows(
    draw,
    min_size: int = 0,
    max_size: int = 6,
    horizon: int = DEFAULT_HORIZON_MIN,
) -> list[PowerWindow]:
    """Valid, non-overlapping Power_Windows in whole minutes, sorted by start.

    Windows are built from ``2n`` distinct sorted cut points paired up, so every
    window has ``end > start`` and windows never touch or overlap.
    """
    n = draw(st.integers(min_size, max_size))
    points = sorted(draw(st.lists(st.integers(0, horizon), min_size=2 * n, max_size=2 * n, unique=True)))
    return [PowerWindow(float(points[2 * i]), float(points[2 * i + 1])) for i in range(n)]


# --------------------------------------------------------------------------- Cycle_Config


@st.composite
def cycle_configs(draw, min_windows: int = 0, max_windows: int = 6) -> CycleConfig:
    """A valid Cycle_Config whose Power_Windows fit inside the cycle."""
    cycle_days = draw(st.integers(1, 30))
    windows = draw(power_windows(min_windows, max_windows, horizon=cycle_days * MINUTES_PER_DAY))
    return CycleConfig(
        cycle_days=float(cycle_days),
        et0_mm_per_day=draw(st.floats(min_value=0.0, max_value=12.0, allow_nan=False)),
        available_water=draw(volumes),
        extraction_limit=draw(volumes),
        pump_rate_m3_per_h=draw(st.floats(min_value=0.0, max_value=500.0, allow_nan=False)),
        windows=tuple(windows),
    )


# --------------------------------------------------------------------------- Allocation inputs


@st.composite
def allocation_input(draw, farmer_id_value: str):
    """One valid AllocationInput with ``0 <= essential <= demand``."""
    from fairflow.allocator import AllocationInput

    demand = draw(st.one_of(st.just(0.0), st.floats(min_value=0.0, max_value=1e4, allow_nan=False)))
    fraction = draw(unit_interval)
    return AllocationInput(
        farmer_id=farmer_id_value,
        demand=demand,
        essential=demand * fraction,
        urgency=draw(st.floats(min_value=1.0, max_value=3.0, allow_nan=False)),
        under_service=draw(unit_interval),
    )


@st.composite
def allocation_inputs(draw, min_size: int = 1, max_size: int = 15) -> list:
    """A list of valid AllocationInputs with unique Farmer identifiers."""
    n = draw(st.integers(min_size, max_size))
    return [draw(allocation_input(farmer_id(i))) for i in range(n)]


@st.composite
def capacity_inputs(draw, with_delivery: bool | None = None):
    """Valid CapacityInputs. ``with_delivery=None`` draws whether a Delivery_Capacity is set."""
    from fairflow.allocator import CapacityInputs

    use_delivery = draw(st.booleans()) if with_delivery is None else with_delivery
    return CapacityInputs(
        available_water=draw(volumes),
        extraction_limit=draw(volumes),
        delivery_capacity=draw(volumes) if use_delivery else None,
    )
