# Implementation Plan: FairFlow Irrigation Fairness

## Overview

Build the `fairflow` Python 3.11 library bottom-up (catalogue, registry, demand, allocation, ledger, scheduler, scenarios, metrics, explanations), then the user interface. Tasks 1 to 15 built the library and a first Streamlit dashboard. Tasks 16 to 22 replace the dashboard with a FastAPI web application (`fairflow.web`) backed by SQLite, with Farmer record management and sign-in for committee members. Each component is followed by its tests. Property tests use Hypothesis with at least 100 examples and are tagged `# Feature: fairflow-irrigation-fairness, Property N: <title>`.

## Tasks

- [x] 1. Set up project scaffolding
  - Create `pyproject.toml` with the `fairflow` package under `src/`, runtime dependencies (streamlit, pandas) and a `dev` extra (pytest, hypothesis), plus pytest configuration so that `pytest` runs from the project root
  - Create `src/fairflow/errors.py` with `FairFlowError`, `ValidationError(field, message)`, `LedgerFormatError`, and `ComparisonError`
  - Create `src/fairflow/models.py` with the frozen dataclasses `Farmer`, `PowerWindow`, `CycleConfig`, and `Demand`, and the constant `EPS = 1e-6`
  - Create `tests/conftest.py` that registers a Hypothesis profile with `max_examples=200`, `deadline=None`, and `print_blob=True`, and create `tests/strategies.py` with shared strategies for valid Farmers, Cycle_Configs, Power_Windows, and allocation inputs
  - _Requirements: 12.5, 12.6, 12.7_

- [x] 2. Implement the crop catalogue, farm registry, and network generator
  - [x] 2.1 Implement `catalog.py`
    - Define `STAGES`, `StageParams`, and `CATALOGUE` for wheat, maize, tomato, cotton, onion, and chickpea with crop coefficient, essential fraction, and Urgency_Weight per stage
    - _Requirements: 2.8_
  - [x] 2.2 Implement `registry.py`
    - Implement `validate_farmer` and `FarmRegistry` with `add`, `get`, `all`, and `advance_stage`
    - Reject non-positive area, out-of-range Position, Soil_Moisture, and Conveyance_Efficiency, unknown crop or stage, and duplicate identifiers, each with an error that names the field
    - Return an error and leave the Farmer unchanged when advancing from the final stage
    - _Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7_
  - [x] 2.3 Implement `network.py`
    - Implement `generate_network(seed, count=12)` with `random.Random(seed)`, evenly spaced shuffled positions, cyclic crop assignment, and clamped Conveyance_Efficiency
    - Raise `ValidationError("count")` when `count < 10`
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5_
  - [x]* 2.4 Write property test for generated networks
    - **Property 1: Generated networks are valid and diverse**
    - **Validates: Requirements 1.1, 1.4, 1.5**
  - [x]* 2.5 Write property test for stage advance
    - **Property 4: Advancing a stage changes only the stage**
    - **Validates: Requirements 2.6**

- [x] 3. Implement cycle configuration and demand calculation
  - [x] 3.1 Implement `config.py`
    - Add `validate_config` that names the invalid field for negative Available_Water, Extraction_Limit, pump rate, non-positive cycle length, or negative ET0
    - Add the documented default Cycle_Config (14 days, 6.0 mm/day, 9000 m³ available, 7500 m³ limit, 90 m³/h, two daily windows) and a helper that builds the daily windows
    - _Requirements: 13.1, 13.2, 13.3, 3.7_
  - [x] 3.2 Implement `demand.py`
    - Implement `compute_demand` and `compute_demands` using the design formula (crop ET minus soil water store, 10 m³ per mm per ha, divided by Conveyance_Efficiency) and the essential fraction of the Growth_Stage
    - _Requirements: 3.1, 3.2, 3.5, 3.6, 3.7_
  - [x]* 3.3 Write property test for demand correctness
    - **Property 5: Demand matches the reference formula and stays within bounds**
    - **Validates: Requirements 3.1, 3.2, 3.6**
  - [x]* 3.4 Write property test for demand monotonicity
    - **Property 6: Demand is monotone in soil moisture and area**
    - **Validates: Requirements 3.3, 3.4**

