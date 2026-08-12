# Supplier Desk Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A fourth Compass agent ("Supplier Desk") that detects supplier-facing situations, drafts the outbound document (PO / escalation / debit note / scorecard) with per-field confidence, and dispatches only on explicit buyer approval.

**Architecture:** New `backend/supplier_desk.py` module + `ZSDCASE` Z-table, following the `supply_planner`/`ZSPLAN` governed pattern (before-images, undo, ZLOG audit). Detection reuses `mrp_engine.run_mrp` and `supply_planner.choose_vendor`/`vendor_stats`. Frontend adds a `supplier` route reusing the rebalance page's list+panel layout. Approval is blocked while any `confidence: "review"` draft field is unconfirmed.

**Tech Stack:** Python 3.12 (`py -3.12`), FastAPI, SQLite, vanilla JS frontend, pytest.

Spec: `docs/superpowers/specs/2026-08-12-supplier-desk-design.md`.
Deviation from spec noted here: persisted case statuses are `detected|approved|rejected|undone` — `in_review` is a UI-only state, not persisted.

---

### Task 1: ZSDCASE schema + seeded rejected receipts

**Files:**
- Modify: `backend/sap_schema.py` (TABLES dict, after ZSPLAN)
- Modify: `backend/generate_dataset.py:621-660` (receipt-history loop)
- Test: `tests/test_supplier_desk.py` (new)

- [ ] **Step 1: Write failing tests**

```python
"""Supplier Desk: outbound supplier actions with per-field confidence."""
import json

from backend import db, supplier_desk


def scen_map(conn) -> dict:
    r = db.one(conn, "SELECT VALUE FROM ZCONFIG WHERE PARAM='seeded_scenarios'")
    return json.loads(r["VALUE"])


def by_scen(conn, name: str) -> str:
    return next(m for m, f in scen_map(conn).items() if f["scen"] == name)


def test_seeded_rejected_receipts(readonly_conn):
    matnr = by_scen(readonly_conn, "quality_hold")
    rows = db.rows(readonly_conn,
                   "SELECT * FROM EKBE WHERE MATNR=? AND BWART='122'", (matnr,))
    assert len(rows) == 2
    assert all(r["SHKZG"] == "H" and r["BEWTP"] == "Q" for r in rows)
    # returns must not pollute the OTD/lead-time stats (they filter BEWTP='E')
    from backend import supply_planner
    stats = supply_planner.vendor_stats(readonly_conn, matnr)
    assert sum(s["n"] for s in stats.values()) == 5
```

- [ ] **Step 2: Run to verify failure** — `py -3.12 -m pytest tests/test_supplier_desk.py -v` → FAIL (no 122 rows; supplier_desk import fails — create an empty `backend/supplier_desk.py` stub if needed).

- [ ] **Step 3: Add ZSDCASE to `sap_schema.TABLES`** (after ZSPLAN):

```python
    "ZSDCASE": """CREATE TABLE ZSDCASE (
        CASE_ID TEXT PRIMARY KEY,
        CTYPE TEXT,                   -- create_po|escalation|quality_claim|scorecard
        LIFNR TEXT, MATERIALS TEXT,   -- JSON list of matnrs
        TITLE TEXT, SEVERITY TEXT,    -- P1|P2|P3
        EVIDENCE TEXT,                -- JSON, rendered client-side
        DRAFT TEXT,                   -- JSON; fields {value, confidence, note, confirmed}
        STATUS TEXT,                  -- detected|approved|rejected|undone
        DOC TEXT, BEFORE_IMAGE TEXT, VERIFIED TEXT, VERIFY_NOTE TEXT,
        REJECT_REASON TEXT, ACTOR TEXT, CREATED_AT TEXT, UPDATED_AT TEXT
    )""",
```

- [ ] **Step 4: Seed 122 returns in `generate_dataset.py`** — inside the receipt-history loop, directly after the existing EKBE 101 insert:

```python
            if scen == "quality_hold" and j >= 3:
                # a slice of the two most recent receipts failed incoming
                # inspection and went back to the vendor (mvmt 122). BEWTP 'Q'
                # keeps these rows out of lead-time/OTD stats (BEWTP='E').
                ret_qty = round(qty * 0.3)
                db.insert(conn, "EKBE", {"EBELN": ebeln, "EBELP": "00010",
                                         "ZEKKN": "00", "VGABE": "1",
                                         "GJAHR": str(today.year),
                                         "BELNR": f"49000{ebeln[-4:]}",
                                         "BUZEI": "0001", "BEWTP": "Q",
                                         "BWART": "122", "BUDAT": d(budat_off + 2),
                                         "MENGE": ret_qty,
                                         "DMBTR": round(ret_qty * price, 2),
                                         "SHKZG": "H", "MATNR": matnr,
                                         "WERKS": PLANT})
```

- [ ] **Step 5: Run tests** → PASS. **Step 6: Commit** `feat: ZSDCASE table + seeded rejected receipts for quality claims`.

---

### Task 2: supplier_desk detection — scan() and state()

**Files:**
- Create: `backend/supplier_desk.py`
- Test: `tests/test_supplier_desk.py`

- [ ] **Step 1: Write failing tests**

