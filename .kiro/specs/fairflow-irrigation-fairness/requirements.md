# Requirements Document

## Introduction

FairFlow is a simulation-driven irrigation management platform for smallholder farmers who share a community borewell, micro-reservoir, or rotational canal. It computes each farmer's water demand, allocates a limited shared water supply fairly, remembers past allocations so that under-served farmers receive priority, schedules pumping inside the hours when electricity is available, and lets users simulate power outages and groundwater shortages. Every decision can be compared before and after a scenario and explained in plain language.

The implementation is a Python 3.11 library with a Streamlit dashboard. It is verified by an automated pytest and Hypothesis test suite. FairFlow supports SDG 2 (Zero Hunger) and SDG 6 (Clean Water and Sanitation).

## Glossary

- **FairFlow**: The complete system described in this document.
- **Farmer**: A simulated smallholder who owns one Farm and draws water from the Water_Source.
- **Farm**: The land of one Farmer, described by area in hectares, crop, Growth_Stage, Soil_Moisture, Position, and conveyance efficiency.
- **Farmer_Network**: The set of Farmers that share one Water_Source.
- **Water_Source**: The shared borewell, micro-reservoir, or canal that supplies the Farmer_Network.
- **Position**: A number from 0 (head-end, closest to the Water_Source) to 1 (tail-end, farthest). Head, middle, and tail segments are the Position ranges [0, 1/3), [1/3, 2/3), and [2/3, 1].
- **Conveyance_Efficiency**: The fraction, greater than 0 and at most 1, of water released at the Water_Source that reaches a Farm.
- **Crop_Catalogue**: The table that defines, for each supported crop and Growth_Stage, a crop coefficient, an essential fraction, and an urgency weight.
- **Growth_Stage**: One of the ordered crop stages defined in the Crop_Catalogue: initial, development, mid-season, late.
- **Soil_Moisture**: The fraction from 0 to 1 of a Farm's root-zone available water capacity that is currently stored in the soil.
- **Allocation_Cycle**: One irrigation planning period of a configured length in days.
- **Cycle_Config**: The inputs of one Allocation_Cycle: cycle length, reference evapotranspiration, Available_Water, Extraction_Limit, pump rate, and Power_Windows.
- **Available_Water**: The volume in cubic metres that the Water_Source can supply during one Allocation_Cycle.
- **Extraction_Limit**: The maximum volume in cubic metres that may be extracted from the Water_Source during one Allocation_Cycle.
- **Delivery_Capacity**: The volume in cubic metres that the pump can deliver, equal to pump rate multiplied by total Power_Window time.
- **Capacity**: The total volume that the Allocation_Engine may distribute, equal to the minimum of Available_Water, Extraction_Limit, and, where configured, Delivery_Capacity.
- **Power_Window**: A time interval, in minutes from the start of the Allocation_Cycle, during which electricity is available for pumping.
- **Outage**: A simulated interval during which electricity is unavailable.
- **Water_Demand**: The volume in cubic metres that a Farmer needs for one Allocation_Cycle, measured at the Water_Source.
- **Essential_Demand**: The part of Water_Demand that is needed to keep the crop alive at its current Growth_Stage.
- **Urgency_Weight**: The Crop_Catalogue value, at least 1, that expresses how time-critical the crop's current Growth_Stage is.
- **Satisfaction_Ratio**: Allocated volume divided by Water_Demand, defined as 1 when Water_Demand is zero.
- **Under_Service_Score**: A number from 0 to 1 that is higher when a Farmer's recent Satisfaction_Ratio is lower than the Farmer_Network average.
- **Fairness_Index**: Jain's fairness index of the Farmers' Satisfaction_Ratios.
- **Head_Tail_Gap**: Mean Satisfaction_Ratio of head-segment Farmers minus mean Satisfaction_Ratio of tail-segment Farmers.
- **Network_Generator**: The component that creates a seeded, simulated Farmer_Network.
- **Farm_Registry**: The component that stores and validates Farmers and their Farms.
- **Demand_Calculator**: The component that computes Water_Demand and Essential_Demand.
- **Allocation_Engine**: The component that divides Capacity among Farmers.
- **Allocation_Ledger**: The append-only history of allocation records.
- **Scheduler**: The component that converts allocations into pumping time slots inside Power_Windows.
- **Scenario_Simulator**: The component that applies Outages and groundwater shortages and recomputes allocations and schedules.
- **Comparison_Engine**: The component that computes metrics and before-and-after differences.
- **Explainer**: The component that produces human-readable reasons for each allocation.
- **Dashboard**: The Streamlit user interface of FairFlow.
- **Test_Suite**: The automated pytest and Hypothesis tests of FairFlow.