- [x] 4. Checkpoint: registry, generator, and demand
  - Run `pytest`, confirm all tests pass, and ask the user if questions arise.

- [x] 5. Implement the allocation engine
  - [x] 5.1 Implement `allocator.py`
    - Implement `AllocationInput`, `CapacityInputs`, `compute_capacity`, `weighted_fill`, `allocate`, `AllocationResult`, and `FarmerAllocation`
    - Run tier 1 on Essential_Demand and tier 2 on the remaining demand, with weight `tier_cap × urgency × (1 + history_boost × under_service)`
    - Compute the binding constraint and return zero allocations for zero Capacity or zero demand
    - Raise `ValidationError` for negative inputs
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.10, 4.11, 4.12, 5.6_
  - [x]* 5.2 Write property test for allocation feasibility
    - **Property 7: Allocation respects Capacity and demand**
    - **Validates: Requirements 4.1, 4.2, 4.3, 4.4, 8.3**
  - [x]* 5.3 Write property test for essential-first allocation
    - **Property 8: Essential needs come first**
    - **Validates: Requirements 4.5, 4.6, 8.4**
  - [x]* 5.4 Write property test for order independence
    - **Property 9: Allocation is independent of input order**
    - **Validates: Requirements 4.7**
  - [x]* 5.5 Write property test for Capacity monotonicity
    - **Property 10: Allocation is monotone in Capacity**
    - **Validates: Requirements 4.8**
  - [x]* 5.6 Write property test for urgency ordering
    - **Property 11: Higher urgency never receives less**
    - **Validates: Requirements 4.9**
  - [x]* 5.7 Write property test for historical priority
    - **Property 12: Historical under-service raises priority**
    - **Validates: Requirements 5.6**

- [x] 6. Implement the allocation ledger
  - [x] 6.1 Implement `ledger.py`
    - Implement `LedgerRecord`, `satisfaction_ratio`, and `AllocationLedger` with `append_revision`, `records`, `under_service_scores`, `fork`, `save`, and `load`
    - Compute Under_Service_Score from the latest revision of each of the last N cycles, return 0 for Farmers without records, and write JSON with `{"version": 1, "records": [...]}`
    - Raise `LedgerFormatError` for corrupt, truncated, or wrong-version files and leave the in-memory ledger unchanged
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.8, 5.9_
  - [x]* 6.2 Write property test for append-only behaviour
    - **Property 14: The ledger is append-only and complete**
    - **Validates: Requirements 5.1, 5.2, 7.7**
  - [x]* 6.3 Write property test for Under_Service_Score
    - **Property 15: Under_Service_Score follows the reference definition**
    - **Validates: Requirements 5.3, 5.4**
  - [x]* 6.4 Write property test for ledger persistence
    - **Property 16: Ledger save and load round trip**
    - **Validates: Requirements 5.8**
  - [x] 6.5 Write example tests for ledger edge cases
    - Cover a Farmer with no records, a corrupt file, a truncated file, and an unsupported version
    - _Requirements: 5.5, 5.9_

- [x] 7. Implement the scheduler
  - [x] 7.1 Implement `scheduler.py`
    - Implement `PowerWindow` validation (`validate_windows`), `Slot`, `Schedule`, `delivery_capacity`, and `schedule`
    - Order Farmers by `(-priority, farmer_id)`, fill sorted windows sequentially (splitting across windows), and report unscheduled volume
    - Return no slots and full unscheduled volume for a zero pump rate or no windows, and raise `ValidationError("windows")` for malformed or overlapping windows
    - _Requirements: 6.1, 6.2, 6.3, 6.4, 6.5, 6.6, 6.7, 6.8, 6.9, 6.10_
  - [x]* 7.2 Write property test for schedule validity
    - **Property 17: Schedules are valid**
    - **Validates: Requirements 6.1, 6.2, 6.3, 6.4, 6.5**
  - [x]* 7.3 Write property test for scheduling priority
    - **Property 18: Higher-priority Farmers are scheduled earlier**
    - **Validates: Requirements 6.6**
  - [x]* 7.4 Write property test for volume accounting
    - **Property 19: Scheduled and unscheduled volumes account for the allocation**
    - **Validates: Requirements 6.7, 6.8**

