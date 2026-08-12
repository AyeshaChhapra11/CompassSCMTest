# Supplier Desk — outbound supplier actions agent

Date: 2026-08-12
Status: approved (design reviewed in session)

## Purpose

A fourth Compass agent that owns everything leaving the company addressed to a
supplier: purchase orders, delivery escalations, quality claims / debit notes,
and supplier scorecards. It merges the supplier-facing HITL use cases into one
case pipeline: the agent detects a situation, drafts the outbound document with
per-field confidence, the buyer reviews and edits, and only an explicit approval
dispatches anything. Demo framing: "Compass drafts what you'd send; you decide
what actually leaves the building."

## Scope

In scope:

- New sidebar agent page `Supplier Desk` (route `supplier`).
- Situation-first radar: cards grouped by supplier, each with severity,
  evidence chips, and a pre-selected action type.
- Case review split view: live SAP evidence left, drafted document right,
  per-field confidence with an amber "needs your review" state that blocks
  approval until confirmed or edited.
- Four action types (below), one shared case lifecycle:
  `detected → in_review → approved|rejected`, plus `undone` where the
  underlying action supports it.
- Outbox tab: dispatched documents with rendered view, verification status,
  and undo where supported.
- Small dataset addition: 2–3 rejected-receipt movements (EKBE, movement 122)
  tied to blocked stock so quality claims carry real quantities and values.

Out of scope: real email/ERP integration (simulated dispatch + ZLOG audit),
changes to existing agents' behavior, supplier onboarding/master-data editing.

## Action types and data sources

| Action | Situation trigger | Draft contents | Low-confidence fields |
|---|---|---|---|
| Create PO | Purchased material (`BESKZ=F`) with projected shortage and no covering receipt | Vendor by reliability, qty to restore plan target, price from MBEW, need-by from lead-time evidence; multiple shortage lines for the same vendor merge into one multi-line PO | Vendor when history is thin; qty when MOQ/rounding changed it |
| Delivery escalation | Vendor with past-due EKET lines or actual lead time above PLIFZ (merges expedite packet + capacity reconciliation) | Escalation email + evidence pack: past-due table, affected vehicle builds via pegging, requested recovery dates | Requested recovery dates (buyer judgment) |
| Quality claim / debit note | Blocked/inspection stock (MARD.SPEME/INSME) traced to a vendor's receipts, incl. seeded 122 returns | Debit note with GR references, rejected qty, value at moving-average price, 8D request | Claim amount when rejection spans multiple receipts |
| Supplier scorecard | Every vendor with receipt history (period review) | OTD %, lead-time adherence, PPM, volume, spend, drafted grades | Subjective ratings (responsiveness, collaboration) — always review |

## Backend

New module `backend/supplier_desk.py`; one new Z-table:

```
ZSDCASE (
  CASE_ID TEXT PRIMARY KEY,      -- SD001…
  CTYPE TEXT,                    -- create_po|escalation|quality_claim|scorecard
  LIFNR TEXT, MATERIALS TEXT,    -- JSON list
  TITLE TEXT, SEVERITY TEXT,     -- P1|P2|P3
  EVIDENCE TEXT,                 -- JSON (queries rendered client-side)
  DRAFT TEXT,                    -- JSON doc; each field {value, confidence, note}
  STATUS TEXT,                   -- detected|in_review|approved|rejected|undone
  DOC TEXT,                      -- created document refs (PO no / outbox id)
  BEFORE_IMAGE TEXT, VERIFIED TEXT, VERIFY_NOTE TEXT,
  REJECT_REASON TEXT, ACTOR TEXT,
  CREATED_AT TEXT, UPDATED_AT TEXT
)
```

Endpoints under `/api/supplier-desk/`:

- `GET state` — cases + outbox + per-supplier rollup + KPIs.
- `POST scan` — regenerate `detected` cases (approved/rejected history kept).
- `GET cases/{id}` — full evidence + draft.
- `POST cases/{id}/approve` — body carries edited fields + actor; rejects if
  any low-confidence field is unconfirmed. PO cases delegate to
  `supply_planner.create_po_from_draft`-style governed release (audit trail,
  before-image, MRP verify). Other types render the document into the outbox
  and log to ZLOG.
- `POST cases/{id}/reject` — reason required.
- `POST cases/{id}/undo` — PO cases only (delegates to the governed undo).

Detection reuses existing engines: `mrp_engine.run_mrp` for shortages,
receipt-history queries (EKET/EKBE) for OTD and lead-time drift, MARD for
blocked stock. No behavior change to existing modules; `supply_planner` gains
only whatever thin hook is needed to release a multi-line vendor PO.

## Frontend

New `supplier` page in `index.html` + render functions in `app.js`, existing
design language, dialog and toast components. Sidebar entry "Supplier Desk"
with case-count badge. Page layout:

1. Hero with scan summary + "Scan supplier network" button.
2. Radar: situation cards grouped by supplier.
3. Case review: split view with evidence panel and editable draft; approve
   button disabled while amber fields remain unconfirmed.
4. Outbox tab: dispatched/created items, document view, undo where supported.

## Governance

Approval-only, mirroring the pilot policy: nothing dispatches without a named
actor's approval. Value is context, never authority. All transitions logged to
ZLOG; PO writes keep before-images and undo; outbox documents are immutable
once sent (undo of a PO marks the case `undone` but keeps the record).

## Testing

Pytest additions in existing style (`tests/test_supplier_desk.py`):

- Detection: each seeded scenario yields the expected case type and severity.
- Confidence: thin vendor history / MOQ rounding / multi-receipt claims mark
  the right fields low-confidence.
- Approval gate: approving with an unconfirmed low-confidence field is a 400.
- Approve with edits: edited values land in the created document.
- PO path: governed release, before-image, undo, verify.
- Outbox: non-PO approvals create outbox entries and ZLOG events; scan keeps
  decided cases.