```python
def test_scan_detects_all_four_types(fresh_conn):
    counts = supplier_desk.scan(fresh_conn)
    st = supplier_desk.state(fresh_conn)
    types = {c["ctype"] for c in st["cases"]}
    assert types == {"create_po", "escalation", "quality_claim", "scorecard"}
    assert counts["create_po"] >= 1 and counts["escalation"] >= 1


def test_po_case_marks_moq_qty_for_review(fresh_conn):
    supplier_desk.scan(fresh_conn)
    moq_mat = by_scen(fresh_conn, "moq")
    case = next(c for c in supplier_desk.state(fresh_conn)["cases"]
                if c["ctype"] == "create_po" and moq_mat in c["materials"])
    line = next(l for l in case["draft"]["lines"] if l["matnr"] == moq_mat)
    assert line["qty"]["confidence"] == "review"
    assert "minimum" in line["qty"]["note"].lower()


def test_escalation_case_has_past_due_and_review_dates(fresh_conn):
    supplier_desk.scan(fresh_conn)
    esc = [c for c in supplier_desk.state(fresh_conn)["cases"]
           if c["ctype"] == "escalation"]
    assert esc
    case = esc[0]
    assert case["evidence"]["past_due"]
    assert all(l["days_late"] > 0 for l in case["evidence"]["past_due"])
    assert all(d["new_date"]["confidence"] == "review"
               for d in case["draft"]["requested_dates"])


def test_quality_claim_references_returns(fresh_conn):
    supplier_desk.scan(fresh_conn)
    matnr = by_scen(fresh_conn, "quality_hold")
    case = next(c for c in supplier_desk.state(fresh_conn)["cases"]
                if c["ctype"] == "quality_claim" and matnr in c["materials"])
    assert len(case["evidence"]["returns"]) == 2
    assert case["evidence"]["blocked_qty"] > 0
    assert case["draft"]["claim_amount"]["confidence"] == "review"


def test_scorecard_metrics_and_subjective_review(fresh_conn):
    supplier_desk.scan(fresh_conn)
    cards = [c for c in supplier_desk.state(fresh_conn)["cases"]
             if c["ctype"] == "scorecard"]
    assert 1 <= len(cards) <= 4
    card = cards[0]
    assert 0.0 <= card["evidence"]["otd"] <= 1.0
    assert card["evidence"]["ppm"] >= 0
    assert card["draft"]["responsiveness"]["confidence"] == "review"
    assert card["draft"]["collaboration"]["confidence"] == "review"
```

- [ ] **Step 2: Run to verify failure.**

- [ ] **Step 3: Implement `backend/supplier_desk.py`** (detection half):

