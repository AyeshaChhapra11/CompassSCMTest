# Compass — SAP MRP Exception Agent (Design)

Date: 2026-08-06
Status: Approved-by-spec (built from the user's detailed request in an autonomous session; the
request itself served as the requirements document).

## Purpose

A demo-grade but structurally faithful "inventory agent" for SAP MRP/PP:

1. A **synthetic SAP dataset** in SQLite, modeled on real SAP table structures (standard column
   names, small row counts) with deliberately seeded root causes.
2. An **agent** that scans MRP exceptions (MD04/MD06 style), traces pegging chains to root cause,
   groups exceptions per cause, ranks by business impact, and proposes one MRP action each.
3. **Human-in-the-loop**: low-risk actions below a configurable value threshold auto-execute via
   simulated BAPI calls that mutate the synthetic tables; everything else goes to an approval
   queue (approve / edit qty & dates / reject with reason). Every action is logged with a
   before-image and is reversible.
4. **Agentic UI**: chat + workspace layout, real-time SSE narration, streamed per-card reasoning,
   live status chips (Monitoring / Diagnosing / Awaiting approval / Executing / Verified), and a
   post-MRP-run verification badge (re-runs the MRP logic on mutated tables to confirm the
   exception cleared).

## Architecture

```
backend/
  db.py                sqlite helpers (row dicts, snapshots)
  sap_schema.py        DDL for all SAP tables + reference texts (T458A, DELKZ)
  generate_dataset.py  deterministic synthetic data with seeded root causes (seed=42)
  mrp_engine.py        simplified net-requirements MRP: FIFO pegging, exceptions, MDKP/MDTB
  agent.py             diagnosis, cause grouping, impact ranking, simulated BAPIs, verify, undo
  server.py            FastAPI: REST + SSE stream, serves frontend/
frontend/              index.html / app.js / styles.css (no build step)
tests/                 pytest suites for engine + agent
data/compass_mrp.db    generated artifact (not committed)
```

- **Storage**: single SQLite DB. SAP DATS dates stored as `YYYYMMDD` strings.
- **Streaming**: `POST /api/agent/scan` returns `text/event-stream`; events are
  `narration`, `status`, `card`, `reasoning`, `queue`, `kpi`, `done`.
- **State**: all agent state (causes, actions, config, log) lives in `Z*` tables in the same DB,
  so a restart loses nothing and "reversible" means restoring row images.

## Dataset

~40 materials across two plants (1000 Pune mfg, 1100 Chakan DC): 8 FERT finished harness/ECU
assemblies sold to 3 fictional OEMs (Ashva Motors, Bharat AutoWorks, Meridian EV), ~12 HALB
subassemblies, ~20 ROH purchased parts from 5 vendors. Tables: MARA, MAKT, MARC (full MRP view:
DISMM, DISPO, DISLS, EISBE, MINBE, PLIFZ, WEBAZ, BESKZ, SOBSL, STRGR, MTVFP, …), MARD, MBEW,
MAST/STKO/STPO, PLAF, EBAN, EKKO/EKPO/EKET, EKBE (receipt history), AFKO/AFPO, RESB,
VBAK/VBAP/VBEP, KNA1, LFA1, MDKP/MDTB, T458A texts.

Seeded root causes:

- **RC1 Late supplier POs** — vendor V003 (Kripa Polymers) POs with EKET dates 1–3 weeks after
  requirement dates → reschedule-in (10) / shortage (40) cascading to OEM sales orders.
- **RC2 Stale safety stocks** — two materials with legacy EISBE ~10× demand (excess, 20/25),
  one with EISBE far below demand (recurring 96).
- **RC3 Lead-time contradiction** — PLIFZ=7 on four materials whose EKBE receipt history shows
  ~24-day actual lead times → chronic past-due receipts (07/10). Agent proves it from EKBE.
- **RC4 Blocked/misplaced stock** — shortage at 1000 while stock sits in SPEME or at plant 1100
  → STO recommendation.
- **RC5 Overdue planned orders** — PLAF for purchased parts with start dates in the past (05/06)
  but need dates still ahead → low-risk "convert to PR" auto-action.

## MRP engine (documented simplifications)

Per material/plant: opening stock (MARD unrestricted) + receipts (EKET open qty, PLAF, AFPO open,
EBAN) vs demands (VBEP confirmed for FG, open RESB for components) with EISBE as floor. Greedy
FIFO pegging of receipts to demands produces both the exception messages (05/06/07/10/15/20/25/
40/96 with rescheduling dates) and the pegging edges the agent reuses. Writes MDKP/MDTB
(exception number kept in an explicit AUSNR column — a documented deviation from the packed real
structure). The run does not create supply proposals; agent actions create them.

## Agent

Diagnosis heuristics per exception, in order: late PO, EKBE-vs-PLIFZ mismatch, stale safety stock
(EISBE vs 60-day demand), blocked/other-plant stock, overdue planned order, generic. Pegging:
component → RESB → AFKO/AFPO or PLAF parent (KDAUF where MTO) → FG → VBAP/VBEP → OEM. Impact =
revenue at risk (₹, qty-proportional NETWR within horizon) + line-stoppage risk (production order
start ≤7 days without coverage) + days late; causes ranked by score. One recommended action per
cause with trade-offs: expedite PO (BAPI_PO_CHANGE), convert planned order → PR
(BAPI_PLANNEDORDER_CONVERT), create STO (BAPI_PO_CREATE1, BSART=UB), fix parameter
(BAPI_MATERIAL_SAVEDATA). Action value = qty × MBEW price; auto-execute iff enabled ∧ type in
allowed list ∧ value ≤ threshold (default ₹50,000), else queue. Execute captures per-table
before-images (undo restores them); verification re-runs the engine for the material and checks
the original exception signature cleared → Verified badge.

## Testing

pytest: dataset integrity (referential spot checks), engine produces each seeded exception class
on the known materials, diagnosis attributes the seeded causes correctly, grouping/dedup, value
thresholds route auto vs queue, execute→verify clears, undo restores, reject requires reason.