- [x] 8. Checkpoint: allocation, ledger, and scheduler
  - Run `pytest`, confirm all tests pass, and ask the user if questions arise.

- [x] 9. Implement cycle orchestration and scenarios
  - [x] 9.1 Implement `plan_cycle` and `run_cycle` in `scenarios.py`
    - Define `CycleResult`
    - Compute demands, read Under_Service_Scores from the ledger, pass Delivery_Capacity to the Allocation_Engine, schedule the allocation, and append revision 1 in `run_cycle`
    - _Requirements: 4.1, 5.1, 5.6, 6.1, 13.1_
  - [x] 9.2 Implement `Outage`, `apply_outage`, and `apply_outages`
    - Validate the interval, return the input unchanged when no slot overlaps, cancel slot portions at or after the start, compute delivered volume, compute revised Capacity, re-allocate residual demand, reschedule inside windows after the end, and append revision `n + 1` with final volumes
    - Sort multiple Outages by start time and skip those that overlap no slot
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.5, 7.6, 7.7, 7.8, 7.9, 7.10, 7.11_
  - [x] 9.3 Implement `Shortage`, `apply_shortage`, and `run_decline_series`
    - Validate percentages from 0 to 100, reduce Available_Water and Extraction_Limit, compute `essential_shortfall` and `no_water`, and run one cycle per value of a declining series in order
    - _Requirements: 8.1, 8.2, 8.3, 8.4, 8.5, 8.6, 8.7, 8.8_
  - [x]* 9.4 Write property test for position neutrality
    - **Property 13: Position does not affect allocation**
    - **Validates: Requirements 5.7**
  - [x]* 9.5 Write property test for Outage delivery and slot placement
    - **Property 20: An Outage preserves delivered water and clears the Outage interval**
    - **Validates: Requirements 7.1, 7.2, 7.5**
  - [x]* 9.6 Write property test for Outage conservation
    - **Property 21: An Outage conserves volume**
    - **Validates: Requirements 7.3, 7.4, 7.6**
  - [x]* 9.7 Write property test for non-overlapping Outages
    - **Property 22: An Outage that overlaps no slot changes nothing**
    - **Validates: Requirements 7.10**
  - [x]* 9.8 Write property test for multiple Outages
    - **Property 23: Multiple Outages are applied in start-time order**
    - **Validates: Requirements 7.11**
  - [x]* 9.9 Write property test for shortage reduction and shortfall
    - **Property 24: Shortage reduces limits by the given percentage and reports essential shortfall**
    - **Validates: Requirements 8.1, 8.2, 8.5**
  - [x]* 9.10 Write property test for declining series
    - **Property 25: A declining series runs one cycle per value**
    - **Validates: Requirements 8.6**

- [x] 10. Implement the comparison engine
  - [x] 10.1 Implement `metrics.py`
    - Implement `jain_index`, `compute_metrics`, `compare`, `Metrics`, and `Comparison` with per-Farmer and per-metric deltas and the Head_Tail_Gap by Position segment
    - Raise `ComparisonError` when the Farmer sets differ
    - _Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 9.7_
  - [x]* 10.2 Write property test for metric bounds
    - **Property 26: Metrics stay within their bounds**
    - **Validates: Requirements 9.3, 9.4, 9.5, 9.6**
  - [x]* 10.3 Write property test for comparison deltas
    - **Property 27: Comparison deltas equal after minus before**
    - **Validates: Requirements 9.2**