## Requirements

### Requirement 1: Simulated Farmer Network

**User Story:** As a project evaluator, I want a reproducible network of at least 10 simulated farmers with varied farms, so that fairness behaviour can be demonstrated on realistic diversity.

#### Acceptance Criteria

1. WHEN a seed and a farmer count of at least 10 are provided, THE Network_Generator SHALL produce a Farmer_Network containing exactly the requested number of Farmers.
2. IF the requested farmer count is below 10, THEN THE Network_Generator SHALL return a validation error and produce no Farmer_Network.
3. WHEN the same seed and farmer count are provided more than once, THE Network_Generator SHALL produce identical Farmer_Networks.
4. THE Network_Generator SHALL assign each Farmer a unique identifier, land area, crop, Growth_Stage, Soil_Moisture, Position, and Conveyance_Efficiency.
5. WHEN the farmer count is at least 10, THE Network_Generator SHALL produce a Farmer_Network with at least three distinct crops and with at least one Farmer in each of the head, middle, and tail segments.

### Requirement 2: Farm and Crop Management

**User Story:** As a water committee member, I want to maintain farmer profiles, crops, and growth stages, so that water needs reflect the current state of every farm.

#### Acceptance Criteria

1. THE Farm_Registry SHALL store for each Farmer a name, land area in hectares, crop, Growth_Stage, Soil_Moisture, Position, and Conveyance_Efficiency.
2. IF a Farmer record has a land area less than or equal to zero, THEN THE Farm_Registry SHALL reject the record with an error that names the land area field.
3. IF a Farmer record has a Position or Soil_Moisture outside 0 to 1, or a Conveyance_Efficiency less than or equal to 0 or greater than 1, THEN THE Farm_Registry SHALL reject the record with an error that names the invalid field.
4. IF a Farmer record references a crop or Growth_Stage that is not in the Crop_Catalogue, THEN THE Farm_Registry SHALL reject the record with an error that names the unknown value.
5. IF a Farmer record uses an identifier that already exists in the Farm_Registry, THEN THE Farm_Registry SHALL reject the record and leave the existing Farmer unchanged.
6. WHEN a Farmer's Growth_Stage is advanced, THE Farm_Registry SHALL set that Farmer's Growth_Stage to the next stage in the Crop_Catalogue and leave all other Farmer fields unchanged.
7. IF a Growth_Stage advance is requested for a Farmer already at the final stage, THEN THE Farm_Registry SHALL return an error and leave the Farmer unchanged.
8. THE Crop_Catalogue SHALL define for each crop and Growth_Stage a crop coefficient greater than zero, an essential fraction from 0 to 1, and an Urgency_Weight of at least 1.

### Requirement 3: Individual Water Requirement Calculation

**User Story:** As a farmer, I want my irrigation demand calculated from my farm size, crop, growth stage, and soil moisture, so that I am allocated water for what my crop actually needs.

#### Acceptance Criteria