```python
"""The Supplier Desk agent: outbound documents addressed to suppliers.

Detects supplier-facing situations (uncovered shortages, past-due deliveries,
rejected receipts, review-period performance), drafts the outbound document —
purchase order, delivery escalation, debit note, scorecard — with per-field
confidence, and dispatches nothing without an explicit, named approval.
Governed like the other agents: before-images, undo for ERP writes, ZLOG.
"""
from __future__ import annotations

import json
import math
import sqlite3
from datetime import date, timedelta

from . import agent, db, mrp_engine, supply_planner

PLANT = agent.PLANT
SCORECARD_DAYS = 150      # review period for supplier scorecards
SCORECARD_TOP_N = 4       # scorecards proposed for the top-spend vendors only
MIN_HISTORY = 3           # receipts below this => vendor pick needs review


def ensure_table(conn: sqlite3.Connection) -> None:
    from .sap_schema import TABLES
    conn.execute(TABLES["ZSDCASE"].replace("CREATE TABLE ZSDCASE",
                                           "CREATE TABLE IF NOT EXISTS ZSDCASE"))
    conn.commit()


def field(value, confidence: str = "high", note: str = "") -> dict:
    f = {"value": value, "confidence": confidence, "note": note}
    if confidence == "review":
        f["confirmed"] = False
    return f


# --------------------------------------------------------------- detection

def _po_cases(conn, today: date) -> list[dict]:
    """Uncovered shortages the network cannot transfer away -> one multi-line
    PO draft per vendor (the buyer's 'gets all info and creates the PO')."""
    results = mrp_engine.run_mrp(conn, today=today, persist=False)
    by_vendor: dict[str, list[dict]] = {}
    for (matnr, werks), res in sorted(results.items()):
        if werks != PLANT:
            continue
        marc = db.one(conn, "SELECT * FROM MARC WHERE MATNR=? AND WERKS=?",
                      (matnr, werks)) or {}
        if marc.get("BESKZ") != "F":
            continue
        weekly = res["weekly_demand"]
        eisbe = marc.get("EISBE") or 0
        stale = weekly > 0 and eisbe > 2.5 * weekly
        target = (eisbe if eisbe > 0 and not stale
                  else round(supply_planner.DOC_DEM_DAYS * (weekly / 7 if weekly else 0), 1))
        walk = supply_planner._phys_walk(res) or [(db.dats(today), res["stock"])]
        min_bal = min(b for _, b in walk)
        breach = next(((dt, b) for dt, b in walk if b < target or b < 0), None)
        if not breach:
            continue
        shortfall = max(target - min_bal, -min_bal)
        qty = math.ceil(shortfall / supply_planner.LOT_ROUND) * supply_planner.LOT_ROUND
        other = db.one(conn, """SELECT WERKS, SUM(LABST) AS L FROM MARD
            WHERE MATNR=? AND WERKS != ? GROUP BY WERKS
            HAVING SUM(LABST) > 0 ORDER BY SUM(LABST) DESC""", (matnr, PLANT))
        if other and other["L"] >= qty:
            continue    # a transfer covers it fully — the rebalance agent's job
        qty_note, qty_conf = "", "high"
        bstmi, bstrf = marc.get("BSTMI") or 0, marc.get("BSTRF") or 1
        if bstmi and qty < bstmi:
            qty_note = (f"Supplier minimum order is {bstmi:,.0f}; topped up from "
                        f"the {qty:,.0f} actually needed.")
            qty, qty_conf = float(bstmi), "review"
        if bstrf > 1 and qty % bstrf:
            qty = math.ceil(qty / bstrf) * bstrf
            qty_conf = "review"
            qty_note = qty_note or f"Rounded up to the supplier pack size of {bstrf:,.0f}."
        lifnr, lt, lt_note = supply_planner.choose_vendor(conn, matnr,
                                                          marc.get("PLIFZ") or 0)
        if not lifnr:
            continue
        stats = supply_planner.vendor_stats(conn, matnr).get(lifnr)
        price = agent.price_of(conn, matnr, PLANT)
        need_by = breach[0]
        eindt = db.dats(max(today + timedelta(days=int(lt)), db.from_dats(need_by)))
        by_vendor.setdefault(lifnr, []).append({
            "matnr": matnr, "mat_name": agent.maktx(conn, matnr),
            "meins": (db.one(conn, "SELECT MEINS FROM MARA WHERE MATNR=?",
                             (matnr,)) or {}).get("MEINS", ""),
            "qty": field(float(qty), qty_conf, qty_note),
            "unit_price": price, "need_by": need_by, "eindt": eindt,
            "target_qty": target, "min_bal": round(min_bal, 1),
            "leadtime_days": lt, "value_inr": round(qty * price, 2),
            "vendor_thin": not stats or stats["n"] < MIN_HISTORY,
            "vendor_note": lt_note,
            "stats": ({"n": stats["n"], "otd": round(stats["rate"], 2),
                       "median_days": stats["median"]} if stats else None),
        })
    cases = []
    for lifnr, lines in by_vendor.items():
        thin = any(l.pop("vendor_thin") for l in lines)
        v_note = next((l["vendor_note"] for l in lines if l["vendor_note"]), "")
        for l in lines:
            l.pop("vendor_note", None)
        days_min = min((db.from_dats(l["need_by"]) - today).days for l in lines)
        name = agent.vendor_name(conn, lifnr)
        cases.append({
            "CTYPE": "create_po", "LIFNR": lifnr,
            "MATERIALS": [l["matnr"] for l in lines],
            "TITLE": f"Create purchase order · {len(lines)} line(s) · {name}",
            "SEVERITY": "P1" if days_min <= 7 else "P2",
            "EVIDENCE": {"situations": [
                {"matnr": l["matnr"], "mat_name": l["mat_name"],
                 "min_bal": l["min_bal"], "target": l["target_qty"],
                 "need_by": l["need_by"]} for l in lines],
                "vendor_history": lines[0]["stats"]},
            "DRAFT": {
                "vendor": field(lifnr, "review" if thin else "high",
                                v_note or ("Fewer than "
                                           f"{MIN_HISTORY} receipts on record for this "
                                           "vendor — confirm the sourcing call."
                                           if thin else "")),
                "payment_terms": field("N030"),
                "lines": lines,
                "total_value": round(sum(l["value_inr"] for l in lines), 2)},
        })
    return cases


def _escalation_cases(conn, today: date) -> list[dict]:
    """Past-due PO lines + lead-time drift, one recovery case per vendor
    (merges the expedite packet and capacity-reconciliation use cases)."""
    rows = db.rows(conn, """
        SELECT k.LIFNR, e.EBELN, e.EBELP, e.EINDT, e.MENGE, e.WEMNG,
               p.MATNR, p.NETPR
        FROM EKET e
        JOIN EKPO p ON p.EBELN = e.EBELN AND p.EBELP = e.EBELP
        JOIN EKKO k ON k.EBELN = e.EBELN
        WHERE e.EINDT < ? AND e.WEMNG < e.MENGE AND p.LOEKZ = ''
              AND p.ELIKZ = '' AND k.LIFNR != ''""", (db.dats(today),))
    by_vendor: dict[str, list[dict]] = {}
    for r in rows:
        open_qty = r["MENGE"] - r["WEMNG"]
        by_vendor.setdefault(r["LIFNR"], []).append({
            "ebeln": r["EBELN"], "ebelp": r["EBELP"], "matnr": r["MATNR"],
            "mat_name": agent.maktx(conn, r["MATNR"]), "eindt": r["EINDT"],
            "days_late": (today - db.from_dats(r["EINDT"])).days,
            "open_qty": open_qty,
            "value_inr": round(open_qty * (r["NETPR"] or 0), 2)})
    cases = []
    for lifnr, lines in by_vendor.items():
        drift = []
        for m in {l["matnr"] for l in lines}:
            st = agent.ekbe_leadtime_stats(conn, m)
            plifz = (db.one(conn, "SELECT PLIFZ FROM MARC WHERE MATNR=? AND WERKS=?",
                            (m, PLANT)) or {}).get("PLIFZ") or 0
            if st.get("n") and plifz and st["median"] > 1.5 * plifz:
                drift.append({"matnr": m, "mat_name": agent.maktx(conn, m),
                              "plifz": plifz, "actual": st["median"]})
        total = round(sum(l["value_inr"] for l in lines), 2)
        worst = max(l["days_late"] for l in lines)
        name = agent.vendor_name(conn, lifnr)
        cases.append({
            "CTYPE": "escalation", "LIFNR": lifnr,
            "MATERIALS": sorted({l["matnr"] for l in lines}),
            "TITLE": f"Delivery recovery · {len(lines)} past-due line(s) · {name}",
            "SEVERITY": "P1" if total > 1e6 or worst > 14 else "P2",
            "EVIDENCE": {"past_due": lines, "drift": drift, "total_value": total},
            "DRAFT": {
                "to": field(f"{name} — supply program office"),
                "subject": field(f"Delivery recovery required: {len(lines)} "
                                 f"past-due line(s), ₹{total:,.0f} open value"),
                "message": field(
                    f"{worst} days past the confirmed date on the worst line. "
                    "The attached evidence pack lists every open line, the "
                    "vehicle programs it feeds, and the recovery dates we need "
                    "confirmed within 48 hours."),
                "requested_dates": [
                    {"ebeln": l["ebeln"], "ebelp": l["ebelp"],
                     "matnr": l["matnr"],
                     "new_date": field(db.dats(today + timedelta(days=7)),
                                       "review",
                                       "Requested recovery date is the buyer's "
                                       "judgment call.")} for l in lines]},
        })
    return cases


def _quality_cases(conn, today: date) -> list[dict]:
    """Blocked stock traced to a vendor's receipts -> debit-note draft."""
    cases = []
    rows = db.rows(conn, """SELECT MATNR, SUM(SPEME) AS BLOCKED FROM MARD
        WHERE WERKS=? GROUP BY MATNR HAVING SUM(SPEME) > 0""", (PLANT,))
    for r in rows:
        matnr = r["MATNR"]
        last_gr = db.one(conn, """
            SELECT k.LIFNR FROM EKBE b JOIN EKKO k ON k.EBELN=b.EBELN
            WHERE b.MATNR=? AND b.BWART='101' AND k.LIFNR != ''
            ORDER BY b.BUDAT DESC LIMIT 1""", (matnr,))
        if not last_gr:
            continue
        lifnr = last_gr["LIFNR"]
        grs = db.rows(conn, """SELECT BELNR, BUDAT, MENGE FROM EKBE
            WHERE MATNR=? AND BWART='101' ORDER BY BUDAT DESC LIMIT 3""", (matnr,))
        returns = db.rows(conn, """SELECT BELNR, BUDAT, MENGE FROM EKBE
            WHERE MATNR=? AND BWART='122' ORDER BY BUDAT DESC""", (matnr,))
        price = agent.price_of(conn, matnr, PLANT)
        claim_qty = r["BLOCKED"] + sum(x["MENGE"] for x in returns)
        multi = (len(returns) + (1 if r["BLOCKED"] else 0)) > 1
        name = agent.vendor_name(conn, lifnr)
        mat_name = agent.maktx(conn, matnr)
        cases.append({
            "CTYPE": "quality_claim", "LIFNR": lifnr, "MATERIALS": [matnr],
            "TITLE": f"Debit note · rejected {mat_name} · {name}",
            "SEVERITY": "P2",
            "EVIDENCE": {"blocked_qty": r["BLOCKED"], "gr_refs": grs,
                         "returns": returns, "unit_price": price},
            "DRAFT": {
                "reason": field("Failed incoming inspection — material blocked "
                                "in quality stock and partially returned."),
                "claim_qty": field(claim_qty),
                "claim_amount": field(
                    round(claim_qty * price, 2),
                    "review" if multi else "high",
                    "The rejection spans multiple receipts — confirm the "
                    "amount before it becomes a financial claim." if multi else ""),
                "eight_d_due": field(db.dats(today + timedelta(days=14)))},
        })
    return cases


def _scorecard_cases(conn, today: date) -> list[dict]:
    """Period performance per vendor; subjective ratings always need review."""
    since = db.dats(today - timedelta(days=SCORECARD_DAYS))
    rows = db.rows(conn, """
        SELECT k.LIFNR,
               SUM(CASE WHEN b.BWART='101' THEN 1 ELSE 0 END) AS N,
               SUM(CASE WHEN b.BWART='101' AND b.BUDAT <= e.EINDT
                        THEN 1 ELSE 0 END) AS ONTIME,
               SUM(CASE WHEN b.BWART='101' THEN b.MENGE ELSE 0 END) AS RECV,
               SUM(CASE WHEN b.BWART='122' THEN b.MENGE ELSE 0 END) AS REJ,
               SUM(CASE WHEN b.BWART='101' THEN b.DMBTR ELSE 0 END) AS SPEND
        FROM EKBE b
        JOIN EKKO k ON k.EBELN = b.EBELN
        JOIN EKET e ON e.EBELN = b.EBELN AND e.EBELP = b.EBELP
        WHERE b.BUDAT >= ? AND k.LIFNR != ''
        GROUP BY k.LIFNR HAVING N >= ?
        ORDER BY SPEND DESC LIMIT ?""", (since, MIN_HISTORY, SCORECARD_TOP_N))
    cases = []
    for r in rows:
        otd = r["ONTIME"] / r["N"] if r["N"] else 0.0
        ppm = round(1e6 * (r["REJ"] or 0) / r["RECV"]) if r["RECV"] else 0
        grade = ("A" if otd >= 0.9 and ppm < 1000 else
                 "B" if otd >= 0.75 else "C" if otd >= 0.5 else "D")
        name = agent.vendor_name(conn, r["LIFNR"])
        cases.append({
            "CTYPE": "scorecard", "LIFNR": r["LIFNR"], "MATERIALS": [],
            "TITLE": f"Supplier scorecard · last {SCORECARD_DAYS} days · {name}",
            "SEVERITY": "P3",
            "EVIDENCE": {"receipts": r["N"], "otd": round(otd, 2), "ppm": ppm,
                         "spend": round(r["SPEND"] or 0, 2),
                         "period_days": SCORECARD_DAYS},
            "DRAFT": {
                "grade": field(grade, "high",
                               f"OTD {otd:.0%}, {ppm:,} PPM over {r['N']} receipts."),
                "responsiveness": field("Meets expectations", "review",
                                        "Subjective rating — buyer judgment."),
                "collaboration": field("Meets expectations", "review",
                                       "Subjective rating — buyer judgment."),
                "summary": field(f"{r['N']} receipts, {otd:.0%} on time, "
                                 f"{ppm:,} PPM, ₹{r['SPEND'] or 0:,.0f} spend.")},
        })
    return cases


def scan(conn: sqlite3.Connection, today: date | None = None) -> dict:
    """Regenerate detected cases; approved/rejected/undone history is kept."""
    today = today or date.today()
    ensure_table(conn)
    conn.execute("DELETE FROM ZSDCASE WHERE STATUS='detected'")
    r = db.one(conn, "SELECT MAX(CAST(SUBSTR(CASE_ID, 3) AS INTEGER)) AS M FROM ZSDCASE")
    next_no = (r["M"] or 0) + 1
    counts: dict[str, int] = {}
    for c in (_po_cases(conn, today) + _escalation_cases(conn, today)
              + _quality_cases(conn, today) + _scorecard_cases(conn, today)):
        counts[c["CTYPE"]] = counts.get(c["CTYPE"], 0) + 1
        db.insert(conn, "ZSDCASE", {
            "CASE_ID": f"SD{next_no:03d}", "CTYPE": c["CTYPE"],
            "LIFNR": c["LIFNR"], "MATERIALS": json.dumps(c["MATERIALS"]),
            "TITLE": c["TITLE"], "SEVERITY": c["SEVERITY"],
            "EVIDENCE": json.dumps(c["EVIDENCE"]), "DRAFT": json.dumps(c["DRAFT"]),
            "STATUS": "detected", "DOC": "", "BEFORE_IMAGE": "", "VERIFIED": "",
            "VERIFY_NOTE": "", "REJECT_REASON": "", "ACTOR": "",
            "CREATED_AT": agent.now_ts(), "UPDATED_AT": agent.now_ts()})
        next_no += 1
    agent.log(conn, "supplier-desk", "scan",
              detail=", ".join(f"{v} {k}" for k, v in sorted(counts.items()))
                     or "no cases")
    conn.commit()
    return counts


# --------------------------------------------------------------- readers

def public_case(conn, rec) -> dict:
    rec = dict(rec)
    return {
        "case_id": rec["CASE_ID"], "ctype": rec["CTYPE"], "lifnr": rec["LIFNR"],
        "lifnr_name": agent.vendor_name(conn, rec["LIFNR"]) if rec["LIFNR"] else "",
        "materials": json.loads(rec["MATERIALS"] or "[]"),
        "title": rec["TITLE"], "severity": rec["SEVERITY"],
        "evidence": json.loads(rec["EVIDENCE"] or "{}"),
        "draft": json.loads(rec["DRAFT"] or "{}"),
        "status": rec["STATUS"], "doc": rec["DOC"], "verified": rec["VERIFIED"],
        "verify_note": rec["VERIFY_NOTE"], "reject_reason": rec["REJECT_REASON"],
        "actor": rec["ACTOR"], "created_at": rec["CREATED_AT"],
        "updated_at": rec["UPDATED_AT"],
        "review_count": len(_review_fields(json.loads(rec["DRAFT"] or "{}"))),
    }


def state(conn) -> dict:
    ensure_table(conn)
    all_cases = [public_case(conn, r) for r in db.rows(
        conn, "SELECT * FROM ZSDCASE ORDER BY SEVERITY, CREATED_AT")]
    cases = [c for c in all_cases if c["status"] == "detected"]
    outbox = [c for c in all_cases if c["status"] in ("approved", "undone")]
    return {
        "cases": cases, "outbox": outbox,
        "history": [c for c in all_cases if c["status"] == "rejected"],
        "kpis": {
            "open_cases": len(cases),
            "p1": sum(1 for c in cases if c["severity"] == "P1"),
            "review_fields": sum(c["review_count"] for c in cases),
            "dispatched": len(outbox),
        },
    }
```

