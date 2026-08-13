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


# ==========================================================================
# detection
# ==========================================================================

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
                  else round(supply_planner.DOC_DEM_DAYS
                             * (weekly / 7 if weekly else 0), 1))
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
            qty_note = qty_note or (f"Rounded up to the supplier pack size of "
                                    f"{bstrf:,.0f}.")
        lifnr, lt, lt_note = supply_planner.choose_vendor(conn, matnr,
                                                          marc.get("PLIFZ") or 0)
        if not lifnr:
            continue
        stats = supply_planner.vendor_stats(conn, matnr).get(lifnr)
        price = agent.price_of(conn, matnr, PLANT)
        need_by = breach[0]
        eindt = db.dats(max(today + timedelta(days=int(lt)),
                            db.from_dats(need_by)))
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
                "vendor": field(
                    lifnr, "review" if thin else "high",
                    v_note or (f"Fewer than {MIN_HISTORY} receipts on record "
                               "for this vendor — confirm the sourcing call."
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
        for m in sorted({l["matnr"] for l in lines}):
            st = agent.ekbe_leadtime_stats(conn, m)
            plifz = (db.one(conn,
                            "SELECT PLIFZ FROM MARC WHERE MATNR=? AND WERKS=?",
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
            "TITLE": (f"Delivery recovery · {len(lines)} past-due line(s) · "
                      f"{name}"),
            "SEVERITY": "P1" if total > 1e6 or worst > 14 else "P2",
            "EVIDENCE": {"past_due": lines, "drift": drift,
                         "total_value": total},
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
            WHERE MATNR=? AND BWART='101' ORDER BY BUDAT DESC LIMIT 3""",
                      (matnr,))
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
                    "amount before it becomes a financial claim."
                    if multi else ""),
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
        ORDER BY SPEND DESC LIMIT ?""",
                   (since, MIN_HISTORY, SCORECARD_TOP_N))
    cases = []
    for r in rows:
        otd = r["ONTIME"] / r["N"] if r["N"] else 0.0
        ppm = round(1e6 * (r["REJ"] or 0) / r["RECV"]) if r["RECV"] else 0
        grade = ("A" if otd >= 0.9 and ppm < 1000 else
                 "B" if otd >= 0.75 else "C" if otd >= 0.5 else "D")
        name = agent.vendor_name(conn, r["LIFNR"])
        cases.append({
            "CTYPE": "scorecard", "LIFNR": r["LIFNR"], "MATERIALS": [],
            "TITLE": (f"Supplier scorecard · last {SCORECARD_DAYS} days · "
                      f"{name}"),
            "SEVERITY": "P3",
            "EVIDENCE": {"receipts": r["N"], "otd": round(otd, 2), "ppm": ppm,
                         "spend": round(r["SPEND"] or 0, 2),
                         "period_days": SCORECARD_DAYS},
            "DRAFT": {
                "grade": field(grade, "high",
                               f"OTD {otd:.0%}, {ppm:,} PPM over {r['N']} "
                               "receipts."),
                "responsiveness": field("Meets expectations", "review",
                                        "Subjective rating — buyer judgment."),
                "collaboration": field("Meets expectations", "review",
                                       "Subjective rating — buyer judgment."),
                "summary": field(f"{r['N']} receipts, {otd:.0%} on time, "
                                 f"{ppm:,} PPM, ₹{r['SPEND'] or 0:,.0f} spend.")},
        })
    return cases


def _vendor_options(conn, matnr: str, plifz: float) -> tuple[list[dict], str, float, str]:
    """Every sourcing option for a material, scored from receipt history, with
    Compass's pick flagged. Returns (options, recommended lifnr, lead, why)."""
    stats = supply_planner.vendor_stats(conn, matnr)
    rec_lifnr, rec_lt, rec_note = supply_planner.choose_vendor(conn, matnr, plifz)
    lifnrs = set(stats) | ({rec_lifnr} if rec_lifnr else set())
    options = []
    for lifnr in sorted(lifnrs):
        s = stats.get(lifnr)
        options.append({
            "lifnr": lifnr, "name": agent.vendor_name(conn, lifnr),
            "receipts": s["n"] if s else 0,
            "otd_pct": round(100 * s["rate"]) if s else None,
            "median_days": round(s["median"], 1) if s else None,
            "recommended": lifnr == rec_lifnr,
        })
    options.sort(key=lambda o: (not o["recommended"], -(o["otd_pct"] or 0)))
    rec = next((o for o in options if o["recommended"]), None)
    reason = rec_note or (
        f"{rec['name']} has the best delivery record for this material — "
        f"{rec['otd_pct']}% on time over {rec['receipts']} receipts, "
        f"~{rec['median_days']:.0f}-day actual lead time."
        if rec and rec["receipts"] else "")
    return options, rec_lifnr, rec_lt, reason


def _next_case_id(conn) -> str:
    r = db.one(conn, "SELECT MAX(CAST(SUBSTR(CASE_ID, 3) AS INTEGER)) AS M "
                     "FROM ZSDCASE")
    return f"SD{(r['M'] or 0) + 1:03d}"


def draft_po_case(conn, matnr: str, today: date | None = None) -> str:
    """One-click PO draft from the material workbench: return an open create_po
    case carrying this material — reusing the radar's case when one exists,
    otherwise drafting a fresh single-line case — with every sourcing option
    scored so the buyer can switch suppliers in the studio."""
    today = today or date.today()
    ensure_table(conn)
    marc = db.one(conn, "SELECT * FROM MARC WHERE MATNR=? AND WERKS=?",
                  (matnr, PLANT)) or {}
    options, rec_lifnr, rec_lt, reason = _vendor_options(
        conn, matnr, marc.get("PLIFZ") or 0)
    # reuse the radar's open case for this material, enriched with the options
    for r in db.rows(conn, "SELECT CASE_ID, MATERIALS, DRAFT FROM ZSDCASE "
                           "WHERE CTYPE='create_po' AND STATUS='detected'"):
        if matnr not in json.loads(r["MATERIALS"] or "[]"):
            continue
        draft = json.loads(r["DRAFT"] or "{}")
        if not draft.get("vendor_options"):
            draft["vendor_options"] = options
            draft["vendor_reason"] = reason
            conn.execute("UPDATE ZSDCASE SET DRAFT=?, UPDATED_AT=? "
                         "WHERE CASE_ID=?",
                         (json.dumps(draft), agent.now_ts(), r["CASE_ID"]))
            conn.commit()
        return r["CASE_ID"]
    if not rec_lifnr:
        raise ValueError(f"no sourcing option found for {matnr}")
    # no open case: draft one for this material alone
    res = mrp_engine.run_mrp(conn, materials=[(matnr, PLANT)],
                             today=today, persist=False)[(matnr, PLANT)]
    weekly = res["weekly_demand"]
    eisbe = marc.get("EISBE") or 0
    stale = weekly > 0 and eisbe > 2.5 * weekly
    target = (eisbe if eisbe > 0 and not stale
              else round(supply_planner.DOC_DEM_DAYS
                         * (weekly / 7 if weekly else 0), 1))
    walk = supply_planner._phys_walk(res) or [(db.dats(today), res["stock"])]
    min_bal = min(b for _, b in walk)
    breach = next(((dt, b) for dt, b in walk if b < target or b < 0), None)
    if breach:
        qty = math.ceil(max(target - min_bal, -min_bal)
                        / supply_planner.LOT_ROUND) * supply_planner.LOT_ROUND
        need_by = breach[0]
        qty_conf, qty_note = "high", ""
    else:
        # plan is covered — propose a two-week top-up the buyer must size
        qty = math.ceil(max(2 * (weekly or 0), 1)
                        / supply_planner.LOT_ROUND) * supply_planner.LOT_ROUND
        need_by = db.dats(today + timedelta(days=int(rec_lt)))
        qty_conf = "review"
        qty_note = ("The 60-day plan is covered — Compass proposes a two-week "
                    "top-up; size the order before creating it.")
    price = agent.price_of(conn, matnr, PLANT)
    eindt = db.dats(max(today + timedelta(days=int(rec_lt)),
                        db.from_dats(need_by)))
    stats = supply_planner.vendor_stats(conn, matnr).get(rec_lifnr)
    name = agent.vendor_name(conn, rec_lifnr)
    case_id = _next_case_id(conn)
    days_min = (db.from_dats(need_by) - today).days
    line = {
        "matnr": matnr, "mat_name": agent.maktx(conn, matnr),
        "meins": (db.one(conn, "SELECT MEINS FROM MARA WHERE MATNR=?",
                         (matnr,)) or {}).get("MEINS", ""),
        "qty": field(float(qty), qty_conf, qty_note),
        "unit_price": price, "need_by": need_by, "eindt": eindt,
        "target_qty": target, "min_bal": round(min_bal, 1),
        "leadtime_days": rec_lt, "value_inr": round(qty * price, 2),
        "stats": ({"n": stats["n"], "otd": round(stats["rate"], 2),
                   "median_days": stats["median"]} if stats else None),
    }
    db.insert(conn, "ZSDCASE", {
        "CASE_ID": case_id, "CTYPE": "create_po", "LIFNR": rec_lifnr,
        "MATERIALS": json.dumps([matnr]),
        "TITLE": f"Create purchase order · 1 line(s) · {name}",
        "SEVERITY": "P1" if days_min <= 7 else "P2",
        "EVIDENCE": json.dumps({"situations": [
            {"matnr": matnr, "mat_name": line["mat_name"],
             "min_bal": line["min_bal"], "target": target,
             "need_by": need_by}],
            "vendor_history": line["stats"],
            "raised_by": "Material Management"}),
        "DRAFT": json.dumps({
            "vendor": field(rec_lifnr, "high", reason),
            "vendor_options": options, "vendor_reason": reason,
            "payment_terms": field("N030"),
            "lines": [line],
            "total_value": line["value_inr"]}),
        "STATUS": "detected", "DOC": "", "BEFORE_IMAGE": "",
        "VERIFIED": "", "VERIFY_NOTE": "", "REJECT_REASON": "",
        "ACTOR": "", "CREATED_AT": agent.now_ts(),
        "UPDATED_AT": agent.now_ts()})
    agent.log(conn, "supplier-desk", "draft_po",
              detail=f"{case_id} drafted from material workbench for {matnr}")
    conn.commit()
    return case_id


def draft_rec_case(conn, rec_id: str, today: date | None = None) -> str:
    """Hand-off from the Rebalance Agent: turn one open supply-plan
    recommendation into a Supplier Desk case — a purchase order for buys, an
    internal rebalance instruction (transfer/liquidation memo) otherwise."""
    today = today or date.today()
    ensure_table(conn)
    rec = db.one(conn, "SELECT * FROM ZSPLAN WHERE REC_ID=?", (rec_id,))
    if not rec:
        raise ValueError(f"unknown recommendation {rec_id}")
    if rec["RTYPE"] == "buy":
        return draft_po_case(conn, rec["MATNR"], today)
    # reuse the open memo already drafted for this recommendation
    for r in db.rows(conn, "SELECT CASE_ID, EVIDENCE FROM ZSDCASE "
                           "WHERE CTYPE='rebalance_memo' AND STATUS='detected'"):
        if json.loads(r["EVIDENCE"] or "{}").get("rec_id") == rec_id:
            return r["CASE_ID"]
    matnr = rec["MATNR"]
    mat_name = agent.maktx(conn, matnr)
    transfer = rec["RTYPE"] == "transfer"
    from_werks = rec["FROM_WERKS"] or ("1100" if transfer else "")
    from_name = agent.PLANT_NAME.get(from_werks, from_werks)
    recipient = (f"{from_name} · plant logistics" if transfer
                 else "Inventory council · Chakan")
    need_by = rec["NEED_BY"] or db.dats(today + timedelta(days=7))
    days = (db.from_dats(need_by) - today).days
    if transfer:
        instruction = (f"Raise a stock transport order (UB) for "
                       f"{rec['QTY']:,.0f} {rec['MEINS'] or 'ST'} of "
                       f"{mat_name} from {from_name} to Chakan plant 1000, "
                       f"arriving on or before {db.pretty(need_by)} "
                       f"({rec['LEADTIME_DAYS'] or 3:.0f}-day internal transit).")
        instr_field = field(instruction)
    else:
        instruction = (f"Trim {rec['QTY']:,.0f} {rec['MEINS'] or 'ST'} of open "
                       f"supply on {mat_name} and release "
                       f"₹{rec['VALUE_INR'] or 0:,.0f} of working capital — "
                       f"defer, reduce or cancel the flagged schedule lines.")
        instr_field = field(instruction, "review",
                            "Disposition strategy is the inventory "
                            "controller's judgment call — confirm the wording.")
    case_id = _next_case_id(conn)
    db.insert(conn, "ZSDCASE", {
        "CASE_ID": case_id, "CTYPE": "rebalance_memo", "LIFNR": "",
        "MATERIALS": json.dumps([matnr]),
        "TITLE": (f"Stock transfer order · {mat_name} · {from_name} → Chakan"
                  if transfer else f"Liquidation review · {mat_name}"),
        "SEVERITY": "P1" if days <= 7 else "P2",
        "EVIDENCE": json.dumps({
            "rec_id": rec_id, "matnr": matnr, "mat_name": mat_name,
            "raised_by": "Rebalance Agent",
            "rtype": rec["RTYPE"], "from_werks": from_werks,
            "from_name": from_name, "to_name": "Chakan vehicle plant · 1000",
            "qty": rec["QTY"], "meins": rec["MEINS"] or "ST",
            "need_by": need_by, "order_by": rec["ORDER_BY"] or "",
            "leadtime_days": rec["LEADTIME_DAYS"] or 0,
            "value_inr": rec["VALUE_INR"] or 0,
            "target_qty": rec["TARGET_QTY"] or 0,
            "rationale": rec["RATIONALE"] or ""}),
        "DRAFT": json.dumps({
            "memo_kind": "transfer" if transfer else "liquidation",
            "recipient_name": recipient,
            "qty": field(float(rec["QTY"] or 0)),
            "need_by": field(need_by),
            "instruction": instr_field,
            "total_value": rec["VALUE_INR"] or 0}),
        "STATUS": "detected", "DOC": "", "BEFORE_IMAGE": "",
        "VERIFIED": "", "VERIFY_NOTE": "", "REJECT_REASON": "",
        "ACTOR": "", "CREATED_AT": agent.now_ts(),
        "UPDATED_AT": agent.now_ts()})
    agent.log(conn, "supplier-desk", "draft_memo",
              detail=f"{case_id} drafted from rebalance rec {rec_id}")
    conn.commit()
    return case_id


def scan(conn: sqlite3.Connection, today: date | None = None) -> dict:
    """Regenerate detected cases; approved/rejected/undone history is kept."""
    today = today or date.today()
    ensure_table(conn)
    conn.execute("DELETE FROM ZSDCASE WHERE STATUS='detected'")
    r = db.one(conn, "SELECT MAX(CAST(SUBSTR(CASE_ID, 3) AS INTEGER)) AS M "
                     "FROM ZSDCASE")
    next_no = (r["M"] or 0) + 1
    counts: dict[str, int] = {}
    for c in (_po_cases(conn, today) + _escalation_cases(conn, today)
              + _quality_cases(conn, today) + _scorecard_cases(conn, today)):
        counts[c["CTYPE"]] = counts.get(c["CTYPE"], 0) + 1
        db.insert(conn, "ZSDCASE", {
            "CASE_ID": f"SD{next_no:03d}", "CTYPE": c["CTYPE"],
            "LIFNR": c["LIFNR"], "MATERIALS": json.dumps(c["MATERIALS"]),
            "TITLE": c["TITLE"], "SEVERITY": c["SEVERITY"],
            "EVIDENCE": json.dumps(c["EVIDENCE"]),
            "DRAFT": json.dumps(c["DRAFT"]),
            "STATUS": "detected", "DOC": "", "BEFORE_IMAGE": "",
            "VERIFIED": "", "VERIFY_NOTE": "", "REJECT_REASON": "",
            "ACTOR": "", "CREATED_AT": agent.now_ts(),
            "UPDATED_AT": agent.now_ts()})
        next_no += 1
    agent.log(conn, "supplier-desk", "scan",
              detail=", ".join(f"{v} {k}" for k, v in sorted(counts.items()))
                     or "no cases")
    conn.commit()
    return counts


# ==========================================================================
# decisions
# ==========================================================================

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
        return (f"To: {draft['to']['value']}\n"
                f"Subject: {draft['subject']['value']}\n\n"
                f"{draft['message']['value']}\n\nPast-due lines:\n{lines}\n\n"
                f"Open value: ₹{ev['total_value']:,.0f}\n"
                "— Compass, on behalf of the buying team")
    if ctype == "quality_claim":
        refs = ", ".join(f"{g['BELNR']} ({db.pretty(g['BUDAT'])})"
                         for g in ev["gr_refs"])
        return (f"DEBIT NOTE — {name}\nReason: {draft['reason']['value']}\n"
                f"Quantity: {draft['claim_qty']['value']:,.0f}\n"
                f"Amount: ₹{draft['claim_amount']['value']:,.0f}\n"
                f"GR references: {refs}\n"
                f"8D response due: {db.pretty(draft['eight_d_due']['value'])}")
    if ctype == "rebalance_memo":
        head = ("STOCK TRANSFER ORDER" if draft.get("memo_kind") == "transfer"
                else "LIQUIDATION REVIEW")
        return (f"{head} — {ev['mat_name']}\n"
                f"To: {draft['recipient_name']}\n"
                f"Quantity: {draft['qty']['value']:,.0f} {ev.get('meins', 'ST')}\n"
                f"Need by: {db.pretty(draft['need_by']['value'])}\n"
                f"Value: ₹{ev.get('value_inr', 0):,.0f}\n\n"
                f"{draft['instruction']['value']}\n\n"
                f"Why: {ev.get('rationale', '')}\n"
                "— Compass, on behalf of supply planning")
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
        doc, verified, note = (", ".join(docs),
                               "VERIFIED" if all_ok else "PARTIAL",
                               "; ".join(notes))
        before = db.snap_dumps(snaps)
        result = {"ok": True, "docs": docs, "verified": all_ok, "note": note}
        event = "release"
    else:
        rendered = _render(conn, rec["CTYPE"], rec, draft)
        draft["rendered"] = rendered
        doc, verified, note, before = (f"OB-{case_id}", "SENT",
                                       "dispatched to supplier (simulated "
                                       "outbox)", "")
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


# ==========================================================================
# readers
# ==========================================================================

def public_case(conn, rec) -> dict:
    rec = dict(rec)
    draft = json.loads(rec["DRAFT"] or "{}")
    return {
        "case_id": rec["CASE_ID"], "ctype": rec["CTYPE"],
        "lifnr": rec["LIFNR"],
        "lifnr_name": (agent.vendor_name(conn, rec["LIFNR"])
                       if rec["LIFNR"] else draft.get("recipient_name", "")),
        "materials": json.loads(rec["MATERIALS"] or "[]"),
        "title": rec["TITLE"], "severity": rec["SEVERITY"],
        "evidence": json.loads(rec["EVIDENCE"] or "{}"),
        "draft": json.loads(rec["DRAFT"] or "{}"),
        "status": rec["STATUS"], "doc": rec["DOC"],
        "verified": rec["VERIFIED"], "verify_note": rec["VERIFY_NOTE"],
        "reject_reason": rec["REJECT_REASON"], "actor": rec["ACTOR"],
        "created_at": rec["CREATED_AT"], "updated_at": rec["UPDATED_AT"],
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