1. WHEN a Cycle_Config is provided, THE Demand_Calculator SHALL compute for each Farmer a Water_Demand in cubic metres from land area, the crop coefficient of the Growth_Stage, reference evapotranspiration, cycle length, Soil_Moisture, and Conveyance_Efficiency.
2. THE Demand_Calculator SHALL produce a Water_Demand that is greater than or equal to zero for every Farmer.
3. THE Demand_Calculator SHALL produce a Water_Demand that does not increase as Soil_Moisture increases, all other inputs unchanged.
4. THE Demand_Calculator SHALL produce a Water_Demand that does not decrease as land area increases, all other inputs unchanged.
5. IF the soil water stored at the Farmer's Soil_Moisture covers the crop evapotranspiration of the Allocation_Cycle, THEN THE Demand_Calculator SHALL return a Water_Demand of zero for that Farmer.
6. THE Demand_Calculator SHALL compute each Farmer's Essential_Demand as Water_Demand multiplied by the essential fraction of the Farmer's Growth_Stage, so that Essential_Demand is greater than or equal to zero and at most Water_Demand.
7. IF the cycle length is less than or equal to zero or the reference evapotranspiration is negative, THEN THE Demand_Calculator SHALL return a validation error and compute no demands.

### Requirement 4: Fair Water Allocation

**User Story:** As a water committee member, I want available water divided according to need and urgency without ever exceeding what can be extracted, so that the source is used sustainably and no farmer is shut out.

#### Acceptance Criteria

1. WHEN an Allocation_Cycle is run, THE Allocation_Engine SHALL set Capacity to the minimum of Available_Water, Extraction_Limit, and, WHERE a Delivery_Capacity is configured, the Delivery_Capacity.
2. THE Allocation_Engine SHALL produce allocations whose total is less than or equal to Capacity.
3. THE Allocation_Engine SHALL allocate to each Farmer a volume that is greater than or equal to zero and less than or equal to that Farmer's Water_Demand.
4. THE Allocation_Engine SHALL allocate a total equal to the smaller of Capacity and total Water_Demand, within a tolerance of 1e-6 cubic metres.
5. WHEN Capacity is less than total Essential_Demand, THE Allocation_Engine SHALL allocate to each Farmer a volume that is at most that Farmer's Essential_Demand.
6. WHEN Capacity is greater than or equal to total Essential_Demand, THE Allocation_Engine SHALL allocate to each Farmer a volume that is at least that Farmer's Essential_Demand.
7. THE Allocation_Engine SHALL produce the same allocation for each Farmer regardless of the order in which Farmers are supplied.
8. WHEN Capacity increases and all other inputs are unchanged, THE Allocation_Engine SHALL allocate to each Farmer a volume that is greater than or equal to the volume allocated before the increase.
9. WHEN two Farmers have equal Water_Demand, Essential_Demand, and Under_Service_Score, THE Allocation_Engine SHALL allocate at least as much water to the Farmer with the higher Urgency_Weight.
10. IF Capacity is zero, THEN THE Allocation_Engine SHALL allocate zero to every Farmer.
11. IF total Water_Demand is zero, THEN THE Allocation_Engine SHALL allocate zero to every Farmer.
12. IF any input volume is negative, THEN THE Allocation_Engine SHALL return a validation error and produce no allocation.

### Requirement 5: Historical Allocation Tracking

**User Story:** As a tail-end farmer, I want past shortfalls to raise my priority, so that farmers with better physical access to the source do not benefit cycle after cycle.

#### Acceptance Criteria

