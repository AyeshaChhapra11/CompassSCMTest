# Compass — SAP MRP Exception Agent

A self-contained demo of an **inventory agent for SAP MRP/PP**: a synthetic SAP dataset
(real table structures, seeded root causes), an agent that diagnoses MD06 exceptions to
root cause by tracing the pegging chain, a human-in-the-loop approval queue with
simulated BAPI execution and undo, and a chat-plus-workspace control-tower UI with live
SSE narration.

## Quickstart

Requires Python 3.11+ with `fastapi`, `uvicorn` (and `pytest` for tests). No other
dependencies; storage is SQLite via the standard library.

```powershell
python -m backend.generate_dataset   # build data/compass_mrp.db (optional; server auto-creates)
python -m backend.server             # serve http://127.0.0.1:8730
python -m pytest tests               # 17 tests: engine + agent + HITL lifecycle
```

Open http://127.0.0.1:8730, press **Run scan**, and watch the agent narrate:
*scanning exceptions… grouped 48 exceptions into 8 root causes… 6 need you.*

## What's inside

| Layer | File | Role |
|---|---|---|
| Schema | `backend/sap_schema.py` | DDL for MARA, MAKT, MARC (full MRP view), MARD, MBEW, MAST/STKO/STPO, PLAF, EBAN, EKKO/EKPO/EKET, **EKBE**, AFKO/AFPO, RESB, VBAK/VBAP/VBEP, KNA1/LFA1, MDKP/MDTB, T458A + agent Z-tables |
| Data | `backend/generate_dataset.py` | ~40 materials, 2 plants, 3 fictional OEMs, 5 vendors, BOM explosion, deterministic (seed 42), dates relative to today |
| Engine | `backend/mrp_engine.py` | net-requirements run, FIFO pegging, MD06 exceptions (05/06/07/10/15/20/40/96), writes MDKP/MDTB |
| Agent | `backend/agent.py` | diagnosis heuristics, cause grouping, pegging trace to revenue, impact ranking, simulated BAPIs, verify, undo |
| API | `backend/server.py` | FastAPI REST + SSE stream, serves the UI |
| UI | `frontend/` | vanilla JS chat + workspace in the Compass design language (light canvas, Satoshi, #E85A30 accent); buyer-friendly wording everywhere with SAP codes as secondary detail; live status pill, streaming reasoning, stock-projection (MD04) drill-down, raw-SAP data browser |

## Seeded root causes

| Cause | Materials | Signal | Recommended action |
|---|---|---|---|
| Late supplier POs (vendor V003 Kripa Polymers) | RM-RESIN-PA66, RM-TAPE-PVC, RM-GROMMET | exc 10, EKET after pegged need dates | Expedite PO (BAPI_PO_CHANGE) |
| Lead times contradict EKBE receipt history | RM-WIRE-15/25, RM-SENS-TEMP, RM-BRKT-STL | exc 07; PLIFZ=7 vs EKBE median ~24 days | Fix PLIFZ + chase POs |
| Stock sits at plant 1100 / blocked (SPEME) | RM-CONN-24P | exc 10 + HIGH line-stoppage | Create STO (BSART=UB) |
| Stale safety stocks (phantom shortages) | RM-TERM-BR, RM-FUSE-10A, SA-RELAY-01 | exc 96 clusters + surplus supply (20) | Right-size EISBE + cancel surplus |
| Overdue planned orders never converted | RM-CLIP-NYL, RM-SLEEVE-6 | exc 05/06 | Convert to PR (**auto-executes** — low risk, below ₹50,000 threshold) |

## Human in the loop

- Auto-execution is gated three ways: enabled flag, action type allowlist
  (default: `convert_planned_to_pr` only) and a value threshold (default ₹50,000 —
  editable in the UI header or via chat `threshold 75000`).
- Everything else lands in the **Approval queue**: approve, **edit quantities/dates**
  before approval, or reject (reason required).
- Every action stores per-table before-images (`ZACTION.BEFORE_IMAGE`) — **Undo**
  restores them exactly. Full audit trail in `ZLOG`.
- **Verified** badge = the MRP engine re-ran on the mutated tables and the claimed
  exception signatures are gone. A failed re-check shows *Check failed* instead.

## Documented simplifications

- The MRP run doesn't create supply proposals and doesn't re-explode BOMs
  (dependent demand comes from RESB seeded by the generator / mutated by actions).
- MDTB carries the exception number in an explicit `AUSNR` column (real SAP derives
  it via MDEZ/T458A); columns per table are the commonly used subset, not all ~200.
- STO models only the receiving side at plant 1000.
- Exception 40 is used as "no coverage within the horizon".

`docs/superpowers/specs/` holds the design doc.
