# Design Document

## Overview

FairFlow is a Python 3.11 library (`fairflow`) with a FastAPI web application (`fairflow.web`). The web application renders HTML pages on the server, stores its data in SQLite, and calls the library for every calculation. The library is a pipeline of small, pure components:

1. The Network_Generator creates a seeded Farmer_Network.
2. The Demand_Calculator turns each Farm into a Water_Demand and an Essential_Demand.
3. The Allocation_Engine divides Capacity with a two-tier weighted water-filling algorithm.
4. The Scheduler turns allocations into non-overlapping pump slots inside Power_Windows.
5. The Scenario_Simulator applies Outages and shortages and re-runs steps 3 and 4.
6. The Allocation_Ledger records every allocation and feeds the Under_Service_Score back into step 3 of the next cycle.
7. The Comparison_Engine and Explainer read results and produce metrics and plain-language reasons.

The Web_App wraps the pipeline. It keeps Farmers, the Cycle_Config, committed cycles, the ledger, and accounts in the Data_Store, rebuilds library objects from stored rows on each request, and lets signed-in Committee_Members change stored data. What-if scenarios run in memory and are never saved.

### Key decisions

| Decision | Choice | Reason |
|---|---|---|
| Allocation rule | Two-tier weighted water-filling. Tier 1 serves Essential_Demand, tier 2 serves the remaining demand. | Guarantees essential needs are met first (Req 4.5, 4.6, 8.4) and is monotone in Capacity (Req 4.8). |
| Priority weight | `weight = tier_cap × urgency × (1 + β × under_service)` | With equal urgency and history every Farmer receives the same fraction of need, so Satisfaction_Ratios are equal. Urgency and history shift water toward needier Farmers. |
| Position handling | Position is not an input of the Allocation_Engine. | Position neutrality holds by construction (Req 5.7). Physical disadvantage enters only through Conveyance_Efficiency in Water_Demand and through history. |
| Delivery limit | Pump rate × Power_Window time is passed to the Allocation_Engine as an optional third Capacity limit. | Allocations are always deliverable, and an Outage lowers Capacity naturally (Req 4.1, 7.3). |
| Outage recovery | Cancel slots at or after the Outage start, count delivered volume, re-allocate residual demand, append a ledger revision. | No allocation record is lost (Req 7.7). |
| State | Immutable dataclasses. Scenarios return new results and append to a ledger that the caller passes in. | Easy to compare before and after states and to test as pure functions. |
| Numeric tolerance | `EPS = 1e-6` cubic metres. Time is minutes as `float`. | Floating point sums need a tolerance in assertions. |
| Libraries | Python 3.11, FastAPI, Uvicorn, Jinja2, python-multipart, itsdangerous, pytest, Hypothesis, httpx. | One Python stack. FastAPI's `TestClient` (httpx) tests pages over HTTP. Hypothesis provides property-based testing. |
| Web UI | Server-rendered Jinja2 pages with plain HTML forms, one hand-written stylesheet, and server-generated SVG charts. No JavaScript framework and no CDN. | Every page works offline and without JavaScript (Req 11.14, 11.15), and charts can be checked in HTTP tests. |
| Streamlit dashboard | Removed, together with its tests and the `streamlit`, `pandas`, and `altair` dependencies. | The Web_App replaces it. Two user interfaces would duplicate every feature. |
| Storage | SQLite through the standard `sqlite3` module, one connection per request, explicit transactions, parameterized queries only. | No server to install. Transactions give all-or-nothing writes (Req 15.4). |
| Committed cycles | Store a Cycle_Snapshot (Farmers, Cycle_Config, history weighting) and the ledger records. Rebuild allocations and slots by re-running `plan_cycle` on the snapshot and the earlier ledger. | The library is deterministic, so a rebuild reproduces the cycle exactly (Req 15.7) and later Farmer edits cannot change history (Req 14.7). No slot table is needed. |
| Scenarios | Outage and shortage scenarios run on an in-memory fork of the ledger and are sent as GET query parameters. | Scenarios never change the Data_Store (Req 11.7, 11.8), Visitors can run them, and the result URL can be shared. |
| Authentication | Username and password accounts, `hashlib.scrypt` hashes, signed session cookies from Starlette's `SessionMiddleware`, and a per-session anti-forgery token on every POST form. Accounts are created from the command line. | Uses only the standard library and Starlette for security code. No self-registration means only people given an account can change data. |

## Architecture

```mermaid
flowchart TD
    NG[Network_Generator] --> FR[Farm_Registry]
    FR --> DC[Demand_Calculator]
    CFG[Cycle_Config] --> DC
    DC --> AE[Allocation_Engine]
    AL[(Allocation_Ledger)] -->|Under_Service_Score| AE
    CFG --> AE
    AE --> SCH[Scheduler]
    SCH --> SS[Scenario_Simulator]
    AE --> SS
    SS -->|append revision| AL
    AE -->|append records| AL
    AE --> CMP[Comparison_Engine]
    SS --> CMP
    AE --> EXP[Explainer]
    SS --> EXP
    CMP --> UI[Web_App]
    EXP --> UI
    AL --> UI
    SS --> UI
    UI <-->|farmers, settings, cycles, ledger, users| DS[(Data_Store: SQLite)]
    BR[Browser] <-->|HTML pages and forms| UI
```

### Request flow for committing a cycle

```mermaid
sequenceDiagram
    participant BR as Browser
    participant APP as Web_App route
    participant AUTH as auth
    participant DS as Data_Store
    participant LIB as fairflow library
    BR->>APP: POST /cycles (csrf_token)
    APP->>AUTH: require_member, check csrf_token
    AUTH-->>APP: ok, or redirect to /login / 403
    APP->>DS: BEGIN IMMEDIATE; read farmers, settings, ledger
    APP->>LIB: plan_cycle(farmers, cfg, ledger, next_cycle_id)
    LIB-->>APP: CycleResult
    APP->>DS: insert cycle snapshot and ledger rows; COMMIT
    APP-->>BR: 303 redirect to /cycles/{cycle_id}
```

### Outage sequence