(`_review_fields` is defined in Task 3 — add a stub `def _review_fields(node, path=""): return []` now so state() imports; Task 3 replaces it.)

- [ ] **Step 4: Run tests** → the five Task 2 tests PASS. **Step 5: Commit** `feat: supplier desk situation detection (PO, escalation, claim, scorecard)`.

---

### Task 3: approval gate, dispatch, reject, undo

**Files:**
- Modify: `backend/supplier_desk.py`
- Test: `tests/test_supplier_desk.py`

- [ ] **Step 1: Write failing tests**

```python
import pytest


def confirm_all(node):
    if isinstance(node, dict):
        if node.get("confidence") == "review":
            node["confirmed"] = True
        for v in node.values():
            confirm_all(v)
    elif isinstance(node, list):
        for v in node:
            confirm_all(v)
    return node


def case_of(conn, ctype):
    return next(c for c in supplier_desk.state(conn)["cases"]
                if c["ctype"] == ctype)


def test_approve_blocked_while_review_fields_unconfirmed(fresh_conn):
    supplier_desk.scan(fresh_conn)
    case = case_of(fresh_conn, "scorecard")
    with pytest.raises(ValueError, match="review"):
        supplier_desk.approve(fresh_conn, case["case_id"], "Buyer", case["draft"])


def test_approve_create_po_creates_documents_and_undo_restores(fresh_conn):
    supplier_desk.scan(fresh_conn)
    case = case_of(fresh_conn, "create_po")
    result = supplier_desk.approve(fresh_conn, case["case_id"], "Buyer",
                                   confirm_all(case["draft"]))
    assert result["docs"]
    ebeln = result["docs"][0].split()[-1]
    assert db.one(fresh_conn, "SELECT * FROM EKKO WHERE EBELN=?", (ebeln,))
    after = next(c for c in supplier_desk.state(fresh_conn)["outbox"]
                 if c["case_id"] == case["case_id"])
    assert after["status"] == "approved" and after["verified"]
    supplier_desk.undo(fresh_conn, case["case_id"], "Buyer")
    assert not db.one(fresh_conn, "SELECT * FROM EKKO WHERE EBELN=?", (ebeln,))


def test_approve_escalation_renders_document_into_outbox(fresh_conn):
    supplier_desk.scan(fresh_conn)
    case = case_of(fresh_conn, "escalation")
    result = supplier_desk.approve(fresh_conn, case["case_id"], "Buyer",
                                   confirm_all(case["draft"]))
    assert result["doc"].startswith("OB-")
    sent = next(c for c in supplier_desk.state(fresh_conn)["outbox"]
                if c["case_id"] == case["case_id"])
    assert "past-due" in sent["draft"]["rendered"].lower()
    events = db.rows(fresh_conn,
                     "SELECT * FROM ZLOG WHERE EVENT='dispatch'")
    assert any(case["case_id"] in (e["ACTION_ID"] or "") for e in events)


def test_reject_requires_reason_and_scan_preserves_decisions(fresh_conn):
    supplier_desk.scan(fresh_conn)
    esc = case_of(fresh_conn, "escalation")
    with pytest.raises(ValueError):
        supplier_desk.reject(fresh_conn, esc["case_id"], "Buyer", "  ")
    supplier_desk.reject(fresh_conn, esc["case_id"], "Buyer", "handled by phone")
    sc = case_of(fresh_conn, "scorecard")
    supplier_desk.approve(fresh_conn, sc["case_id"], "Buyer",
                          confirm_all(sc["draft"]))
    supplier_desk.scan(fresh_conn)
    st = supplier_desk.state(fresh_conn)
    assert any(c["case_id"] == esc["case_id"] for c in st["history"])
    assert any(c["case_id"] == sc["case_id"] for c in st["outbox"])


def test_undo_limited_to_po_cases(fresh_conn):
    supplier_desk.scan(fresh_conn)
    case = case_of(fresh_conn, "scorecard")
    supplier_desk.approve(fresh_conn, case["case_id"], "Buyer",
                          confirm_all(case["draft"]))
    with pytest.raises(ValueError):
        supplier_desk.undo(fresh_conn, case["case_id"], "Buyer")
```

