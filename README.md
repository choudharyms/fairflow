# FairFlow

FairFlow is a simulation of fair irrigation for smallholder farmers who share one water source, such as a community borewell, a micro-reservoir, or a rotational canal. It is a Python 3.11 library with a web app for a water users' committee. The web app keeps farmers, settings, and allocation history in one SQLite file.

## The problem

When several farmers share a source, water is usually limited by three things: how much the source holds, how much may be extracted sustainably, and how long the pump can run while electricity is on. Farms near the source (head-end) tend to take more, and farms far from it (tail-end) lose more water in the channels. Power cuts and falling groundwater make this worse.

FairFlow does the following each irrigation cycle:

1. It computes each farmer's water demand from farm size, crop, growth stage, soil moisture, and conveyance losses.
2. It divides the limited water so that essential crop needs come first and urgent growth stages get more weight.
3. It records every allocation and gives higher priority to farmers who were under-served in recent cycles.
4. It schedules pump time slots inside the hours when power is available.
5. It simulates power outages and groundwater shortages and rebuilds the plan without taking back water already delivered.
6. It compares results before and after a scenario and explains each farmer's allocation in plain English.

## Install

Requires Python 3.11 or later. From the project root:

```bash
pip install -e .[dev]
```

In PowerShell and zsh the square brackets need quotes:

```powershell
pip install -e ".[dev]"
```

The runtime dependencies are FastAPI, Uvicorn, Jinja2, python-multipart, and itsdangerous. The `dev` extra adds pytest, Hypothesis, and httpx. Installing the package adds two commands, `fairflow-admin` and `fairflow-web`.

## Quick start

PowerShell:

```powershell
pip install -e ".[dev]"
fairflow-admin init-db
fairflow-admin create-user alice
$env:FAIRFLOW_SECRET_KEY = python -c "import secrets; print(secrets.token_urlsafe(32))"
fairflow-web
```

bash or zsh:

```bash
pip install -e ".[dev]"
fairflow-admin init-db
fairflow-admin create-user alice
export FAIRFLOW_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
fairflow-web
```

Open http://127.0.0.1:8000, sign in as `alice`, go to the Farmers page, and load a simulated network (pick a seed and 10 or more farmers). Then run a cycle from the Cycles page.

### Commands

- `fairflow-admin init-db [--db PATH]` creates the database, or opens an existing one and checks its schema version. The web app also creates the file on start if it is missing.
- `fairflow-admin create-user USERNAME [--db PATH]` asks for the password twice without echoing it and stores a committee member account. The username may use letters, digits, `_`, `.`, and `-` (up to 64 characters). The password must be at least 8 characters. A mismatched or short password, or an existing username, prints an error, exits with status 1, and stores nothing.
- `fairflow-web [--host 127.0.0.1] [--port 8000] [--reload]` runs the web app with Uvicorn. `--reload` restarts on code changes and is meant for development.

`--db` defaults to `FAIRFLOW_DB_PATH`, or `fairflow.db` in the working directory.

### Environment variables

| Variable | Meaning |
|---|---|
| `FAIRFLOW_DB_PATH` | Path of the SQLite database. Default: `fairflow.db` in the working directory. |
| `FAIRFLOW_SECRET_KEY` | Key that signs session cookies. If it is not set, the app uses a random key and logs a warning, so everyone is signed out when the server restarts. |
| `FAIRFLOW_HTTPS_ONLY` | Set to `1` or `true` to mark session cookies Secure. Use this when the app is served over HTTPS. |

### Data

The database file holds all data: farmers, the cycle settings, committed cycles, allocation ledger records, and user accounts. Back up that one file to keep everything. Ledger records are append-only; the database rejects any change or deletion of them. Records stay after a farmer is deleted, and a deleted farmer's identifier is never reused.

### Pages