```mermaid
sequenceDiagram
    participant UI as Web_App
    participant SS as Scenario_Simulator
    participant AE as Allocation_Engine
    participant SCH as Scheduler
    participant AL as Allocation_Ledger
    UI->>SS: apply_outage(cycle_result, outage, ledger)
    SS->>SS: validate interval, cancel slot portions at/after start
    SS->>SS: delivered[f] = slot volume before start
    SS->>AE: allocate(residual demand, residual essential, revised capacity)
    AE-->>SS: revised allocation
    SS->>SCH: schedule(revised allocation, windows after outage end)
    SCH-->>SS: revised slots
    SS->>AL: append revision n+1 (delivered + revised)
    SS-->>UI: new cycle_result
```

### Project layout

```
pyproject.toml
README.md
src/fairflow/
  errors.py        ValidationError, FairFlowError
  models.py        dataclasses (Farmer, CycleConfig, PowerWindow, ...)
  catalog.py       Crop_Catalogue
  network.py       Network_Generator
  registry.py      Farm_Registry
  demand.py        Demand_Calculator
  ledger.py        Allocation_Ledger and Under_Service_Score
  allocator.py     Allocation_Engine
  scheduler.py     Scheduler
  scenarios.py     Scenario_Simulator and cycle orchestration
  metrics.py       Comparison_Engine
  explain.py       Explainer
  config.py        default Cycle_Config
  web/
    __init__.py
    app.py         create_app(settings) and the module-level `app`
    settings.py    AppSettings read from environment variables
    store.py       Data_Store: schema, migrations check, typed queries
    auth.py        password hashing, sessions, csrf, require_member
    forms.py       form parsing into Farmer and CycleConfig with field errors
    services.py    commit_cycle, rebuild_cycle, run_outage, run_shortage
    charts.py      SVG allocation bar chart and slot timeline
    cli.py         `fairflow-admin create-user` and `init-db`
    routes/        overview, farmers, cycles, scenarios, history, settings, auth
    templates/     Jinja2 templates: base.html, one per page, partials/
    static/        app.css, favicon.svg
tests/
  strategies.py    Hypothesis strategies
  test_*.py        one module per component
  web/
    conftest.py    app and client fixtures on a temporary Data_Store
    test_*.py      HTTP tests per page group
```

## Components and Interfaces

All times are minutes from the start of the Allocation_Cycle. All volumes are cubic metres.

### Crop_Catalogue (`catalog.py`)

```python
STAGES = ("initial", "development", "mid_season", "late")

@dataclass(frozen=True)
class StageParams:
    kc: float                 # crop coefficient > 0
    essential_fraction: float # 0..1
    urgency: float            # >= 1

CATALOGUE: dict[str, dict[str, StageParams]]  # crop -> stage -> params
```

Crops: wheat, maize, tomato, cotton, onion, chickpea. Crop coefficients follow FAO-56 style values (for example wheat 0.30, 0.70, 1.15, 0.40). Essential fractions are 0.50, 0.60, 0.85, 0.40 and urgency weights are 1.0, 1.2, 1.6, 1.0 for the four stages, so mid-season (flowering and fruiting) is the most protected stage. Values live in one table so they can be tuned.

### Network_Generator (`network.py`)

```python
def generate_network(seed: int, count: int = 12) -> list[Farmer]
```

Uses `random.Random(seed)`. Raises `ValidationError` if `count < 10`. Positions are evenly spaced as `i / (count - 1)` (this guarantees head, middle, and tail Farmers), then shuffled across identifiers. Crops are assigned cyclically from a shuffled copy of the catalogue (at least three distinct crops when `count >= 10`). Area is drawn from 0.3 to 3.0 ha, Soil_Moisture from 0.1 to 0.6, and Conveyance_Efficiency is `clamp(0.95 - 0.25 * position + noise, 0.6, 0.95)`.

### Farm_Registry (`registry.py`)

```python
class FarmRegistry:
    def add(self, farmer: Farmer) -> None            # validates, rejects duplicates
    def get(self, farmer_id: str) -> Farmer
    def all(self) -> list[Farmer]                    # sorted by id
    def advance_stage(self, farmer_id: str) -> Farmer
def validate_farmer(farmer: Farmer) -> None          # raises ValidationError(field=...)
```

### Demand_Calculator (`demand.py`)

```python
def compute_demand(farmer: Farmer, cfg: CycleConfig) -> Demand
def compute_demands(farmers: Sequence[Farmer], cfg: CycleConfig) -> dict[str, Demand]
```

Formula, with 1 mm of water on 1 ha equal to 10 m³:

```
etc_mm   = kc(stage) * et0_mm_per_day * cycle_days
soil_mm  = soil_moisture * ROOT_ZONE_TAW_MM          # TAW default 100 mm
net_mm   = max(0, etc_mm - soil_mm)
demand   = area_ha * 10 * net_mm / conveyance_efficiency
essential = demand * essential_fraction(stage)
```

### Allocation_Engine (`allocator.py`)

```python
@dataclass(frozen=True)
class AllocationInput:
    farmer_id: str
    demand: float
    essential: float
    urgency: float
    under_service: float   # 0..1 from the ledger

@dataclass(frozen=True)
class CapacityInputs:
    available_water: float
    extraction_limit: float
    delivery_capacity: float | None = None

def compute_capacity(c: CapacityInputs) -> float
def allocate(inputs: Sequence[AllocationInput], cap: CapacityInputs,
             history_boost: float = 2.0) -> AllocationResult
def weighted_fill(budget: float, caps: Mapping[str, float],
                  weights: Mapping[str, float]) -> dict[str, float]
```

`weighted_fill` is progressive filling. Active Farmers are those with `cap > 0`. Repeat: compute `share_i = remaining * w_i / sum(w_active)`. Every Farmer whose cap is at most the share is saturated at its cap and removed, and the budget shrinks accordingly. When no Farmer saturates, every active Farmer receives its share and the loop ends. The loop is deterministic, does not depend on input order, and terminates in at most `n` rounds.

`allocate` runs two fills:

1. Tier 1: budget `capacity`, caps `essential_i`, weights `essential_i × priority_i`.
2. Tier 2: budget `capacity - sum(tier1)`, caps `demand_i - essential_i`, weights `(demand_i - essential_i) × priority_i`.