- [ ] **Step 2: Run to verify failure.**

- [ ] **Step 3: Implement decision half** (replace the `_review_fields` stub):

```python
# --------------------------------------------------------------- decisions

def _review_fields(node, path: str = "") -> list[str]:
    """Paths of every low-confidence field not yet confirmed by the buyer."""
    out = []
    if isinstance(node, dict):
        if node.get("confidence") == "review" and not node.get("confirmed"):
            out.append(path or "field")
        for k, v in node.items():
            out += _review_fields(v, f"{path}.{k}" if path else k)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            out += _review_fields(v, f"{path}[{i}]")
    return out


def _get_case(conn, case_id: str):
    rec = db.one(conn, "SELECT * FROM ZSDCASE WHERE CASE_ID=?", (case_id,))
    if not rec:
        raise ValueError(f"unknown case {case_id}")
    return rec


def _render(conn, ctype: str, rec, draft: dict) -> str:
    name = agent.vendor_name(conn, rec["LIFNR"]) if rec["LIFNR"] else ""
    ev = json.loads(rec["EVIDENCE"] or "{}")
    if ctype == "escalation":
        lines = "\n".join(
            f"  {l['ebeln']}/{l['ebelp']}  {l['mat_name']}  "
            f"{l['open_qty']:,.0f} open  {l['days_late']}d late  "
            f"→ requested {db.pretty(d['new_date']['value'])}"
            for l, d in zip(ev["past_due"], draft["requested_dates"]))
        return (f"To: {draft['to']['value']}\nSubject: {draft['subject']['value']}\n\n"
                f"{draft['message']['value']}\n\nPast-due lines:\n{lines}\n\n"
                f"Open value: ₹{ev['total_value']:,.0f}\n— Compass, on behalf of "
                "the buying team")
    if ctype == "quality_claim":
        refs = ", ".join(f"{g['BELNR']} ({db.pretty(g['BUDAT'])})"
                         for g in ev["gr_refs"])
        return (f"DEBIT NOTE — {name}\nReason: {draft['reason']['value']}\n"
                f"Quantity: {draft['claim_qty']['value']:,.0f}\n"
                f"Amount: ₹{draft['claim_amount']['value']:,.0f}\n"
                f"GR references: {refs}\n"
                f"8D response due: {db.pretty(draft['eight_d_due']['value'])}")
    if ctype == "scorecard":
        return (f"SUPPLIER SCORECARD — {name} (last {ev['period_days']} days)\n"
                f"Grade: {draft['grade']['value']}\n"
                f"OTD: {ev['otd']:.0%} over {ev['receipts']} receipts · "
                f"{ev['ppm']:,} PPM · spend ₹{ev['spend']:,.0f}\n"
                f"Responsiveness: {draft['responsiveness']['value']}\n"
                f"Collaboration: {draft['collaboration']['value']}\n"
                f"{draft['summary']['value']}")
    return ""


def approve(conn, case_id: str, actor: str, draft: dict | None = None) -> dict:
    rec = _get_case(conn, case_id)
    if rec["STATUS"] != "detected":
        raise ValueError(f"case {case_id} is {rec['STATUS']}")
    draft = draft or json.loads(rec["DRAFT"] or "{}")
    pending = _review_fields(draft)
    if pending:
        raise ValueError("these fields need your review before dispatch: "
                         + ", ".join(pending))
    today = date.today()
    if rec["CTYPE"] == "create_po":
        snaps, docs = [], []
        for line in draft["lines"]:
            op = {"bapi": "BAPI_PO_CREATE1", "op": "create_po",
                  "matnr": line["matnr"], "qty": float(line["qty"]["value"]),
                  "lifnr": draft["vendor"]["value"], "werks": PLANT,
                  "netpr": line["unit_price"], "plifz": line["leadtime_days"],
                  "eindt": line["eindt"]}
            snaps += agent.apply_op(conn, op, today)
            if op.get("ebeln"):
                docs.append(f"PO {op['ebeln']}")
        notes, all_ok = [], True
        for line in draft["lines"]:
            res = mrp_engine.run_mrp(conn, materials=[(line["matnr"], PLANT)],
                                     today=today)[(line["matnr"], PLANT)]
            walk = supply_planner._phys_walk(res)
            min_bal = min((b for _, b in walk), default=res["stock"])
            ok = min_bal >= (line["target_qty"] or 0) - 1e-6
            all_ok = all_ok and ok
            notes.append(f"{line['matnr']}: bottoms out at {min_bal:,.0f} "
                         f"vs target {line['target_qty']:,.0f}")
        doc, verified, note = ", ".join(docs), \
            ("VERIFIED" if all_ok else "PARTIAL"), "; ".join(notes)
        before = db.snap_dumps(snaps)
        result = {"ok": True, "docs": docs, "verified": all_ok, "note": note}
        event = "release"
    else:
        rendered = _render(conn, rec["CTYPE"], rec, draft)
        draft["rendered"] = rendered
        doc, verified, note, before = f"OB-{case_id}", "SENT", \
            "dispatched to supplier (simulated outbox)", ""
        result = {"ok": True, "doc": doc, "rendered": rendered}
        event = "dispatch"
    conn.execute("""UPDATE ZSDCASE SET STATUS='approved', DRAFT=?, DOC=?,
                    BEFORE_IMAGE=?, VERIFIED=?, VERIFY_NOTE=?, ACTOR=?,
                    UPDATED_AT=? WHERE CASE_ID=?""",
                 (json.dumps(draft), doc, before, verified, note, actor,
                  agent.now_ts(), case_id))
    agent.log(conn, actor, event, case_id, "",
              f"{rec['CTYPE']} {rec['LIFNR']}: {doc}")
    conn.commit()
    return result


def reject(conn, case_id: str, actor: str, reason: str) -> None:
    if not reason or not reason.strip():
        raise ValueError("a reason is required to reject")
    rec = _get_case(conn, case_id)
    if rec["STATUS"] != "detected":
        raise ValueError(f"case {case_id} is {rec['STATUS']}")
    conn.execute("""UPDATE ZSDCASE SET STATUS='rejected', REJECT_REASON=?,
                    ACTOR=?, UPDATED_AT=? WHERE CASE_ID=?""",
                 (reason.strip(), actor, agent.now_ts(), case_id))
    agent.log(conn, actor, "reject", case_id, "", reason.strip())
    conn.commit()


def undo(conn, case_id: str, actor: str) -> None:
    rec = _get_case(conn, case_id)
    if rec["STATUS"] != "approved" or rec["CTYPE"] != "create_po":
        raise ValueError("only approved purchase-order cases can be undone — "
                         "sent documents stay on the record")
    for snap in reversed(db.snap_loads(rec["BEFORE_IMAGE"] or "[]")):
        db.restore(conn, snap)
    conn.execute("""UPDATE ZSDCASE SET STATUS='undone', VERIFIED='',
                    VERIFY_NOTE='', UPDATED_AT=? WHERE CASE_ID=?""",
                 (agent.now_ts(), case_id))
    for m in json.loads(rec["MATERIALS"] or "[]"):
        mrp_engine.run_mrp(conn, materials=[(m, PLANT)])
    agent.log(conn, actor, "undo", case_id, "", f"{case_id} PO creation undone")
    conn.commit()
```