- **Overview**: number of farmers, total water demand, Capacity and the limit that sets it, and the Fairness_Index and Head_Tail_Gap of the latest committed cycle, with links to the next steps.
- **Farmers**: each farmer with their water demand. Committee members can add, edit, and delete farmers, advance a farmer's growth stage, and load a simulated network when no farmers are stored. Each farmer's page shows the stored fields, demand, ledger records, Under_Service_Score, and the explanation from the latest cycle.
- **Cycles**: committed cycles, newest first. Committee members can run the next cycle, which allocates water to the stored farmers and records the result.
- **Cycle page**: summary, allocation chart and table, pump slot timeline and table, and a plain-language explanation for a chosen farmer. A committed cycle is rebuilt from its stored snapshot.
- **Scenarios**: what-if tests on a committed cycle. The outage page applies one or two power cuts (hours from the cycle start) and shows the rebuilt slots, revised allocations, and a before-and-after comparison. The shortage page cuts Available_Water and Extraction_Limit by percentages and shows the reduced Capacity, each farmer's essential shortfall, and the comparison. Scenario results are never saved.
- **History**: each farmer's Under_Service_Score as a chart and table, and every ledger record, filterable by cycle and farmer.
- **Settings**: the cycle settings (cycle length, ET0, Available_Water, Extraction_Limit, pump rate, and daily power windows) with the resulting Delivery_Capacity, Capacity, and total demand. Committee members can edit and save them.
- **Sign in / Sign out**: the button at the top right of every page.

### Access

Visitors can view every page and run what-if scenarios without signing in. Signed-in committee members can also add, edit, and delete farmers, advance growth stages, load the simulated network, run cycles, and save settings. When a visitor tries one of these actions, the app sends them to the sign-in page.

Accounts are created only from the command line with `fairflow-admin create-user`. Passwords are stored as salted scrypt hashes. A session lasts 8 hours, and every form carries an anti-forgery token.

## Library usage

```python
from fairflow.explain import explain
from fairflow.ledger import AllocationLedger
from fairflow.metrics import compare
from fairflow.network import generate_network
from fairflow.scenarios import Outage, Shortage, apply_outage, apply_shortage, run_cycle

farmers = generate_network(seed=42, count=12)
positions = {f.farmer_id: f.position for f in farmers}
ledger = AllocationLedger()

# Baseline cycle with the default Cycle_Config (cfg=None).
baseline = run_cycle(farmers, None, ledger, "C1")
print(round(baseline.allocation.capacity), baseline.allocation.binding_constraint)
# 7500 extraction_limit

# Power cut on day 2 from 06:00 to 22:00. Times are minutes from the cycle start.
after = apply_outage(baseline, Outage(start=1440 + 360, end=1440 + 1320), ledger)
comparison = compare(baseline, after, positions)
print({name: round(delta, 3) for name, delta in comparison.metric_delta.items()})

# Next cycle with 30 % less Available_Water and Extraction_Limit.
dry = apply_shortage(farmers, None, Shortage(30, 30), ledger, "C2")
print(dry.no_water, round(sum(dry.essential_shortfall.values()), 1))

# Plain-language explanation for one farmer, with the change from the baseline.
print(explain(dry, dry.under_service, cycles_considered=1, baseline=baseline)["F01"].text)
```

`run_cycle` and `apply_shortage` append revision 1 of a cycle to the ledger. `apply_outage` appends revision 2 (or `n + 1`) of the same cycle. Use `plan_cycle` to compute a cycle without writing to the ledger, and `ledger.fork()` to try a scenario on a copy. `ledger.save(path)` and `AllocationLedger.load(path)` store the ledger as JSON.

## How it works

All volumes are cubic metres and all times are minutes from the start of the cycle.

### Water demand

```
etc_mm    = kc(stage) * et0_mm_per_day * cycle_days
soil_mm   = soil_moisture * 100              # 100 mm root-zone available water
net_mm    = max(0, etc_mm - soil_mm)
demand    = area_ha * 10 * net_mm / conveyance_efficiency
essential = demand * essential_fraction(stage)
```

1 mm of water on 1 ha is 10 m³. Demand is measured at the source, so a farm with lower conveyance efficiency needs more water released. The crop catalogue (`catalog.py`) covers wheat, maize, tomato, cotton, onion, and chickpea with FAO-56 style crop coefficients. For the initial, development, mid-season, and late stages, the essential fractions are 0.50, 0.60, 0.85, 0.40 and the urgency weights are 1.0, 1.2, 1.6, 1.0.