1. WHEN an allocation completes, THE Allocation_Ledger SHALL append one record per Farmer containing the cycle identifier, revision number, Water_Demand, Essential_Demand, allocated volume, and Satisfaction_Ratio.
2. THE Allocation_Ledger SHALL keep every previously appended record unchanged when new records are appended.
3. THE Allocation_Ledger SHALL compute each Satisfaction_Ratio as allocated volume divided by Water_Demand, using 1 when Water_Demand is zero.
4. THE Allocation_Ledger SHALL compute each Farmer's Under_Service_Score from the latest revision of each of the most recent N cycles, as the network mean Satisfaction_Ratio minus the Farmer's mean Satisfaction_Ratio, limited to the range 0 to 1.
5. IF a Farmer has no records in the Allocation_Ledger, THEN THE Allocation_Ledger SHALL return an Under_Service_Score of 0 for that Farmer.
6. WHEN two Farmers have equal Water_Demand, Essential_Demand, and Urgency_Weight and the first Farmer has a higher Under_Service_Score, THE Allocation_Engine SHALL allocate at least as much water to the first Farmer as to the second.
7. WHEN two Farmers differ only in Position and have equal Under_Service_Score, THE Allocation_Engine SHALL allocate the same volume to both Farmers.
8. WHEN the Allocation_Ledger is saved to a file and loaded again, THE Allocation_Ledger SHALL contain records equal to the records that were saved.
9. IF a ledger file is corrupt or has an unsupported version, THEN THE Allocation_Ledger SHALL return an error and leave the in-memory ledger unchanged.
10. WHEN allocation cycles are repeated under constant scarcity on the default simulated Farmer_Network, THE Allocation_Engine SHALL produce a cumulative absolute Head_Tail_Gap no greater than the cumulative absolute Head_Tail_Gap produced when history weighting is disabled.

### Requirement 6: Smart Irrigation Scheduling

**User Story:** As a farmer, I want a clear irrigation time slot within the hours when power is on, so that I know when I can irrigate and no one else is using the pump.

#### Acceptance Criteria

1. WHEN allocations, a pump rate, and Power_Windows are provided, THE Scheduler SHALL produce time slots, each with a Farmer identifier, start time, end time, and volume.
2. THE Scheduler SHALL place every time slot entirely inside a Power_Window.
3. THE Scheduler SHALL produce time slots that do not overlap one another.
4. THE Scheduler SHALL set the volume of each time slot to the pump rate multiplied by the slot duration.
5. THE Scheduler SHALL schedule for each Farmer a total volume that is less than or equal to that Farmer's allocation.
6. THE Scheduler SHALL place the time slots of Farmers with a higher scheduling priority earlier than those of Farmers with a lower priority, using the Farmer identifier to break ties.
7. WHEN total Power_Window time is insufficient to deliver all allocations, THE Scheduler SHALL report for each Farmer an unscheduled volume equal to the allocation minus the scheduled volume.
8. WHEN total Power_Window time is sufficient to deliver all allocations, THE Scheduler SHALL schedule a volume for each Farmer equal to the allocation, within a tolerance of 1e-6 cubic metres.
9. IF the pump rate is less than or equal to zero or no Power_Window is provided, THEN THE Scheduler SHALL produce no time slots and report each Farmer's full allocation as unscheduled.
10. IF a Power_Window has an end time not after its start time or overlaps another Power_Window, THEN THE Scheduler SHALL return a validation error and produce no time slots.

### Requirement 7: Electricity Outage Simulation

**User Story:** As a water committee member, I want to simulate a power cut and see the irrigation plan rebuilt, so that I can check that no farmer loses water already allocated or delivered.

#### Acceptance Criteria

1. WHEN an Outage interval overlaps one or more scheduled time slots, THE Scenario_Simulator SHALL cancel every portion of a scheduled time slot that lies at or after the Outage start time.
2. WHEN an Outage is applied, THE Scenario_Simulator SHALL compute each Farmer's delivered volume as the volume of that Farmer's time slot portions that lie before the Outage start time.
3. WHEN an Outage is applied, THE Scenario_Simulator SHALL set the revised Capacity to the minimum of the original Capacity minus total delivered volume and the Delivery_Capacity of the Power_Windows after the Outage end time.
4. WHEN an Outage is applied, THE Scenario_Simulator SHALL run the Allocation_Engine on each Farmer's residual Water_Demand and residual Essential_Demand, each equal to the original value minus the delivered volume and not less than zero.
5. THE Scenario_Simulator SHALL place every revised time slot inside a Power_Window that starts at or after the Outage end time.
6. THE Scenario_Simulator SHALL set each Farmer's final volume to the delivered volume plus the revised allocation, so that each final volume is at most that Farmer's Water_Demand and the total of final volumes is at most the original Capacity.
7. WHEN an Outage is applied, THE Allocation_Ledger SHALL append a new revision for the Allocation_Cycle and keep all earlier records unchanged.
8. IF an Outage covers all remaining Power_Window time, THEN THE Scenario_Simulator SHALL produce no revised time slots and record only delivered volumes in the new ledger revision.
9. IF an Outage end time is not after its start time, THEN THE Scenario_Simulator SHALL return a validation error and leave the schedule and ledger unchanged.
10. IF an Outage interval overlaps no scheduled time slot, THEN THE Scenario_Simulator SHALL leave the schedule and allocations unchanged and append no ledger revision.
11. WHEN more than one Outage is applied to the same Allocation_Cycle, THE Scenario_Simulator SHALL apply them in order of start time and append one ledger revision per applied Outage.