Note: `agent.apply_op` for `create_po` mutates `op` in place adding `ebeln` (check `backend/agent.py:724`; if it returns the doc number differently, adapt the `docs.append` line to match how `supply_planner.release_rec` collects doc numbers).

- [ ] **Step 4: Run the whole file** — `py -3.12 -m pytest tests/test_supplier_desk.py -v` → all PASS. **Step 5: Commit** `feat: supplier desk approval gate, dispatch, reject, undo`.

---

### Task 4: API endpoints

**Files:**
- Modify: `backend/server.py` (import + routes after the supply-planner block ~line 1172)

- [ ] **Step 1: Add routes** (module import: `from . import supplier_desk` alongside the existing imports):

```python
# ---------------------------------------------------------------- supplier desk

class SdApproveBody(BaseModel):
    actor: str = "Buyer"
    draft: dict | None = None


class SdRejectBody(BaseModel):
    actor: str = "Buyer"
    reason: str


class SdActorBody(BaseModel):
    actor: str = "Buyer"


@app.get("/api/supplier-desk/state")
def sd_state():
    conn = conn_()
    try:
        return supplier_desk.state(conn)
    finally:
        conn.close()


@app.post("/api/supplier-desk/scan")
def sd_scan():
    conn = conn_()
    try:
        counts = supplier_desk.scan(conn)
        return {"counts": counts, **supplier_desk.state(conn)}
    finally:
        conn.close()


@app.post("/api/supplier-desk/cases/{case_id}/approve")
def sd_approve(case_id: str, body: SdApproveBody):
    conn = conn_()
    try:
        result = supplier_desk.approve(conn, case_id, body.actor, body.draft)
        return {"result": result, **supplier_desk.state(conn)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


@app.post("/api/supplier-desk/cases/{case_id}/reject")
def sd_reject(case_id: str, body: SdRejectBody):
    conn = conn_()
    try:
        supplier_desk.reject(conn, case_id, body.actor, body.reason)
        return supplier_desk.state(conn)
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


@app.post("/api/supplier-desk/cases/{case_id}/undo")
def sd_undo(case_id: str, body: SdActorBody):
    conn = conn_()
    try:
        supplier_desk.undo(conn, case_id, body.actor)
        return supplier_desk.state(conn)
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()
```