Here `priority_i = urgency_i × (1 + history_boost × under_service_i)`. `history_boost = 0` disables history weighting (used by Req 5.10).

`AllocationResult` holds `capacity`, `binding_constraint`, and a tuple of `FarmerAllocation(farmer_id, demand, essential, priority, tier1, tier2, total)`.

`binding_constraint` is `demand_fully_met` when total demand is at most Capacity. Otherwise it is the first of `extraction_limit`, `available_water`, `delivery_capacity` whose value equals Capacity.

### Allocation_Ledger (`ledger.py`)

```python
@dataclass(frozen=True)
class LedgerRecord:
    cycle_id: str
    revision: int
    farmer_id: str
    demand: float
    essential: float
    allocated: float
    satisfaction: float

class AllocationLedger:
    def append_revision(self, cycle_id: str, revision: int,
                        allocations: Sequence[FarmerAllocation]) -> None
    def records(self) -> tuple[LedgerRecord, ...]
    def under_service_scores(self, farmer_ids: Sequence[str], window: int = 5) -> dict[str, float]
    def fork(self) -> "AllocationLedger"          # copy for what-if scenarios
    def save(self, path: Path) -> None            # JSON, {"version": 1, "records": [...]}
    @classmethod
    def load(cls, path: Path) -> "AllocationLedger"   # raises LedgerFormatError
def satisfaction_ratio(allocated: float, demand: float) -> float
```

Under_Service_Score: take the latest revision of each of the last `window` cycles (by insertion order). For each Farmer with records compute `mean_sat_i`. Let `network_mean` be the mean of those values. Then `score_i = clamp(network_mean - mean_sat_i, 0, 1)`. A Farmer without records scores 0. Records are only appended, and `records()` returns an immutable tuple.

### Scheduler (`scheduler.py`)

```python
@dataclass(frozen=True)
class PowerWindow: start: float; end: float
@dataclass(frozen=True)
class Slot: farmer_id: str; start: float; end: float; volume: float
@dataclass(frozen=True)
class Schedule: slots: tuple[Slot, ...]; unscheduled: Mapping[str, float]

def validate_windows(windows: Sequence[PowerWindow]) -> list[PowerWindow]   # sorted, raises on bad/overlap
def schedule(allocations: Mapping[str, float], priorities: Mapping[str, float],
             pump_rate_m3_per_h: float, windows: Sequence[PowerWindow]) -> Schedule
def delivery_capacity(pump_rate_m3_per_h: float, windows: Sequence[PowerWindow]) -> float
```

Greedy sequential placement. Farmers are ordered by `(-priority, farmer_id)`. A cursor walks the sorted windows. For each Farmer, needed minutes are `volume / rate * 60`. The Scheduler takes as much of the current window as it needs and continues into the next window if the volume remains. A Farmer's allocation can therefore be split into several slots. When windows run out, the remaining volume goes to `unscheduled`. Because there is one pump, slots never overlap by construction.

### Scenario_Simulator (`scenarios.py`)

```python
@dataclass(frozen=True)
class CycleResult:
    cycle_id: str
    revision: int
    config: CycleConfig
    demands: Mapping[str, Demand]
    allocation: AllocationResult
    schedule: Schedule
    delivered: Mapping[str, float]       # empty for revision 1
    essential_shortfall: Mapping[str, float]
    no_water: bool

def plan_cycle(farmers, cfg, ledger, cycle_id, history_boost=2.0) -> CycleResult      # reads ledger, no writes
def run_cycle(farmers, cfg, ledger, cycle_id, history_boost=2.0) -> CycleResult       # plan + append revision 1

@dataclass(frozen=True)
class Outage: start: float; end: float
def apply_outage(result: CycleResult, outage: Outage, ledger: AllocationLedger) -> CycleResult
def apply_outages(result: CycleResult, outages: Sequence[Outage], ledger: AllocationLedger) -> CycleResult

@dataclass(frozen=True)
class Shortage: available_reduction_pct: float = 0; extraction_reduction_pct: float = 0
def apply_shortage(farmers, cfg, shortage, ledger, cycle_id) -> CycleResult
def run_decline_series(farmers, cfg, available_series, ledger, cycle_prefix) -> list[CycleResult]
```

`apply_outage` steps:

1. Validate `end > start`, otherwise raise `ValidationError` before changing anything.
2. If the Outage overlaps no slot, return the input result unchanged and append nothing.
3. Compute `delivered[f]` as the volume of slot portions before `outage.start`, and keep those truncated slots.
4. Compute `remaining_windows` as the Power_Windows clipped to start at or after `outage.end`.
5. Compute `revised_capacity = min(capacity - sum(delivered), delivery_capacity(remaining_windows))`, floored at 0.
6. Build residual inputs: `demand - delivered` and `essential - delivered`, each floored at 0. The Under_Service_Score values come from the original plan.
7. Call `allocate` with `available_water = extraction_limit = revised_capacity`, then call `schedule` on `remaining_windows`.
8. Merge kept slots and revised slots, set `final[f] = delivered[f] + revised[f]`, and append ledger revision `n + 1` with the final volumes.

`apply_outages` sorts by start time and applies each Outage to the result of the previous one. An Outage that overlaps no slot of the current schedule is skipped and does not create a revision.

`apply_shortage` multiplies `available_water` and `extraction_limit` by `1 - pct/100` after validating `0 <= pct <= 100`. It then plans and commits a new cycle. It sets `essential_shortfall[f] = max(0, essential_f - allocated_f)` and `no_water = capacity == 0`.

### Comparison_Engine (`metrics.py`)

```python
@dataclass(frozen=True)
class Metrics:
    satisfaction: Mapping[str, float]
    allocation: Mapping[str, float]
    demand_satisfaction: float
    utilization: float
    fairness_index: float
    min_satisfaction: float
    head_tail_gap: float

def compute_metrics(result: CycleResult, positions: Mapping[str, float]) -> Metrics
def compare(before: CycleResult, after: CycleResult, positions: Mapping[str, float]) -> Comparison
def jain_index(values: Sequence[float]) -> float
```

`Comparison` holds `before`, `after`, per-Farmer `allocation_delta` and `satisfaction_delta`, and a `metric_delta` mapping. `jain_index` returns `(sum x)² / (n × sum x²)` and returns 1 when all values are zero. `compare` raises `ComparisonError` when the two results contain different Farmer sets.