### Requirement 8: Groundwater Shortage Simulation

**User Story:** As a water committee member, I want to simulate falling groundwater and tighter extraction limits, so that I can see how essential crop needs are protected during scarcity.

#### Acceptance Criteria

1. WHEN a shortage with an Available_Water reduction percentage is applied, THE Scenario_Simulator SHALL reduce Available_Water by that percentage.
2. WHEN a shortage with an Extraction_Limit reduction percentage is applied, THE Scenario_Simulator SHALL reduce Extraction_Limit by that percentage.
3. WHEN a shortage is applied, THE Scenario_Simulator SHALL run the Allocation_Engine with the reduced values so that the total allocation is at most the reduced Capacity.
4. WHEN the reduced Capacity is greater than or equal to total Essential_Demand, THE Scenario_Simulator SHALL produce allocations in which each Farmer receives at least that Farmer's Essential_Demand.
5. WHEN the reduced Capacity is less than total Essential_Demand, THE Scenario_Simulator SHALL report for each Farmer the Essential_Demand shortfall.
6. WHEN a declining series of Available_Water values is provided, THE Scenario_Simulator SHALL run one Allocation_Cycle per value in order and append the resulting records to the Allocation_Ledger.
7. IF a reduction percentage is less than 0 or greater than 100, THEN THE Scenario_Simulator SHALL return a validation error and leave Available_Water and Extraction_Limit unchanged.
8. IF the reduced Capacity is zero, THEN THE Scenario_Simulator SHALL produce zero allocations and flag the result as having no available water.

### Requirement 9: Before-and-After Comparisons

**User Story:** As an evaluator, I want to see how allocation, satisfaction, utilization, and fairness change after a scenario, so that I can judge the impact of outages and shortages.

#### Acceptance Criteria

1. THE Comparison_Engine SHALL compute for each scenario state the per-Farmer allocation and Satisfaction_Ratio, the total demand satisfaction, the water utilization, the Fairness_Index, the minimum Satisfaction_Ratio, and the Head_Tail_Gap.
2. WHEN a before state and an after state are provided, THE Comparison_Engine SHALL compute for each Farmer and for each metric the difference between the after value and the before value.
3. THE Comparison_Engine SHALL compute each Satisfaction_Ratio as a value from 0 to 1.
4. THE Comparison_Engine SHALL compute a Fairness_Index from 1 divided by the Farmer count up to 1, and a value of 1 when all Satisfaction_Ratios are equal.
5. THE Comparison_Engine SHALL compute water utilization as total allocated volume divided by Capacity, as a value from 0 to 1, and as 0 when Capacity is zero.
6. THE Comparison_Engine SHALL compute total demand satisfaction as total allocated volume divided by total Water_Demand, as a value from 0 to 1, and as 1 when total Water_Demand is zero.
7. IF the before state and the after state contain different sets of Farmers, THEN THE Comparison_Engine SHALL return an error and produce no comparison.

### Requirement 10: Explainable Allocation Decisions

**User Story:** As a farmer, I want to know why I received my water volume, so that I can trust the allocation and challenge it if it looks wrong.

#### Acceptance Criteria