- [ ] **Step 2: Smoke check** — `py -3.12 -m backend.server` then `curl http://127.0.0.1:8730/api/supplier-desk/state` returns JSON with `cases`/`outbox`/`kpis`. **Step 3: Commit** `feat: supplier desk API`.

---

### Task 5: Frontend — Supplier Desk page

**Files:**
- Modify: `frontend/index.html` (nav item + page section, bump `?v=`)
- Modify: `frontend/app.js` (state, routeMeta, load/render/actions)
- Modify: `frontend/styles.css` (draft-field + confidence styles)

- [ ] **Step 1: index.html** — nav item after the rebalance button:

```html
<button class="nav-item" data-route="supplier"><span class="nav-icon">✉</span><span>Supplier Desk</span><small id="nav-case-count">—</small></button>
```

Page section before `page-resolution` (reuses rebalance layout classes):

```html
<section class="page" id="page-supplier" data-page="supplier">
  <div class="rebalance-hero">
    <div><span class="ai-badge inverse">✦ Supplier Desk AI</span><h2>Compass drafts what you'd send. You decide what leaves the building.</h2><p>Purchase orders, delivery escalations, quality claims and scorecards — every outbound document drafted from live SAP data, dispatched only on your approval.</p></div>
    <div class="hero-stat"><small>Awaiting your call</small><strong id="sd-open-count">—</strong><span id="sd-open-note">open cases</span></div>
  </div>
  <div class="resolution-toolbar">
    <div class="filter-group" id="sd-tabs">
      <button class="filter-button active" data-sd-tab="radar">Radar</button>
      <button class="filter-button" data-sd-tab="outbox">Outbox <b id="sd-outbox-count">0</b></button>
    </div>
    <div><button class="primary-button" id="sd-scan">✦ Scan supplier network</button></div>
  </div>
  <div class="rebalance-grid" id="sd-radar">
    <section class="alert-list-card">
      <div class="list-head"><div><h3>Detected situations</h3><p>Grouped by supplier — select one to review the draft.</p></div></div>
      <div id="sd-case-list"></div>
    </section>
    <section class="recommendation-panel" id="sd-case-panel"></section>
  </div>
  <div class="sd-outbox" id="sd-outbox" hidden></div>
</section>
```

- [ ] **Step 2: app.js** — state keys on `app`: `supplier: null, sdTab: "radar", selectedCase: ""`. `routeMeta.supplier = ["Agent 04 · Supplier Desk", "Outbound supplier actions"]`. Route hook in `gotoRoute`/`renderAll` to call `loadSupplierDesk()` on entry. Core code:

```javascript
async function loadSupplierDesk(scan = false) {
  try {
    app.supplier = await request("/api/supplier-desk/state" + (scan ? "" : ""),
      scan ? { method: "POST" } : undefined);
    if (scan) app.supplier = await request("/api/supplier-desk/scan", { method: "POST" });
  } catch (err) { toast(err.message); return; }
  renderSupplierDesk();
}

const sevRank = { P1: 0, P2: 1, P3: 2 };
const ctypeLabel = {
  create_po: "Create purchase order", escalation: "Delivery escalation",
  quality_claim: "Quality claim / debit note", scorecard: "Supplier scorecard",
};

function renderSupplierDesk() {
  const st = app.supplier;
  if (!st) return;
  $("#nav-case-count").textContent = st.kpis.open_cases || "—";
  $("#sd-open-count").textContent = st.kpis.open_cases;
  $("#sd-open-note").textContent = `${st.kpis.p1} P1 · ${st.kpis.review_fields} fields need review`;
  $("#sd-outbox-count").textContent = st.outbox.length;
  $("#sd-radar").hidden = app.sdTab !== "radar";
  $("#sd-outbox").hidden = app.sdTab !== "outbox";
  if (app.sdTab === "outbox") { renderSdOutbox(); return; }
  const cases = [...st.cases].sort((a, b) => sevRank[a.severity] - sevRank[b.severity]);
  if (!cases.find((c) => c.case_id === app.selectedCase)) app.selectedCase = cases[0]?.case_id || "";
  $("#sd-case-list").innerHTML = cases.map((c) => `
    <button class="rebalance-item ${c.case_id === app.selectedCase ? "active" : ""}" data-case="${c.case_id}">
      <div class="rebalance-item-head"><span class="priority-pill ${c.severity.toLowerCase()}">${c.severity}</span><strong>${escapeHtml(c.lifnr_name)}</strong></div>
      <p>${escapeHtml(c.title)}</p>
      <small>${ctypeLabel[c.ctype]}${c.review_count ? ` · <b class="sd-review-mark">${c.review_count} need${c.review_count > 1 ? "" : "s"} your review</b>` : " · ready"}</small>
    </button>`).join("") || `<p class="empty-note">Nothing detected — run a scan.</p>`;
  $$("#sd-case-list [data-case]").forEach((b) => b.addEventListener("click", () => {
    app.selectedCase = b.dataset.case; renderSupplierDesk();
  }));
  renderSdCasePanel(cases.find((c) => c.case_id === app.selectedCase));
}
```

`renderSdCasePanel(c)` renders: evidence block per ctype (past-due table / shortage situations / GR refs / scorecard stats), then every draft field via `sdField(path, f)` — high-confidence fields as plain rows, review fields as amber rows with an editable `<input>` and a **Confirm** button that sets `confirmed: true` on the in-memory draft; the **Approve & dispatch** button is `disabled` until `reviewLeft === 0`; footer shows the governance line ("Approved by name — logged, undoable for POs"). Reject prompts for a reason via the existing dialog. Approve posts `{actor: "Aarav Patel", draft: c.draft}` to `/api/supplier-desk/cases/{id}/approve`, then `toast` + reload. `renderSdOutbox()` lists dispatched cases; clicking opens `action-dialog` with `<pre class="sd-doc">${rendered}</pre>`, plus an **Undo** button for `create_po` cases posting to `/undo`.

The scan button binds `$("#sd-scan").addEventListener("click", () => loadSupplierDesk(true))`; the tab buttons flip `app.sdTab`. All bindings go in the existing `init()`/listener section following the rebalance page's pattern.

- [ ] **Step 3: styles.css** — additions:

```css
.sd-review-mark { color: var(--warn, #b45309); font-weight: 600; }
.draft-field { display: flex; align-items: center; gap: 10px; padding: 9px 12px; border-radius: 10px; border: 1px solid var(--line, #e5e5e8); margin-bottom: 8px; background: #fff; }
.draft-field small { flex: 0 0 130px; color: var(--muted, #6b6b70); text-transform: uppercase; font-size: 10.5px; letter-spacing: .04em; }
.draft-field strong { flex: 1; font-weight: 600; }
.draft-field input { flex: 1; border: none; font: inherit; font-weight: 600; background: transparent; outline: none; }
.draft-field.review { background: #fff8ed; border-color: #f2d4a2; }
.draft-field.review .confirm-btn { border: 1px solid #e0b25f; background: #fff; border-radius: 8px; padding: 4px 10px; font-size: 11.5px; cursor: pointer; }
.draft-field.confirmed { background: #f2fbf4; border-color: #bfe6c8; }
.sd-doc { white-space: pre-wrap; font-family: ui-monospace, monospace; font-size: 12.5px; background: var(--panel-2, #f7f7f8); padding: 14px; border-radius: 10px; }
.sd-outbox { display: grid; gap: 12px; }
```

- [ ] **Step 4: Verify in the app** — regenerate dataset, start server, open the page, run a scan, confirm review fields, approve one PO case and one escalation, check the outbox and undo. **Step 5: Commit** `feat: Supplier Desk page — radar, case review, outbox`.

---

### Task 6: Full verification

- [ ] `py -3.12 -m pytest` — entire suite green (existing suites must not regress; the dataset change adds only BEWTP='Q' rows, which every existing query filters out via BEWTP='E' or BWART='101').
- [ ] `py -3.12 -m backend.generate_dataset && py -3.12 -m backend.server` — click through all four case types end to end.
- [ ] Commit any fixes; final commit `feat: Supplier Desk agent (outbound supplier actions)`.

---

## Self-review notes

- Spec coverage: four action types ✔ (Tasks 2–3), situation-first radar ✔ (Task 5), confidence gate ✔ (Task 3), outbox + undo ✔ (Tasks 3, 5), dataset seed ✔ (Task 1), governance/ZLOG ✔ (Task 3), tests ✔ (Tasks 1–3). `in_review` status simplified to UI-only (documented at top).
- Type consistency: draft field shape `{value, confidence, note, confirmed}` used identically in detection, gate, render, and frontend; `public_case`/`state` keys match the JS.
- Known risk flagged inline: exact `apply_op` doc-number contract (Task 3 note) — verify against `backend/agent.py:724` during implementation.
