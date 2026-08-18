# Inventory Management agent — AI intelligence layer (design)

Date: 2026-08-17 · Status: approved by user (feature selection via menu)

## Goal

Add four AI capabilities to the Inventory Management agent (control tower).
This is a demo codebase: every number is computed locally and deterministically
from the synthetic SAP dataset (no LLM calls), but the **user experience must
read as live AI** — staged reasoning, streaming text, confidence, evidence.
Enterprise-friendly: on-prem computation, explainable outputs, governed writes
with approval + undo, deterministic and reproducible.

## Selected features

1. **Probabilistic line-stop risk** — Monte Carlo simulation (seeded, N=250)
   of each material's 60-day plan. Receipt dates jitter by the supplier's
   actual lead-time deviations (EKBE history); demand events jitter by a
   coefficient of variation from demand-size variability. Output per material:
   % chance of a stock-out, P10/P50/P90 first run-out dates, risk band,
   drivers, confidence (receipt sample size), risk score = probability ×
   revenue blocked.
2. **AI safety-stock optimizer** — service-level safety stock per material:
   `SS = z · sqrt(L̄·σ_d² + d̄²·σ_LT²)`, z by ABC class (A 99%, B 95%, C 90%).
   Diff vs maintained EISBE → cash releasable or risk gap. "Queue governed
   update" creates a ZCAUSE + ZACTION (`fix_safety_stock`, pending approval)
   that flows through the existing approve/execute/undo machinery.
3. **AI-review streaming briefs** — the scan SSE stream already emits
   status/narration/card/reasoning events but the frontend discards them.
   Build a live review overlay: phase chips, narration feed, cause cards,
   typewriter reasoning, and a closing "morning network brief" (new `brief`
   SSE event composed server-side from live numbers).
4. **What-if simulator** — scenario engine: supplier slip (all or one vendor,
   0–14 days), demand ±%, safety stock ±%. Perturbs EKET/VBEP/RESB/MARC inside
   an open transaction, re-runs MRP in memory (persist=False), summarizes,
   then rolls back — same pattern as the existing action preview. Returns
   baseline vs scenario tiles + per-material status changes.

## Architecture

- **New module `backend/inventory_ai.py`** — all three computations
  (`stockout_risk`, `safety_recommendations` + `queue_safety_action`,
  `what_if`). Anchored to MAX(MDKP.DSDAT) so results are deterministic per
  dataset. Seeded `random.Random(f"{matnr}:{as_of}")` per material.
- **server.py** — endpoints `GET /api/inventory/risk`,
  `GET /api/inventory/safety`, `POST /api/inventory/safety/{matnr}/queue`,
  `POST /api/inventory/whatif`; scan stream gains a `brief` event.
- **Frontend** — new section 04 "AI risk lab" on the inventory page with
  subtabs (Line-stop risk / Safety-stock optimizer / What-if simulator), each
  revealed behind a staged "AI computing…" loader; full-screen AI review
  overlay consuming the SSE stream (EventSource) with typewriter text.
- **Tests** — `tests/test_inventory_ai.py`: determinism, probability bounds,
  risk ordering vs known statuses, safety-stock math, what-if rollback
  leaves the DB untouched, governed queue creates a pending action.

## Error handling

- Materials without demand → excluded from risk (nothing to starve).
- No receipt history → default small lead-time jitter, confidence LOW.
- What-if always rolls back in `finally`; endpoint validates parameter ranges.

## Addendum (same day) — AI inside the Projection explorer + whole-board check

Second selection round, all approved:

5. **Compass read per row** — `inventory_ai.row_insight(row)` composes a
   one-line diagnosis + evidence facts for every inventory row (merged into
   `_inventory` output as `ai_read` / `ai_why`). Frontend: a ✦ toggle column
   on all explorer tabs expands a typewriter read row with evidence chips.
6. **Line-stop odds in the Run-out tab** — reuses the Monte Carlo cache
   (shared `ensureRiskData()`); rows re-sorted by probability × revenue.
7. **AI buffer verdict in the Coverage tab** — reuses the optimizer cache
   (`ensureSafetyData()`); verdict chip + AI target linking to the lab.
8. **AI disposition in the Overstock tab** — cheapest-correction call per
   row (trim / move / pause / work down / markdown / write-off), composed
   client-side from the open recommendations and slow-dead classifications.
9. **Whole-board AI check** — `GET /api/inventory/verdict` →
   `inventory_ai.network_verdict`: 0–100 score, four subscores (reliability,
   exposure, discipline, capital), narrative, top-3 actions. Rendered as a
   panel above the explorer with staged reveal + typewriter verdict.

## Out of scope

Real LLM calls (user will wire later), anomaly detection, forecast fusion,
decision-learning loop.