### Explainer (`explain.py`)

```python
@dataclass(frozen=True)
class Explanation:
    farmer_id: str
    demand: float; essential: float; urgency: float
    under_service: float; history_boost_pct: float; cycles_considered: int
    priority: float
    essential_granted: float; extra_granted: float; allocated: float
    binding_constraint: str
    delta_vs_baseline: float | None
    text: str

def explain(result: CycleResult, scores: Mapping[str, float], cycles_considered: int,
            baseline: CycleResult | None = None) -> dict[str, Explanation]
```

`history_boost_pct = history_boost × under_service × 100`. The text is built from fixed templates, so identical inputs give identical output. Example text: "Farmer F07 asked for 820 m³ (230 m³ essential). The crop is at mid-season (urgency 1.6). Past cycles left this farmer under-served (score 0.18), raising priority by 36%. Water was limited by the Extraction_Limit, so 540 m³ was granted: 230 m³ essential and 310 m³ beyond it."

### Web_App settings (`web/settings.py`)

```python
@dataclass(frozen=True)
class AppSettings:
    db_path: Path              # FAIRFLOW_DB_PATH, default Path("fairflow.db")
    secret_key: str            # FAIRFLOW_SECRET_KEY
    https_only: bool = False   # FAIRFLOW_HTTPS_ONLY ("1" or "true")
    session_hours: int = 8

def load_settings(env: Mapping[str, str] = os.environ) -> AppSettings
```

When `FAIRFLOW_SECRET_KEY` is missing, `load_settings` generates a random key with `secrets.token_urlsafe(32)` and logs a warning that sessions will not survive a restart. The key is never logged.

### Data_Store (`web/store.py`)

SQLite schema, version 1:

```sql
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
-- rows: schema_version = '1', next_farmer_number = '1'

CREATE TABLE farmers (
  farmer_id TEXT PRIMARY KEY, name TEXT NOT NULL, area_ha REAL NOT NULL,
  crop TEXT NOT NULL, stage TEXT NOT NULL, soil_moisture REAL NOT NULL,
  position REAL NOT NULL, conveyance_efficiency REAL NOT NULL);

CREATE TABLE settings (
  id INTEGER PRIMARY KEY CHECK (id = 1), cycle_days REAL NOT NULL,
  et0_mm_per_day REAL NOT NULL, available_water REAL NOT NULL,
  extraction_limit REAL NOT NULL, pump_rate_m3_per_h REAL NOT NULL,
  daily_windows TEXT NOT NULL);           -- JSON [[360, 600], [1200, 1320]] in minutes of the day

CREATE TABLE cycles (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, cycle_id TEXT NOT NULL UNIQUE,
  committed_at TEXT NOT NULL, committed_by TEXT NOT NULL,
  history_boost REAL NOT NULL, config_json TEXT NOT NULL, farmers_json TEXT NOT NULL);

CREATE TABLE ledger_records (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  cycle_id TEXT NOT NULL REFERENCES cycles(cycle_id), revision INTEGER NOT NULL,
  farmer_id TEXT NOT NULL, demand REAL NOT NULL, essential REAL NOT NULL,
  allocated REAL NOT NULL, satisfaction REAL NOT NULL,
  UNIQUE (cycle_id, revision, farmer_id));
CREATE TRIGGER ledger_no_update BEFORE UPDATE ON ledger_records
  BEGIN SELECT RAISE(ABORT, 'ledger records are append-only'); END;
CREATE TRIGGER ledger_no_delete BEFORE DELETE ON ledger_records
  BEGIN SELECT RAISE(ABORT, 'ledger records are append-only'); END;

CREATE TABLE users (
  username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, created_at TEXT NOT NULL);
```

```python
class Store:
    def __init__(self, db_path: Path)           # opens, creates schema if new, checks version
    def transaction(self) -> ContextManager[sqlite3.Connection]   # BEGIN IMMEDIATE ... COMMIT / ROLLBACK
    # farmers
    def list_farmers(self) -> list[Farmer]                     # sorted by id
    def get_farmer(self, farmer_id: str) -> Farmer | None
    def add_farmer(self, fields: FarmerFields) -> Farmer       # assigns next id, validates first
    def update_farmer(self, farmer: Farmer) -> None            # validates first, id must exist
    def delete_farmer(self, farmer_id: str) -> None
    def load_demo_network(self, seed: int, count: int) -> list[Farmer]   # only when empty
    # settings
    def get_config(self) -> CycleConfig
    def save_config(self, daily: DailySettings) -> CycleConfig           # validates first
    # cycles and ledger
    def ledger(self, before_cycle: str | None = None) -> AllocationLedger
    def list_cycles(self) -> list[CycleSummary]
    def get_cycle(self, cycle_id: str) -> CycleSnapshot | None
    def next_cycle_id(self) -> str                              # "C{max seq + 1}"
    def insert_cycle(self, snapshot: CycleSnapshot, records: Sequence[LedgerRecord]) -> None
    # users
    def add_user(self, username: str, password_hash: str) -> None
    def get_password_hash(self, username: str) -> str | None

class SchemaVersionError(FairFlowError): ...
```

Rules:

- Identifiers are `F{n:02d}`, where `n` comes from `meta.next_farmer_number` and is incremented in the same transaction. The counter never decreases, so a deleted identifier is never reused (Req 14.6). `load_demo_network` stores the generated Farmers under fresh identifiers from the counter and raises `ValidationError("farmers")` when any Farmer is stored (Req 14.10).
- Every write method validates with the library (`validate_farmer`, `validate_config`, `validate_windows`) before it opens the transaction, and runs inside `transaction()`, so a failure leaves the database unchanged (Req 15.4).
- All SQL uses `?` placeholders. Table and column names are constants in the module (Req 15.9).
- A new file gets the schema, `schema_version = '1'`, and the default Cycle_Config. An existing file with any other `schema_version` raises `SchemaVersionError`, and `create_app` lets it propagate so the server does not start (Req 15.8).
- `ledger(before_cycle)` builds an `AllocationLedger` from `ledger_records` ordered by `id`, optionally only for cycles with a smaller `seq`. The ledger constructor already accepts a record sequence.
- Deleting a Farmer removes only the `farmers` row. Ledger rows and snapshots keep the identifier (Req 14.7).