- [x] 11. Implement the explainer
  - [x] 11.1 Implement `explain.py`
    - Implement `Explanation` and `explain` with demand, essential, urgency, score, history increase percentage, cycles considered, priority, essential and extra volumes, binding constraint, delta against a baseline, and a fixed-template English text
    - _Requirements: 10.1, 10.2, 10.3, 10.4, 10.5, 10.6, 10.7_
  - [x]* 11.2 Write property test for explanation reconciliation
    - **Property 28: Explanations reconcile with the allocation**
    - **Validates: Requirements 10.1, 10.3, 10.4**
  - [x]* 11.3 Write property test for the binding constraint
    - **Property 29: The binding constraint is correctly identified**
    - **Validates: Requirements 10.2**
  - [x]* 11.4 Write property test for scenario deltas
    - **Property 30: Scenario explanations report the change from baseline**
    - **Validates: Requirements 10.6**

- [x] 12. Write cross-cutting and edge-case tests
  - [x]* 12.1 Write property test for determinism
    - **Property 2: Determinism**
    - **Validates: Requirements 1.3, 10.7**
  - [x]* 12.2 Write property test for input validation
    - **Property 3: Invalid inputs are rejected without side effects**
    - **Validates: Requirements 1.2, 2.2, 2.3, 2.4, 2.5, 3.7, 4.12, 6.10, 8.7, 13.2**
  - [x] 12.3 Write example tests for edge cases and fixed expectations
    - Cover zero Capacity, zero Water_Demand, a single Farmer, identical Farmers, Capacity above total demand, no Power_Window, zero pump rate, an Outage covering all remaining Power_Window time, an invalid Outage interval, a stage advance at the final stage, zero demand when soil covers evapotranspiration, zero reduced Capacity, and comparison of different Farmer sets
    - Check the catalogue value ranges, the default Cycle_Config being scarce for seed 42 with 12 Farmers, the metric fields, and the keywords in rendered explanation text
    - _Requirements: 2.7, 2.8, 3.5, 4.10, 4.11, 6.9, 7.8, 7.9, 8.8, 9.1, 9.7, 10.5, 12.4, 13.3_
  - [x] 12.4 Write the multi-cycle fairness example test
    - Run several cycles on the default network with history weighting on and off and assert that the cumulative absolute Head_Tail_Gap with history is no greater than without it
    - _Requirements: 5.10_

- [x] 13. Checkpoint: library complete
  - Run `pytest`, confirm all tests pass, and ask the user if questions arise.

- [x] 14. Implement the Streamlit dashboard
  - [x] 14.1 Create `dashboard.py` with sidebar, Farmers tab, and Baseline tab
    - Add sidebar inputs for seed, farmer count, and Cycle_Config values, keep state in `st.session_state`, show the Farmer table, and show the allocation chart and slot timeline after the baseline run
    - _Requirements: 11.1, 11.2_
  - [x] 14.2 Add the Outage and Shortage tabs
    - Add interval and percentage inputs, run `apply_outages` and `apply_shortage` on a forked ledger, and show revised slots, revised allocations, and the before-and-after comparison table
    - _Requirements: 11.3, 11.4_
  - [x] 14.3 Add the Explain and History tabs and error handling
    - Show the selected Farmer's explanation, the ledger records, and each Farmer's Under_Service_Score
    - Catch `FairFlowError`, call `st.error`, and keep the previous results
    - _Requirements: 11.5, 11.6, 11.7_
  - [x] 14.4 Write dashboard tests with `streamlit.testing.v1.AppTest`
    - Check that the tabs render, that Outage and shortage runs show a comparison, that selecting a Farmer shows an explanation, and that invalid input shows an error and keeps previous results
    - _Requirements: 11.1, 11.2, 11.3, 11.4, 11.5, 11.6, 11.7_

- [x] 15. Document and finish
  - [x] 15.1 Write `README.md`
    - Describe the problem, install command `pip install -e .[dev]`, run commands `pytest` and `streamlit run src/fairflow/dashboard.py`, the allocation algorithm, and the SDG 2 and SDG 6 alignment
    - _Requirements: 12.7_
  - [x] 15.2 Final checkpoint
    - Run `pytest`, confirm all tests pass, and ask the user if questions arise.