### Capacity

```
Capacity = min(Available_Water, Extraction_Limit, Delivery_Capacity)
Delivery_Capacity = pump rate * total Power_Window time
```

Including Delivery_Capacity means every allocation can actually be pumped.

### Allocation: two-tier weighted water-filling

Each farmer gets a priority:

```
priority = urgency * (1 + history_boost * under_service)     # history_boost defaults to 2.0
```

If total demand fits in Capacity, every farmer gets their full demand. Otherwise the allocator runs two rounds of weighted water-filling:

1. **Tier 1 (essential).** Capacity is shared over Essential_Demand with weight `essential * priority`. If Capacity is below total Essential_Demand, allocation stops here and no farmer receives more than their essential need.
2. **Tier 2 (remaining).** The leftover water is shared over `demand - essential` with weight `(demand - essential) * priority`.

Water-filling hands out the budget in proportion to the weights. Any farmer whose share exceeds their cap is filled to the cap and removed, and the rest of the budget is shared again among the others. Because each weight is the farmer's need times their priority, farmers with equal priority receive the same fraction of their need. Higher urgency and past under-service shift water toward those farmers.

The result is independent of input order and never decreases for any farmer when Capacity grows. Position is not an input to the allocator, so head-end and tail-end farmers with the same need and history get the same volume. Setting `history_boost=0` turns history weighting off.

The allocation also reports the binding constraint: `demand_fully_met` if demand fits, otherwise the first of `extraction_limit`, `available_water`, `delivery_capacity` that equals Capacity.

### History and Under_Service_Score

The `AllocationLedger` is append-only. Each allocation adds one record per farmer with the cycle, revision, demand, essential demand, allocated volume, and Satisfaction_Ratio (allocated / demand, or 1 when demand is 0).

The Under_Service_Score uses the latest revision of each of the last 5 cycles:

```
score = clamp(network_mean_satisfaction - farmer_mean_satisfaction, 0, 1)
```

A farmer without records scores 0. The next cycle reads these scores into the priority formula above.

### Scheduling

There is one pump, so farmers are served one after another, ordered by `(-priority, farmer_id)`. A cursor walks through the sorted Power_Windows, and a farmer's volume is split across windows when it does not fit in the rest of the current one. Each slot's volume is pump rate times slot duration. Volume that does not fit in any window is reported as unscheduled. With a zero pump rate or no windows, the whole allocation is unscheduled.

### Outage scenario

`apply_outage(result, Outage(start, end), ledger)`:

1. Keeps slot portions before the outage start; that water counts as delivered. Everything at or after the start is cancelled.
2. Clips the Power_Windows to the time after the outage end.
3. Sets the revised Capacity to `min(Capacity - delivered, Delivery_Capacity of the remaining windows)`.
4. Re-allocates each farmer's residual demand and residual essential demand (original minus delivered) and schedules it in the remaining windows.
5. Appends a new ledger revision with final volumes (delivered plus revised allocation).

An outage that overlaps no slot changes nothing. `apply_outages` applies several outages in order of start time, one revision per outage that overlaps a slot.

### Shortage scenario

`apply_shortage` cuts Available_Water and Extraction_Limit by percentages from 0 to 100 and runs a new cycle. The result reports each farmer's essential shortfall (`max(0, essential - allocated)`) and sets `no_water` when Capacity is 0. `run_decline_series` runs one cycle per value of a falling Available_Water series.

### Metrics

`compute_metrics` and `compare` (`metrics.py`) report per-farmer allocation and Satisfaction_Ratio, plus:

- **Demand satisfaction**: total allocated / total demand.
- **Utilization**: total allocated / Capacity.
- **Fairness_Index**: Jain's index `(Σx)² / (n · Σx²)` of the Satisfaction_Ratios, from 1/n to 1.
- **Minimum Satisfaction_Ratio**.
- **Head_Tail_Gap**: mean satisfaction of head farmers (position below 1/3) minus that of tail farmers (position 2/3 or more).