### Authentication (`web/auth.py`)

```python
def hash_password(password: str) -> str          # "scrypt$16384$8$1$<salt b64>$<hash b64>"
def verify_password(password: str, encoded: str) -> bool   # hmac.compare_digest
def current_user(request: Request) -> str | None # None when absent or older than session_hours
def require_member(request: Request) -> str      # raises LoginRequired -> 303 to /login?next=<path>
def csrf_token(request: Request) -> str          # creates secrets.token_urlsafe(32) in the session once
def check_csrf(request: Request, form: FormData) -> None   # raises 403 when missing or different
def safe_next(target: str | None) -> str         # only paths starting with "/" and not "//"; else "/"
```

- Hashing uses `hashlib.scrypt(n=2**14, r=8, p=1, dklen=32)` with a 16-byte random salt (Req 16.6).
- `SessionMiddleware(secret_key, max_age=session_hours*3600, same_site="lax", https_only=settings.https_only)`. The session stores `user` and `signed_in_at`, and `current_user` also rejects sessions older than `session_hours` (Req 16.8, 16.10).
- Sign-in: when the username is unknown, the route still runs `verify_password` against a fixed dummy hash, so both failures take similar time, and it shows "Incorrect username or password." in both cases (Req 16.5). On success it clears the session, sets the user and a new anti-forgery token, and redirects to `safe_next(next)`.
- Sign-out is a POST that clears the session (Req 16.7).
- Every POST route calls `check_csrf` before any other work, including `/login` and `/logout` (Req 16.9). Scenario forms use GET and change nothing.

### Form handling (`web/forms.py`)

```python
@dataclass(frozen=True)
class FormResult(Generic[T]):
    value: T | None
    errors: Mapping[str, str]        # field name -> message
    raw: Mapping[str, str]           # submitted strings, re-displayed on error

def parse_farmer_form(form: FormData) -> FormResult[FarmerFields]
def parse_settings_form(form: FormData) -> FormResult[DailySettings]
def parse_outage_query(params: QueryParams) -> FormResult[list[Outage]]   # hours -> minutes
def parse_shortage_query(params: QueryParams) -> FormResult[Shortage]
```

Parsing turns strings into numbers and reports "must be a number" per field. The library then validates the parsed values, and its `ValidationError.field` selects the input that shows the message. A route that gets errors re-renders the same template with status 422, the submitted values, and the messages (Req 11.11, 14.3, 13.6). Settings times are entered as `HH:MM` pairs, at most four per day, and `daily_windows()` from `config.py` expands them (Req 13.5).

### Services (`web/services.py`)

```python
def commit_cycle(store: Store, user: str, history_boost: float = 2.0) -> CycleResult
def rebuild_cycle(store: Store, cycle_id: str) -> CycleResult
def run_outage(store: Store, cycle_id: str, outages: Sequence[Outage]) -> ScenarioView
def run_shortage(store: Store, cycle_id: str, shortage: Shortage) -> ScenarioView

@dataclass(frozen=True)
class ScenarioView:
    baseline: CycleResult
    result: CycleResult
    comparison: Comparison
    explanations: Mapping[str, Explanation]   # baseline=baseline, so delta_vs_baseline is set
    changed: bool                             # False when no Outage overlapped a slot
```

- `commit_cycle` raises `ValidationError("farmers")` when no Farmers are stored (Req 14.11). Inside one transaction it reads the Farmers, the Cycle_Config, and the ledger, calls `plan_cycle` with `next_cycle_id()`, and inserts the snapshot and one ledger row per Farmer (Req 15.6).
- `rebuild_cycle` calls `plan_cycle(snapshot.farmers, snapshot.config, store.ledger(before_cycle=cycle_id), cycle_id, snapshot.history_boost)` and checks each total against the stored revision-1 record within `EPS`. A mismatch raises `FairFlowError("stored cycle does not match its snapshot")`, which shows an error page instead of wrong numbers (Req 15.7).
- `run_outage` applies `apply_outages` to the rebuilt cycle on an in-memory ledger holding the records up to and including that cycle. `run_shortage` uses `apply_shortage` with cycle id `"{cycle_id}-shortage"` on the ledger from before the cycle, as the Streamlit dashboard did, so the comparison isolates the supply cut. Neither writes to the Data_Store (Req 11.7, 11.8).

### Charts (`web/charts.py`)

```python
def allocation_chart(result: CycleResult, names: Mapping[str, str]) -> Markup   # stacked essential/extra bars
def timeline_chart(result: CycleResult, names: Mapping[str, str],
                   outages: Sequence[Outage] = ()) -> Markup                    # slots by farmer over hours
def score_chart(scores: Mapping[str, float], names: Mapping[str, str]) -> Markup
```

Each function returns an inline `<svg>` with a `viewBox`, so it scales to the container width (Req 11.13). Text is escaped with `markupsafe.escape`. Each chart has a `<title>` and the page shows the same numbers in a table, so the data is readable without the chart.

### Pages and routes (`web/routes/`)

| Method and path | Page or action | Access |
|---|---|---|
| `GET /` | Overview: Farmer count, total demand, Capacity, latest cycle Fairness_Index and Head_Tail_Gap, links to next steps | Anyone |
| `GET /farmers` | Farmers table, Add button, Load demo network form when empty | Anyone |
| `GET /farmers/new`, `POST /farmers` | Add-farmer form and submit | Committee_Member |
| `POST /farmers/demo` | Load simulated network (seed, count) | Committee_Member |
| `GET /farmers/{id}` | Farmer detail: fields, demand, ledger records, score, latest explanation | Anyone |
| `GET /farmers/{id}/edit`, `POST /farmers/{id}` | Edit form and submit | Committee_Member |
| `POST /farmers/{id}/advance-stage` | Advance Growth_Stage | Committee_Member |
| `GET /farmers/{id}/delete`, `POST /farmers/{id}/delete` | Confirmation page and delete | Committee_Member |
| `GET /cycles` | Committed cycles list and Run cycle button | Anyone (button only for members) |
| `POST /cycles` | Commit a new cycle, then 303 to its page | Committee_Member |
| `GET /cycles/{id}` | Allocation chart and table, timeline, binding constraint, explanations | Anyone |
| `GET /scenarios` | Chooser for the cycle to test; redirects to the latest cycle | Anyone |
| `GET /cycles/{id}/outage?start=&end=&start2=&end2=&farmer=` | Outage what-if and comparison | Anyone |
| `GET /cycles/{id}/shortage?available_pct=&extraction_pct=&farmer=` | Shortage what-if and comparison | Anyone |
| `GET /history` | Ledger records and Under_Service_Scores | Anyone |
| `GET /settings`, `POST /settings` | Cycle_Config form; read-only for Visitors | Save: Committee_Member |
| `GET /login`, `POST /login`, `POST /logout` | Sign in and sign out | Anyone |
| `GET /static/...` | Stylesheet and icon | Anyone |