- [x] 16. Prepare the project for the web app
  - [x] 16.1 Update dependencies and remove the Streamlit dashboard
    - In `pyproject.toml`, add `fastapi`, `uvicorn`, `jinja2`, `python-multipart`, and `itsdangerous` to the runtime dependencies and `httpx` to the `dev` extra, and remove `streamlit`, `pandas`, and `altair`
    - Declare the `fairflow-admin` and `fairflow-web` console scripts and include `web/templates/**` and `web/static/**` as package data
    - Delete `src/fairflow/dashboard.py` and `tests/test_dashboard.py`, create the empty `src/fairflow/web/` package and `tests/web/` directory, and confirm `pytest` still passes
    - _Requirements: 12.7_

- [x] 17. Implement the Data_Store
  - [x] 17.1 Implement `web/settings.py` and the Farmer and settings parts of `web/store.py`
    - Add `AppSettings` and `load_settings` reading `FAIRFLOW_DB_PATH`, `FAIRFLOW_SECRET_KEY`, and `FAIRFLOW_HTTPS_ONLY`, generating a random key with a warning when the key is missing
    - Create the version-1 schema and default Cycle_Config for a new file, raise `SchemaVersionError` for any other `schema_version`, and add `transaction()` with `BEGIN IMMEDIATE` and rollback on error
    - Implement `list_farmers`, `get_farmer`, `add_farmer` with identifiers from `meta.next_farmer_number`, `update_farmer`, `delete_farmer`, `load_demo_network` (only when no Farmers are stored), `get_config`, and `save_config` from daily `HH:MM` windows, validating with the library before every write and using `?` placeholders only
    - _Requirements: 13.4, 13.5, 13.6, 14.1, 14.2, 14.3, 14.5, 14.6, 14.9, 14.10, 15.1, 15.2, 15.3, 15.4, 15.8, 15.9_
  - [x] 17.2 Add cycles and the ledger to `web/store.py`
    - Add the `cycles` and `ledger_records` tables with the append-only triggers, `next_cycle_id`, `insert_cycle` (snapshot and ledger rows in one transaction), `list_cycles`, `get_cycle`, and `ledger(before_cycle=None)`
    - _Requirements: 14.7, 15.5, 15.6_
  - [x]* 17.3 Write property test for stored Farmers
    - **Property 31: Stored Farmers round trip**
    - **Validates: Requirements 14.1, 14.2, 15.3**
  - [x]* 17.4 Write property test for identifier reuse
    - **Property 32: Farmer identifiers are never reused**
    - **Validates: Requirements 14.6**
  - [x]* 17.5 Write property test for rejected writes
    - **Property 33: Rejected writes leave the Data_Store unchanged**
    - **Validates: Requirements 11.11, 13.6, 14.3, 15.4**
  - [x] 17.6 Write example tests for the Data_Store
    - Cover creation of a new file with the default Cycle_Config, an unsupported schema version, the triggers rejecting ledger updates and deletes, identifier allocation after deletes, loading the demo network into an empty and a non-empty store, rollback when a write fails partway, and reopening the same file
    - _Requirements: 14.6, 14.10, 15.2, 15.3, 15.4, 15.5, 15.8_

- [x] 18. Implement authentication and the command line
  - [x] 18.1 Implement `web/auth.py`
    - Implement `hash_password` and `verify_password` with `hashlib.scrypt` and a random salt, `current_user` with the 8-hour limit, `require_member` that redirects to `/login?next=<path>`, `csrf_token`, `check_csrf` returning 403, and `safe_next`
    - _Requirements: 16.2, 16.3, 16.6, 16.8, 16.9, 16.10_
  - [x] 18.2 Implement `web/cli.py`
    - Add `fairflow-admin init-db` and `fairflow-admin create-user USERNAME` with a twice-entered `getpass` password, rejecting short passwords and existing usernames with exit status 1, and `fairflow-web` that runs Uvicorn
    - _Requirements: 16.11, 16.12_
  - [x]* 18.3 Write property test for password hashing
    - **Property 35: Password hashes verify only the original password**
    - **Validates: Requirements 16.4, 16.5, 16.6**
  - [x] 18.4 Write example tests for authentication helpers and the command line
    - Cover session expiry, `safe_next` rejecting external and `//` targets, a missing and a wrong anti-forgery token, and `create-user` success, short password, and duplicate username
    - _Requirements: 16.8, 16.9, 16.11, 16.12_