1. WHEN an allocation is produced, THE Explainer SHALL produce for each Farmer an explanation containing Water_Demand, Essential_Demand, Urgency_Weight, Under_Service_Score, priority weight, and allocated volume.
2. THE Explainer SHALL identify in each explanation the binding constraint, chosen from Available_Water, Extraction_Limit, Delivery_Capacity, and demand fully met.
3. THE Explainer SHALL state in each explanation the volume granted for Essential_Demand and the volume granted beyond it, so that the two volumes sum to the Farmer's allocated volume within a tolerance of 1e-6 cubic metres.
4. WHEN a Farmer's Under_Service_Score is greater than zero, THE Explainer SHALL state the priority increase attributed to history and the number of cycles considered.
5. THE Explainer SHALL render each explanation as a plain-language English text that names the demand, crop urgency, history, and constraint factors.
6. WHEN an allocation is produced under an Outage or shortage scenario, THE Explainer SHALL state in each explanation the change in that Farmer's allocation relative to the baseline.
7. THE Explainer SHALL produce identical explanations for identical inputs.

### Requirement 11: Dashboard

**User Story:** As a demonstration user, I want an interactive dashboard, so that I can run scenarios, compare results, and read explanations without writing code.

#### Acceptance Criteria

1. WHEN the Dashboard starts, THE Dashboard SHALL display a table of the simulated Farmers with their land area, crop, Growth_Stage, Position, and Water_Demand.
2. WHEN a user runs the baseline allocation, THE Dashboard SHALL display each Farmer's allocation and the irrigation time slots on a timeline.
3. WHEN a user sets an Outage interval and runs it, THE Dashboard SHALL display the revised time slots and the before-and-after comparison.
4. WHEN a user sets shortage percentages and runs them, THE Dashboard SHALL display the revised allocations and the before-and-after comparison.
5. WHEN a user selects a Farmer, THE Dashboard SHALL display that Farmer's explanation.
6. WHEN a user opens the history view, THE Dashboard SHALL display the Allocation_Ledger records and each Farmer's Under_Service_Score.
7. IF a user enters an invalid scenario input, THEN THE Dashboard SHALL display the validation error message and keep the previously displayed results.

### Requirement 12: Automated Fairness Testing

**User Story:** As a maintainer, I want automated tests that check constraints, fairness, history handling, scheduling conflicts, and edge cases, so that fairness regressions are caught before release.

#### Acceptance Criteria

1. THE Test_Suite SHALL include property-based tests for the allocation constraints of Requirement 4.
2. THE Test_Suite SHALL include property-based tests for the fairness and historical priority behaviour of Requirement 5.
3. THE Test_Suite SHALL include property-based tests for the scheduling conflict rules of Requirement 6 and the Outage rules of Requirement 7.
4. THE Test_Suite SHALL include tests for these edge cases: zero Capacity, zero Water_Demand, a single Farmer, identical Farmers, Capacity above total demand, no Power_Window, and an Outage covering all remaining Power_Window time.
5. THE Test_Suite SHALL run each property-based test with at least 100 generated cases.
6. IF a property-based test fails, THEN THE Test_Suite SHALL report the generated input that caused the failure so that it can be reproduced.
7. WHEN a user runs the pytest command from the project root, THE Test_Suite SHALL execute all tests without further setup beyond installing the declared dependencies.

### Requirement 13: Cycle Configuration

**User Story:** As a water committee member, I want to configure the cycle length, evapotranspiration, water limits, pump rate, and power windows, so that simulations match local conditions.

#### Acceptance Criteria

1. THE FairFlow SHALL accept a Cycle_Config containing cycle length in days, reference evapotranspiration in millimetres per day, Available_Water, Extraction_Limit, pump rate in cubic metres per hour, and a list of Power_Windows.
2. IF a Cycle_Config contains a negative Available_Water, Extraction_Limit, or pump rate, THEN THE FairFlow SHALL return a validation error that names the invalid field.
3. WHEN no Cycle_Config is provided, THE FairFlow SHALL use a documented default Cycle_Config that yields a Capacity below total Water_Demand for the default simulated Farmer_Network.