All successful POSTs answer with `303 See Other` to a GET page, so a browser refresh never repeats an action. Unknown Farmers and cycles give the `404.html` page with status 404 (Req 11.12). Templates use Jinja2 autoescaping. `base.html` holds the navigation bar with the current page marked, the signed-in user or a Sign in link, flash messages stored in the session, and a `<main>` container. `app.css` uses CSS custom properties, a responsive grid that collapses to one column below 720 px, tables that scroll inside their own container, and visible focus outlines.

### Command line (`web/cli.py`)

```
fairflow-admin init-db [--db PATH]
fairflow-admin create-user USERNAME [--db PATH]     # prompts for the password twice with getpass
fairflow-web [--host 127.0.0.1] [--port 8000]        # runs uvicorn on fairflow.web.app:app
```

`create-user` rejects passwords under 8 characters and existing usernames, prints the error, and exits with status 1 (Req 16.11, 16.12). Both scripts are declared under `[project.scripts]` in `pyproject.toml`.

### Default Cycle_Config (`config.py`)

Cycle length 14 days, reference evapotranspiration 6.0 mm per day, Available_Water 9000 m³, Extraction_Limit 7500 m³, pump rate 90 m³ per hour, and two Power_Windows each day: 06:00 to 10:00 and 20:00 to 22:00. Total Power_Window time is 84 hours, so Delivery_Capacity is 7560 m³ and the Extraction_Limit is the binding limit by default. These defaults are tuned during implementation so that Capacity stays below total Water_Demand for the default network of seed 42 with 12 Farmers (Req 13.3).

## Data Models

```python
@dataclass(frozen=True)
class Farmer:
    farmer_id: str
    name: str
    area_ha: float            # > 0
    crop: str                 # key of CATALOGUE
    stage: str                # one of STAGES
    soil_moisture: float      # 0..1
    position: float           # 0 head .. 1 tail
    conveyance_efficiency: float  # (0, 1]

@dataclass(frozen=True)
class CycleConfig:
    cycle_days: float                  # > 0
    et0_mm_per_day: float              # >= 0
    available_water: float             # >= 0
    extraction_limit: float            # >= 0
    pump_rate_m3_per_h: float          # >= 0
    windows: tuple[PowerWindow, ...]

@dataclass(frozen=True)
class Demand:
    demand: float
    essential: float
    urgency: float
```

The ledger JSON file has the shape `{"version": 1, "records": [{"cycle_id", "revision", "farmer_id", "demand", "essential", "allocated", "satisfaction"}, ...]}`.

## Error Handling

| Condition | Behaviour |
|---|---|
| Invalid Farmer field, unknown crop or stage, duplicate id | `ValidationError(field, message)`. The registry is unchanged. |
| Farmer count below 10 | `ValidationError("count")`. No network is produced. |
| Non-positive cycle length, negative ET0, negative volumes or pump rate | `ValidationError` naming the field. Nothing is computed. |
| Malformed or overlapping Power_Windows | `ValidationError("windows")`. No slots are produced. |
| Pump rate zero or no windows | Valid. The Scheduler returns no slots and the full allocation as unscheduled. |
| Outage with `end <= start` | `ValidationError("outage")`. Schedule and ledger are unchanged. |
| Outage overlapping no slot | The input result is returned unchanged and no revision is appended. |
| Outage covering all remaining Power_Window time | Valid. No revised slots, and the revision records delivered volumes only. |
| Shortage percentage outside 0 to 100 | `ValidationError("percentage")`. Config is unchanged. |
| Capacity zero | Valid. All allocations are zero and `no_water = True`. |
| Corrupt, truncated, or wrong-version ledger file | `LedgerFormatError`. The in-memory ledger is unchanged. |
| Before and after contain different Farmers | `ComparisonError`. No comparison is returned. |
| Invalid value in a Web_App form or scenario query | The page is re-rendered with status 422, the submitted values, and the message next to the field. The Data_Store is unchanged. |
| Unknown Farmer or cycle in a URL | `404.html` with status 404. |
| Visitor requests a member action | 303 redirect to `/login?next=<path>`. Nothing is changed. |
| POST without a valid anti-forgery token | Status 403. Nothing is changed. |
| Wrong username or password | The sign-in form is shown again with one generic message and no session is started. |
| Data_Store with an unsupported `schema_version` | `SchemaVersionError`. The server does not start. |
| Stored cycle that does not rebuild to its ledger records | An error page explains that the stored cycle is inconsistent. No numbers are shown for it. |
| Unexpected exception in a route | A generic `500.html` page. The traceback is logged on the server and not shown to the user. |

All errors derive from `FairFlowError`. Functions validate before they mutate state, so a failed call leaves no partial effects.

## Testing Strategy