- [x] 19. Implement forms, services, and charts
  - [x] 19.1 Implement `web/forms.py`
    - Implement `FormResult`, `parse_farmer_form`, `parse_settings_form`, `parse_outage_query` (hours to minutes, up to two Outages), and `parse_shortage_query`, mapping both parse failures and library `ValidationError.field` values to form field names
    - _Requirements: 11.11, 13.5, 13.6, 14.3_
  - [x] 19.2 Implement `web/services.py`
    - Implement `commit_cycle` (rejects an empty Farmer list), `rebuild_cycle` with the check against stored ledger records, `run_outage`, `run_shortage`, and `ScenarioView` with explanations against the committed cycle, none of which write during a scenario
    - _Requirements: 11.7, 11.8, 11.9, 14.11, 15.6, 15.7_
  - [x] 19.3 Implement `web/charts.py`
    - Generate inline, escaped SVG for the stacked allocation chart, the slot timeline with optional Outage shading, and the Under_Service_Score chart, each with a `viewBox` and `<title>`
    - _Requirements: 11.5, 11.10, 11.13, 11.14_
  - [x]* 19.4 Write property test for committed cycles
    - **Property 34: Committed cycles rebuild exactly and history is stable**
    - **Validates: Requirements 14.7, 15.5, 15.6, 15.7**
  - [x] 19.5 Write example tests for forms, services, and charts
    - Cover non-numeric and out-of-range form values, committing with no Farmers, rebuilding after a Farmer edit, scenarios leaving the store unchanged, and charts containing an `<svg>` and escaped Farmer names
    - _Requirements: 11.7, 11.8, 11.11, 14.7, 14.11, 15.7_

- [x] 20. Checkpoint: web back end
  - Run `pytest`, confirm all tests pass, and ask the user if questions arise.

- [x] 21. Implement the web pages
  - [x] 21.1 Implement `web/app.py`, the shared layout, and sign-in
    - Implement `create_app(settings)` with `SessionMiddleware`, Jinja2 templates with autoescaping, static files, the 404 and 500 handlers, and a module-level `app` built from `load_settings()`
    - Write `base.html` with the navigation bar, signed-in user or Sign in link, and flash messages, and `app.css` with a responsive layout, scrollable tables, and visible focus outlines
    - Add `GET /login`, `POST /login` with one generic failure message and a dummy-hash check for unknown users, and `POST /logout`
    - Write HTTP tests in `tests/web/` with fixtures for a temporary Data_Store, a Visitor client, and a signed-in client
    - _Requirements: 11.1, 11.12, 11.13, 11.14, 11.15, 12.9, 16.4, 16.5, 16.7, 16.9, 16.10_
  - [x] 21.2 Implement the Overview and Farmers pages
    - Add the Overview page, the Farmers table, add and edit forms that re-render with field errors and status 422, the Farmer detail page, the delete confirmation page and delete action, the advance-stage action, and the load-demo-network form shown when no Farmers are stored
    - Write HTTP tests for each page and action, including Visitor redirects and field errors
    - _Requirements: 11.2, 11.3, 11.4, 11.11, 14.1, 14.2, 14.3, 14.4, 14.5, 14.8, 14.9, 14.10, 16.2, 16.3_
  - [x] 21.3 Implement the Cycles pages
    - Add the cycle list with the Run cycle button for Committee_Members, `POST /cycles` with a 303 redirect, and the cycle page with the allocation chart and table, timeline, binding constraint, and per-Farmer explanations
    - Write HTTP tests for running, listing, and viewing cycles and for running a cycle with no Farmers
    - _Requirements: 11.5, 11.6, 14.11, 15.6, 16.2_
  - [x] 21.4 Implement the Scenarios pages
    - Add `/scenarios`, the Outage page with up to two intervals in hours, and the shortage page, each as a GET form that shows the revised timeline or allocations, Essential_Demand shortfall, comparison tables, and the selected Farmer's explanation with the change from the committed cycle
    - Write HTTP tests for both scenarios, an Outage that overlaps no slot, invalid values, and an unchanged Data_Store afterwards
    - _Requirements: 11.7, 11.8, 11.9, 11.11, 16.1_
  - [x] 21.5 Implement the History and Settings pages
    - Add the History page with ledger records and the score chart and table, and the Settings page that is read-only for Visitors and saves the Cycle_Config with daily `HH:MM` Power_Windows for Committee_Members
    - Write HTTP tests for both pages, an invalid setting keeping the stored Cycle_Config, and new demands after a save
    - _Requirements: 11.10, 11.11, 13.4, 13.5, 13.6, 16.1, 16.2_
  - [x] 21.6 Write cross-cutting Web_App tests
    - Check that every POST route rejects a missing anti-forgery token with 403, that every member action redirects a Visitor without changing the store, that 404 pages are returned for unknown Farmers and cycles, that every page links its stylesheet from `/static/` and contains no external `http` resource, and that a second app on the same file shows the same data
    - _Requirements: 11.12, 11.14, 12.8, 15.3, 16.3, 16.9_