`compare` returns after-minus-before deltas and raises `ComparisonError` if the two results contain different farmers.

### Explanations

`explain` (`explain.py`) gives each farmer the demand, essential demand, urgency, Under_Service_Score, history priority increase (`history_boost * score * 100` %), number of cycles considered, priority, the volume granted for essential need and beyond it, the binding constraint, and the change from a baseline when one is given. The text comes from fixed templates, so the same inputs always give the same text.

## Default Cycle_Config

Used when `cfg=None` (`config.py`):

| Setting | Value |
|---|---|
| Cycle length | 14 days |
| Reference evapotranspiration (ET0) | 6.0 mm/day |
| Available_Water | 9000 m³ |
| Extraction_Limit | 7500 m³ |
| Pump rate | 90 m³/h |
| Power_Windows | 06:00–10:00 and 20:00–22:00 every day |

That is 6 hours of power a day and 84 hours per cycle, so Delivery_Capacity is 7560 m³ and the Extraction_Limit of 7500 m³ is the binding limit. ET0 was raised from 5.0 to 6.0 mm/day so that the default network (seed 42, 12 farmers) is clearly short of water.

The default network (`generate_network(seed, count=12)`) spaces positions evenly from head to tail, assigns crops cyclically, draws area from 0.3 to 3.0 ha and soil moisture from 0.1 to 0.6, and sets conveyance efficiency to about `0.95 - 0.25 * position`, clamped to 0.6–0.95. At least 10 farmers are required.

## Testing

Run the whole suite from the project root:

```bash
pytest
```

It takes a few minutes because of the property-based tests. To run only the web app tests:

```bash
pytest tests/web
```

The tests use pytest and Hypothesis. Each property-based test runs 200 generated cases (shared profile in `tests/conftest.py`), and Hypothesis prints the failing input and a reproduction blob when a test fails. The library tests check allocation constraints, essential-first behaviour, order independence, monotonicity, history priority, position neutrality, ledger persistence, schedule validity, outage conservation, shortage behaviour, metric bounds, and explanations. A multi-cycle test checks that history weighting does not widen the cumulative Head_Tail_Gap compared with running without it. The web tests use FastAPI's `TestClient` with a temporary database and cover the store, password hashing, the commands, access control, and every page.

## Project layout

```
pyproject.toml
README.md
src/fairflow/
  errors.py      FairFlowError, ValidationError, LedgerFormatError, ComparisonError
  models.py      Farmer, PowerWindow, CycleConfig, Demand, EPS
  catalog.py     crop catalogue
  registry.py    farm registry and farmer validation
  network.py     seeded network generator
  config.py      Cycle_Config validation and defaults
  demand.py      water demand calculation
  allocator.py   two-tier weighted water-filling
  ledger.py      allocation ledger and Under_Service_Score
  scheduler.py   pump slot scheduling
  scenarios.py   cycles, outages, shortages
  metrics.py     metrics and before-and-after comparison
  explain.py     plain-language explanations
  web/
    app.py       FastAPI app factory
    settings.py  environment variables
    store.py     SQLite database
    auth.py      password hashing, sessions, anti-forgery tokens
    cli.py       fairflow-admin and fairflow-web commands
    services.py  cycle commits, rebuilds, and scenarios
    forms.py     form parsing and validation
    charts.py    server-rendered SVG charts
    deps.py      shared request helpers
    types.py     shared types
    routes/      one module per page group
    templates/   Jinja2 templates
    static/      stylesheet and icon
tests/
  conftest.py    Hypothesis profile
  strategies.py  shared Hypothesis strategies
  test_*.py      one module per component, plus edge cases and fairness history
  web/           web app tests
```

## SDG alignment

- **SDG 2, Zero Hunger.** Essential crop needs are served first, and the most growth-critical stages get the highest urgency. This protects yields of smallholder farms during scarcity.
- **SDG 6, Clean Water and Sanitation.** Allocations never exceed the extraction limit, which supports sustainable groundwater use. History weighting and position-neutral allocation give tail-end farmers fair access to shared water.