- **Property-based tests** use Hypothesis with at least 100 examples per property (`settings(max_examples=200, deadline=None, print_blob=True)` in a shared profile). Hypothesis prints the failing input and a reproduction blob on failure (Req 12.6). One test is written for each correctness property below, tagged with `# Feature: fairflow-irrigation-fairness, Property N: <title>`.
- **Example tests** cover the edge cases of Req 12.4 (zero Capacity, zero demand, single Farmer, identical Farmers, Capacity above total demand, no Power_Window, Outage covering all remaining time), the catalogue values (Req 2.8), the default config (Req 13.3), the multi-cycle cumulative absolute Head_Tail_Gap comparison (Req 5.10), corrupt ledger files (Req 5.9), invalid Outage intervals (Req 7.9), a stage advance at the final stage (Req 2.7), zero demand when the soil covers evapotranspiration (Req 3.5), a Farmer without ledger records (Req 5.5), a zero pump rate (Req 6.9), zero reduced Capacity (Req 8.8), comparison of different Farmer sets (Req 9.7), the metric fields of Req 9.1, and the text content of explanations (Req 10.5).
- **Web_App tests** use FastAPI's `TestClient` against `create_app(AppSettings(db_path=tmp_path / "test.db", secret_key="test"))`, so they never touch the user's database (Req 12.9). Fixtures provide a Visitor client and a signed-in client, and a helper reads the anti-forgery token from a page. Tests cover every page and status code, adding, editing, advancing, and deleting Farmers, field errors, loading the demo network, committing and viewing cycles, Outage and shortage what-ifs, the History page, settings, sign-in and sign-out, session expiry, Visitor redirects, missing or wrong anti-forgery tokens, 404 pages, and restart persistence by opening a second app on the same file (Req 11, 12.8, 13.4 to 13.6, 14, 15, 16). Charts are checked for the presence of an `<svg>` and the Farmer labels, not pixel by pixel.
- **Store tests** cover schema creation, the unsupported-version check, the append-only triggers, identifier allocation after deletes, and rollback when a write fails partway.
- **CLI tests** call the `create-user` and `init-db` entry functions with a temporary database and patched `getpass`.
- **Reference models**: a plain-Python demand formula and a brute-force check of delivered volume are used as independent oracles in the Demand and Outage properties.
- **Setup**: `pyproject.toml` declares dependencies and `pytest` configuration so that `pytest` runs from the project root after `pip install -e .[dev]` (Req 12.7).

## Correctness Properties

*A property is a characteristic that should hold in every valid execution of the system. Properties connect the requirements to automated, machine-checkable tests.*

### Property 1: Generated networks are valid and diverse

*For any* seed and any count of at least 10, the generated Farmer_Network has exactly `count` Farmers with unique identifiers, every Farmer passes registry validation, at least three distinct crops appear, and at least one Farmer lies in each of the head, middle, and tail segments.

**Validates: Requirements 1.1, 1.4, 1.5**

### Property 2: Determinism

*For any* seed and count, generating the network twice gives equal results. *For any* allocation inputs, running `allocate` and `explain` twice gives equal results.

**Validates: Requirements 1.3, 10.7**

### Property 3: Invalid inputs are rejected without side effects

*For any* invalid input of a validated type (network count below 10, Farmer with a bad field, unknown crop or stage, duplicate identifier, non-positive cycle length, negative ET0, negative allocation volume, malformed or overlapping Power_Window, shortage percentage outside 0 to 100, negative Cycle_Config value), the operation raises a `ValidationError` that names the offending field, and the state passed in is unchanged.

**Validates: Requirements 1.2, 2.2, 2.3, 2.4, 2.5, 3.7, 4.12, 6.10, 8.7, 13.2**

### Property 4: Advancing a stage changes only the stage

*For any* valid Farmer not at its final stage, `advance_stage` returns a Farmer whose stage is the next stage in `STAGES` and whose other fields equal the original.

**Validates: Requirements 2.6**

### Property 5: Demand matches the reference formula and stays within bounds

*For any* valid Farmer and Cycle_Config, the computed Water_Demand equals the reference formula, is at least 0, and Essential_Demand equals Water_Demand times the essential fraction so that `0 <= essential <= demand`.

**Validates: Requirements 3.1, 3.2, 3.6**

### Property 6: Demand is monotone in soil moisture and area

*For any* valid Farmer and Cycle_Config, raising Soil_Moisture does not increase Water_Demand, and raising land area does not decrease Water_Demand.

**Validates: Requirements 3.3, 3.4**

### Property 7: Allocation respects Capacity and demand

*For any* valid allocation inputs and capacity inputs, Capacity equals the minimum of the configured limits, the total allocation is at most Capacity, every allocation lies between 0 and that Farmer's demand, and the total equals `min(Capacity, total demand)` within `EPS`.

**Validates: Requirements 4.1, 4.2, 4.3, 4.4, 8.3**

### Property 8: Essential needs come first

*For any* valid allocation inputs, when Capacity is below total Essential_Demand every allocation is at most that Farmer's Essential_Demand, and when Capacity is at least total Essential_Demand every allocation is at least that Farmer's Essential_Demand. The same holds for allocations produced by a shortage scenario.

**Validates: Requirements 4.5, 4.6, 8.4**

### Property 9: Allocation is independent of input order

*For any* valid allocation inputs and any permutation of them, each Farmer receives the same allocation.

**Validates: Requirements 4.7**

### Property 10: Allocation is monotone in Capacity

*For any* valid allocation inputs and any two Capacities `c1 <= c2`, every Farmer's allocation at `c2` is at least the allocation at `c1`.

**Validates: Requirements 4.8**

### Property 11: Higher urgency never receives less

*For any* two Farmers with equal demand, essential demand, and Under_Service_Score, the Farmer with the higher Urgency_Weight receives at least as much water.

**Validates: Requirements 4.9**

### Property 12: Historical under-service raises priority

*For any* two Farmers with equal demand, essential demand, and Urgency_Weight, the Farmer with the higher Under_Service_Score receives at least as much water.

**Validates: Requirements 5.6**

### Property 13: Position does not affect allocation

*For any* valid Farmer pair that differs only in Position, with equal ledger history, a full `plan_cycle` gives both Farmers the same allocation.

**Validates: Requirements 5.7**

### Property 14: The ledger is append-only and complete

*For any* ledger and any sequence of appended revisions, the records before each append are an unchanged prefix of the records after it, and each append adds exactly one record per Farmer with the cycle identifier, revision, demand, essential demand, allocated volume, and Satisfaction_Ratio.

**Validates: Requirements 5.1, 5.2, 7.7**

### Property 15: Under_Service_Score follows the reference definition

