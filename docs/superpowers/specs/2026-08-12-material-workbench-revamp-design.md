# Material workbench revamp — BOM explosion, planned vs actual, PO pipeline

Date: 2026-08-12
Status: approved for implementation (user delegated design: "revamp ux as u feel the best fit")

## Goal

Extend Agent 02 · Material Management with three new capabilities and restructure
the workbench UX around them:

1. **BOM explosion** — for any selected material, show which vehicles/models need
   the part, through which assemblies, at what quantity per vehicle; for
   vehicles/aggregates also show the downward component structure.
2. **Planned vs actual** — supplier delivery performance: SAP planned lead time
   (MARC.PLIFZ) and promised dates (EKET.EINDT) versus actual goods receipts
   (EKBE.BUDAT), per supplier and per receipt.
3. **In transit & existing POs** — one pipeline view of open purchase orders
   (EKPO/EKET, received vs remaining), in-transit ASN shipments (ZASN), and, for
   in-house parts, open production/planned orders (AFKO/PLAF).

## UX

The material workbench keeps its selector panel and header, and grows from two
tabs to five:

| Tab | Content |
|---|---|
| Position & 60-day plan | existing overview (metrics, chart, stock elsewhere, agent's call). ASN tracker card moves out to the pipeline tab. |
| Day-by-day plan | existing pivot table, unchanged |
| **BOM explosion** | summary chips (models fed, direct assemblies, weekly requirement); a where-used flow (part → assemblies → vehicle models); models table with qty/vehicle, via-path, weekly build, weekly requirement, dispatch yards; downward component tree for FERT/HALB materials |
| **Planned vs actual** | KPI chips (planned vs actual lead time, on-time %, receipts, qty fill rate); per-supplier scorecard with planned/actual bars; receipt history table: PO, supplier, promised date vs actual receipt date, variance chip, qty ordered vs received |
| **POs & in transit** | KPI chips (open POs, units on order, in transit, overdue lines); ASN tracker (moved here); open-PO table with received/remaining progress and status (in transit / overdue / scheduled); production + planned orders for in-house parts |

Empty states: purchased-part views (planned vs actual, POs) show a clear
"produced in-house" note for FERT/HALB; BOM views show "purchased part — no
components" for ROH downward.

## Backend

All data rides on the existing `/api/md04/{matnr}` payload (the workbench's
single detail request). New keys:

- `bom`: `{components: [tree], parents: [direct where-used]}` from MAST/STPO,
  recursive downward with cycle guard; components carry stock, status-ish info,
  and supplier (for ROH). Upward model explosion continues to come from the
  existing `used_in_models`.
- `plan_vs_actual`: `{summary, suppliers: [...], receipts: [...]}` built from
  EKBE 'E' receipts joined to EKKO (supplier, order date) and earliest EKET
  schedule date; per-supplier median actual lead time vs PLIFZ and on-time rate
  (reuses supply_planner.vendor_stats logic shape).
- `pipeline`: `{pos: [...], orders: [...]}` — open EKPO items with EKET lines
  (qty, received WEMNG, remaining, next due, overdue vs MRP as-of date), joined
  to ZASN for in-transit status, valued at NETPR; and open AFKO/AFPO production
  orders + PLAF planned orders for in-house materials.

No schema changes; ZASN already exists. No new endpoints.

## Testing

- `py -3.12 -m pytest tests/` stays green.
- Manual: start server, GET /api/md04 for a ROH (RM-ECU-ENG), a HALB
  (AG-ENG-D20) and a FERT (VH-SUV-TRX); verify new keys; load UI and click
  through all five tabs for each material type.
