# Automotive Material Risk Agent — Locked Scope

Status: implemented product boundary for the Compass pilot.

## Product promise

For an automotive plant material planner, Compass identifies which purchased
component can disrupt production or trap working capital, explains why, and
prepares the governed action required to recover the plan.

## Operating boundary

- **Primary object:** plant/MRP-area × purchased material × supplier × date
- **System of record:** SAP MRP and purchasing data
- **Operational horizon:** 60 days
- **Historical evidence:** receipt and supplier performance history
- **Cadence:** after daily MRP, with refresh after material plan changes
- **Pilot topology:** one vehicle plant plus approved stock locations

## Required decision output

Every root cause must provide:

- fixed queue: Protect production, Stabilize inbound, or Release cash;
- visible P1/P2/P3 priority and reason;
- earliest risk date and projected quantity gap;
- affected vehicle units and production orders when traceable;
- source evidence and confidence;
- one recommended action with trade-offs;
- named approving role and data timestamp;
- before/after preview and post-action verification when executable.
- selectable 7, 30, and 60 actual-calendar-day projections;
- SAP planned versus receipt-history supplier lead time and OTD evidence;
- finished-vehicle where-used models, intermediate assemblies, and usage per car;
- material-level AI actions unified from root-cause and supply-planning engines.

## Included decisions

- Expedite or reschedule an existing PO
- Convert an overdue planned order into a purchase requisition
- Create an inter-plant stock-transfer proposal
- Buy from an existing qualified source
- Reduce or cancel supply not required by the plan
- Request quality disposition for held stock
- Propose safety-stock or planned-lead-time correction
- Escalate when recovery is already inside effective lead time

## Governance

Pilot mode is approval-only. The following can never be autonomous:

- blocked/quality stock release;
- supplier changes;
- PO cancellation;
- safety-stock or lead-time changes;
- actions affecting a frozen production window.

Quality-stock actions require a Quality-team actor. Planning-parameter changes
require a Master-data-owner actor. All executed changes retain before-images and
must be rechecked by MRP.

## Excluded from this product

- demand forecasting and S&OP;
- finite-capacity production scheduling or sequencing;
- supplier discovery, RFQ, negotiation, or qualification;
- quality disposition itself;
- freight routing and booking;
- warehouse slotting and cycle counting;
- aftermarket/service-parts planning;
- component engineering and end-of-life redesign;
- finished-vehicle allocation;
- full multi-echelon network optimization;
- external-news or geopolitical monitoring.

These boundaries prevent Compass from claiming to be an ERP, APS, procurement
suite, or end-to-end supply-chain control tower.

## Pilot acceptance criteria

- Every open cause appears in exactly one fixed decision queue.
- Production risk is ranked by time and build impact, not material value alone.
- Every executable action shows its required approver.
- No ERP mutation occurs before approval.
- Quality and master-data segregation of duties is enforced by the API.
- Quantity recommendations respect configured MOQ and rounding rules.
- A simulated action never worsens projected material coverage.
- Executed actions are independently verified and exactly reversible.