- [x] 22. Document and finish the web app
  - [x] 22.1 Update `README.md`
    - Replace the Streamlit instructions with `fairflow-admin init-db`, `fairflow-admin create-user`, `fairflow-web`, the environment variables, and a description of each page and of who may change data
    - _Requirements: 12.7, 15.1, 16.11_
  - [x] 22.2 Final checkpoint
    - Run `pytest`, confirm all tests pass, and ask the user if questions arise.

## Notes

- Tasks marked with `*` are optional property-based tests and can be skipped for a faster minimum viable product. Req 12 expects them in the full suite.
- Each property test file begins with the tag `# Feature: fairflow-irrigation-fairness, Property N: <title>` and uses the shared Hypothesis profile.
- Task 14 built the Streamlit dashboard, which task 16.1 removes. Its requirements (the old Requirement 11) are replaced by the Web_App requirements and covered by task 21.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1"] },
    { "id": 1, "tasks": ["2.1", "3.1", "5.1", "7.1"] },
    { "id": 2, "tasks": ["2.2", "3.2", "5.2", "5.3", "5.4", "5.5", "5.6", "5.7", "6.1", "7.2", "7.3", "7.4"] },
    { "id": 3, "tasks": ["2.3", "2.5", "3.3", "3.4", "6.2", "6.3", "6.4", "6.5"] },
    { "id": 4, "tasks": ["2.4", "8"] },
    { "id": 5, "tasks": ["4", "9.1"] },
    { "id": 6, "tasks": ["9.2", "9.3", "9.4", "10.1", "11.1"] },
    { "id": 7, "tasks": ["9.5", "9.6", "9.7", "9.8", "9.9", "9.10", "10.2", "10.3", "11.2", "11.3", "11.4", "12.1", "12.2", "12.3", "12.4", "14.1"] },
    { "id": 8, "tasks": ["13", "14.2"] },
    { "id": 9, "tasks": ["14.3"] },
    { "id": 10, "tasks": ["14.4", "15.1"] },
    { "id": 11, "tasks": ["15.2"] },
    { "id": 12, "tasks": ["16.1"] },
    { "id": 13, "tasks": ["17.1", "18.1", "19.1", "19.3"] },
    { "id": 14, "tasks": ["17.2", "17.3", "17.4", "17.5", "18.2", "18.3"] },
    { "id": 15, "tasks": ["17.6", "18.4", "19.2"] },
    { "id": 16, "tasks": ["19.4", "19.5"] },
    { "id": 17, "tasks": ["20"] },
    { "id": 18, "tasks": ["21.1"] },
    { "id": 19, "tasks": ["21.2", "21.3", "21.5"] },
    { "id": 20, "tasks": ["21.4"] },
    { "id": 21, "tasks": ["21.6", "22.1"] },
    { "id": 22, "tasks": ["22.2"] }
  ]
}
```