*For any* ledger and window, each Under_Service_Score lies in 0 to 1 and equals the clamped difference between the network mean and the Farmer's mean Satisfaction_Ratio over the latest revision of each of the last N cycles, a Farmer without records scores 0, and each Satisfaction_Ratio equals allocated over demand, or 1 when demand is zero.

**Validates: Requirements 5.3, 5.4**

### Property 16: Ledger save and load round trip

*For any* ledger, saving it to a file and loading the file gives a ledger with equal records.

**Validates: Requirements 5.8**

### Property 17: Schedules are valid

*For any* allocations, positive pump rate, and valid Power_Windows, every slot lies inside one Power_Window, no two slots overlap, each slot volume equals pump rate times duration, and each Farmer's scheduled total is at most that Farmer's allocation plus `EPS`.

**Validates: Requirements 6.1, 6.2, 6.3, 6.4, 6.5**

### Property 18: Higher-priority Farmers are scheduled earlier

*For any* allocations and priorities, the first slot of a Farmer with higher priority (ties by identifier) starts no later than the first slot of a Farmer with lower priority.

**Validates: Requirements 6.6**

### Property 19: Scheduled and unscheduled volumes account for the allocation

*For any* allocations, pump rate, and Power_Windows, each Farmer's scheduled volume plus unscheduled volume equals the allocation within `EPS`, and when total allocation is at most the Delivery_Capacity every unscheduled volume is 0.

**Validates: Requirements 6.7, 6.8**

### Property 20: An Outage preserves delivered water and clears the Outage interval

*For any* cycle result and valid Outage that overlaps a slot, the delivered volume of each Farmer equals the volume of that Farmer's original slot portions before the Outage start, no retained original slot portion extends past the Outage start, and every revised slot lies inside a Power_Window that starts at or after the Outage end.

**Validates: Requirements 7.1, 7.2, 7.5**

### Property 21: An Outage conserves volume

*For any* cycle result and valid Outage, the revised Capacity equals `min(capacity - total delivered, Delivery_Capacity of windows after the Outage end)`, each Farmer's final volume equals delivered plus revised allocation and is at most that Farmer's Water_Demand, and the total of final volumes is at most the original Capacity.

**Validates: Requirements 7.3, 7.4, 7.6**

### Property 22: An Outage that overlaps no slot changes nothing

*For any* cycle result and Outage interval that overlaps no slot, the returned result equals the input and the ledger has no new revision.

**Validates: Requirements 7.10**

### Property 23: Multiple Outages are applied in start-time order

*For any* cycle result and list of valid Outages, applying the list in any order gives the same final result as applying it sorted by start time, and one ledger revision is appended for each applied Outage.

**Validates: Requirements 7.11**

### Property 24: Shortage reduces limits by the given percentage and reports essential shortfall

*For any* Cycle_Config and percentages from 0 to 100, the reduced Available_Water and Extraction_Limit equal the original times `1 - pct/100`, and each Farmer's reported Essential_Demand shortfall equals `max(0, essential - allocated)`.

**Validates: Requirements 8.1, 8.2, 8.5**

### Property 25: A declining series runs one cycle per value

*For any* non-increasing series of Available_Water values, `run_decline_series` returns one cycle result per value in order, and the ledger contains records for exactly that many new cycles.

**Validates: Requirements 8.6**

### Property 26: Metrics stay within their bounds

*For any* cycle result, each Satisfaction_Ratio, the water utilization, and the total demand satisfaction lie in 0 to 1, the Fairness_Index lies between `1/n` and 1 and equals 1 when all Satisfaction_Ratios are equal, utilization is 0 when Capacity is 0, and demand satisfaction is 1 when total demand is 0.

**Validates: Requirements 9.3, 9.4, 9.5, 9.6**

### Property 27: Comparison deltas equal after minus before

*For any* two cycle results over the same Farmers, every per-Farmer and per-metric delta equals the after value minus the before value.

**Validates: Requirements 9.2**

### Property 28: Explanations reconcile with the allocation

*For any* cycle result, each Farmer has exactly one explanation whose demand, essential demand, urgency, score, priority, and allocated volume equal the allocation result, whose essential and extra volumes sum to the allocated volume within `EPS`, and which includes the history increase and number of cycles when the Under_Service_Score is above 0.

**Validates: Requirements 10.1, 10.3, 10.4**

### Property 29: The binding constraint is correctly identified

*For any* capacity inputs and demands, the reported binding constraint is `demand_fully_met` when total demand is at most Capacity, and otherwise names a limit whose value equals Capacity.

**Validates: Requirements 10.2**

### Property 30: Scenario explanations report the change from baseline

*For any* baseline and scenario results over the same Farmers, each explanation's `delta_vs_baseline` equals the scenario allocation minus the baseline allocation.

**Validates: Requirements 10.6**

### Property 31: Stored Farmers round trip

*For any* valid Farmer fields, adding them to the Data_Store and reading the Farmer back gives equal fields under a new identifier, and editing a stored Farmer with any other valid fields replaces every field except the identifier. Closing and reopening the Data_Store gives the same Farmers.

**Validates: Requirements 14.1, 14.2, 15.3**

### Property 32: Farmer identifiers are never reused

*For any* sequence of add and delete operations, every identifier the Data_Store assigns is different from every identifier it assigned before, including deleted ones.

**Validates: Requirements 14.6**

### Property 33: Rejected writes leave the Data_Store unchanged

*For any* stored state and any invalid Farmer fields, invalid settings, or edit of a missing Farmer, the write raises a `ValidationError` naming the field and a dump of every table equals the dump taken before the call.

**Validates: Requirements 11.11, 13.6, 14.3, 15.4**

### Property 34: Committed cycles rebuild exactly and history is stable

*For any* sequence of committed cycles with Farmer adds, edits, and deletes between them, the ledger rows of earlier cycles never change, and rebuilding each committed cycle gives allocations equal to its stored ledger records within `EPS`.

**Validates: Requirements 14.7, 15.5, 15.6, 15.7**

### Property 35: Password hashes verify only the original password

*For any* two different passwords `p` and `q`, `verify_password(p, hash_password(p))` is true, `verify_password(q, hash_password(p))` is false, the encoded hash does not contain `p`, and hashing `p` twice gives different encodings.

**Validates: Requirements 16.4, 16.5, 16.6**
