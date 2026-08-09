# Compass — Automotive Material Risk Agent

Compass is an SAP-connected decision agent for automotive manufacturing SCM
teams. It augments the daily MRP run: purchased production-material exceptions
are grouped into root causes, traced through the BOM to affected vehicle builds,
and turned into approval-ready recovery or inventory-reduction actions.

The product is deliberately narrow. It does not replace MRP, S&OP, production
sequencing, sourcing, quality disposition, or warehouse execution.

## The three decision queues

1. **Protect production** — physical shortages and line-stop exposure, earliest
   first.
2. **Stabilize inbound** — late POs, unconverted plans, supplier lead-time drift,
   and held stock requiring quality disposition.
3. **Release cash** — supply that can be reduced or cancelled without breaking
   the 60-day material plan.

Every decision shows its P1/P2/P3 priority, first risk date, quantity gap,
vehicle and production-order exposure, evidence confidence, recommended action,
and named business approver.

The material workspace adds three connected views:

- **7 / 30 / 60 actual-day horizons** that redraw stock projections and filter
  movement detail to dates between the MRP run date and the chosen end date.
  The 7-day material board expands into seven dated columns with the projected
  closing-stock value for each calendar day.
- **Supplier lead-time visibility** comparing SAP `PLIFZ` with median receipt
  history, on-time delivery rate, sample size, next PO, and recommended parameter
  response.
- **Vehicle-model usage** that explodes the BOM upward from a component, showing
  every affected model, intermediate assembly, quantity per vehicle, customer,
  and weekly build demand.

Each material drill-down unifies risk-agent and supply-planner outputs into an
AI next-best-action panel with priority, rationale, confidence, owner, and
approval requirement.

The Decision Center also opens with a current-day inventory position: planned
and healthy material counts, stock and attention value, open PO/requisition
lines, receipts due or overdue, approval backlog, blocked stock, and supplier
lead-time risk. MRP-derived recommendations are visible even before a deep
agent scan; they remain read-only prompts until a governed action is approved.

## Pilot governance

The pilot is **approval-only**. Material value is shown as context but never
used as authority to post automatically: an inexpensive part can still stop a
vehicle line.

- PO recovery and cancellation: Operational buyer
- Inter-plant transfer and planned-order conversion: Material planner
- Safety stock and planned lead-time changes: Master-data owner
- Blocked-stock release: Quality team

Actions keep table-level before-images, support undo, and are verified by a new
MRP run after execution. Blocked stock and planning-parameter changes are also
role-gated in the backend.

## Decision coverage

- Purchased raw materials, components, and bought-out assemblies
- Plant stock, quality/blocked stock, sister-plant stock, and inbound supply
- PRs, planned orders, POs, STOs, receipt history, BOM demand, production orders,
  and customer schedules
- MOQ and lot-size rounding
- Supplier delivery reliability and evidence-based lead times
- Multi-level where-used visibility from component to finished vehicle
- 60-day operational horizon

Internally made assemblies and finished vehicles are used to trace production
impact; their schedules are not optimized.

## Quickstart

Requires Python 3.11+ with `fastapi`, `uvicorn`, and `pytest`.

```powershell
py -3 -m backend.generate_dataset
py -3 -m backend.server
py -3 -m pytest
```

Open <http://127.0.0.1:8730> and press **Run daily review**.

## Architecture

| Layer | File | Role |
|---|---|---|
| SAP-shaped data | `backend/sap_schema.py` | Materials, stock, BOM, purchasing, production, demand, MRP, and governed agent state |
| Demo scenarios | `backend/generate_dataset.py` | Deterministic automotive dataset with seeded operational causes |
| MRP | `backend/mrp_engine.py` | 60-day stock/requirements projection, FIFO pegging, and MD06-style exceptions |
| Risk agent | `backend/agent.py` | Root cause, production impact, queue/priority, evidence, approval, verify, and undo |
| Action planner | `backend/supply_planner.py` | Buy, transfer, and reduce recommendations with policy constraints |
| API | `backend/server.py` | REST, streamed daily review, previews, decisions, and read models |
| UI | `frontend/` | Unified decision center, material health, network, evidence, approvals, and history |

## Seeded situations

- Late supplier POs
- Actual supplier lead time materially above SAP master data
- Stock available at a sister plant
- Stock held for quality disposition
- Purchased-part planned orders not converted to requisitions
- Inflated safety stock that creates false alerts and excess supply
- MOQ and lot-rounding effects
- Dual-source reliability difference
- Demand cancellation that leaves unnecessary committed supply

## Verification

The automated suite covers MRP logic, diagnosis and pegging, fixed decision
queues, P1/P2/P3 priority, approval-only governance, role separation, previews,
action execution, post-action verification, exact undo, inventory projections,
network status, and replenishment constraints.

The product boundary and release criteria are recorded in
[`docs/automotive-material-risk-scope.md`](docs/automotive-material-risk-scope.md).

## Documented simulation limits

- SQLite and simulated BAPI operations stand in for SAP ECC/S/4HANA integration.
- Dependent requirements are seeded in `RESB`; the demo MRP run does not
  re-explode BOMs or perform finite-capacity scheduling.
- Inter-plant logic models the receiving side of the stock transfer.
- Approved source lists, supplier capacity, factory calendars, and frozen fences
  are product constraints; the current demo directly exercises MOQ, rounding,
  lead time, source reliability, and approval ownership.
