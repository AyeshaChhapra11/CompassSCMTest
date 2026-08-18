"""FastAPI server for the automotive material-risk decision agent.

Run:  python -m backend.server   (or: uvicorn backend.server:app --reload)
"""
from __future__ import annotations

import json
import os
import statistics
import time
from datetime import date, timedelta

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import agent, commitment_monitor, db, generate_dataset, inventory_ai, mrp_engine, supplier_desk, supply_planner
from .sap_schema import DELKZ_TEXT, TABLES

app = FastAPI(title="Compass Automotive Material Risk Agent")

FRONTEND = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "frontend")
NARRATION_DELAY = 0.35   # seconds between streamed events, for the live feel


def conn_():
    if not os.path.exists(db.DB_PATH):
        generate_dataset.main()
    return db.get_conn()


# ---------------------------------------------------------------- ASN (advance shipping notices)

ASN_CARRIERS = ["BlueDart Surface", "Gati Logistics", "VRL Freight", "SafeExpress"]


def _ensure_asns(conn):
    """Synthetic inbound shipping notices layered over open PO schedule lines.
    Seeded deterministically once per dataset: the earliest open line per
    material that is due inside three weeks is 'already on a truck'."""
    conn.execute("""CREATE TABLE IF NOT EXISTS ZASN (
        ASN_ID TEXT PRIMARY KEY, EBELN TEXT, EBELP TEXT, MATNR TEXT,
        QTY REAL, ETA TEXT, CARRIER TEXT, STATUS TEXT DEFAULT 'in_transit')""")
    if db.one(conn, "SELECT COUNT(*) AS N FROM ZASN")["N"]:
        return
    # anchor to the dataset's MRP date, not the wall clock, so the seeded
    # shipments are identical no matter when the server first runs
    r = db.one(conn, "SELECT MAX(DSDAT) AS D FROM MDKP")
    today = db.from_dats(r["D"]) if r and r["D"] else date.today()
    horizon = db.dats(today + timedelta(days=28))
    lines = db.rows(conn, """
        SELECT p.MATNR, p.EBELN, p.EBELP, e.EINDT,
               (e.MENGE - IFNULL(e.WEMNG, 0)) AS QTY
        FROM EKPO p JOIN EKET e ON e.EBELN=p.EBELN AND e.EBELP=p.EBELP
        WHERE p.WERKS=? AND IFNULL(p.LOEKZ,'')='' AND IFNULL(p.ELIKZ,'')=''
          AND (e.MENGE - IFNULL(e.WEMNG, 0)) > 0 AND e.EINDT <= ?
        ORDER BY p.MATNR, e.EINDT""", (agent.PLANT, horizon))
    seen: dict[str, int] = {}
    n = 0
    for line in lines:
        if seen.get(line["MATNR"], 0) >= 2:
            continue
        seen[line["MATNR"]] = seen.get(line["MATNR"], 0) + 1
        n += 1
        # deterministic 1-3 day early arrival and carrier pick (no randomness)
        key = sum(ord(c) for c in f"{line['EBELN']}{line['EBELP']}")
        eta = db.dats(max(today, db.from_dats(line["EINDT"])
                          - timedelta(days=1 + key % 3)))
        conn.execute("INSERT INTO ZASN VALUES (?,?,?,?,?,?,?,?)", (
            f"ASN{7000 + n}", line["EBELN"], line["EBELP"], line["MATNR"],
            line["QTY"], eta, ASN_CARRIERS[key % len(ASN_CARRIERS)],
            "in_transit"))
    conn.commit()


def _material_asns(conn, matnr: str) -> list[dict]:
    _ensure_asns(conn)
    out = []
    for r in db.rows(conn, "SELECT * FROM ZASN WHERE MATNR=? AND "
                           "STATUS='in_transit' ORDER BY ETA", (matnr,)):
        ko = db.one(conn, "SELECT BEDAT, LIFNR FROM EKKO WHERE EBELN=?",
                    (r["EBELN"],)) or {}
        out.append({"asn_id": r["ASN_ID"], "ebeln": r["EBELN"], "qty": r["QTY"],
                    "eta": r["ETA"], "carrier": r["CARRIER"],
                    "status": r["STATUS"], "ordered": ko.get("BEDAT", ""),
                    "supplier": agent.vendor_name(conn, ko["LIFNR"])
                    if ko.get("LIFNR") else ""})
    return out


def _asn_coverage(asns: list[dict], shortage_date: str, depth: float) -> dict | None:
    """First in-transit shipment that lands before the projected dip and is big
    enough to cover it — meaning nobody needs to expedite anything."""
    if not shortage_date or depth <= 0:
        return None
    for asn in asns:
        if asn["eta"] <= shortage_date and asn["qty"] >= depth:
            return asn
    return None


# ---------------------------------------------------------------- state

@app.get("/api/bootstrap")
def bootstrap():
    conn = conn_()
    try:
        inventory_state = _inventory(conn)
        kpis = _kpis(conn, inventory_state)
        supply_state = supply_planner.state(conn)
        return {"causes": agent.causes_state(conn), "queue": agent.queue_state(conn),
                "log": agent.log_state(conn), "config": agent.get_config(conn),
                "kpis": kpis, "materials": _materials(conn),
                "dashboard": _dashboard(conn), "inventory": inventory_state,
                "supply": supply_state,
                "commitments": commitment_monitor.summary(conn),
                "control": _control_tower(conn, inventory_state, supply_state)}
    finally:
        conn.close()


@app.get("/api/inventory")
def inventory():
    conn = conn_()
    try:
        return _inventory(conn)
    finally:
        conn.close()


# ------------------------------------------------- AI intelligence layer

@app.get("/api/inventory/risk")
def inventory_risk():
    """Monte Carlo line-stop risk for every material with demand."""
    conn = conn_()
    try:
        return inventory_ai.stockout_risk(conn, _inventory(conn)["rows"])
    finally:
        conn.close()


@app.get("/api/inventory/safety")
def inventory_safety():
    """Service-level safety-stock recommendations vs the maintained settings."""
    conn = conn_()
    try:
        return inventory_ai.safety_recommendations(conn, _inventory(conn)["rows"])
    finally:
        conn.close()


class SafetyQueueBody(BaseModel):
    new_eisbe: float


@app.post("/api/inventory/safety/{matnr}/queue")
def inventory_safety_queue(matnr: str, body: SafetyQueueBody):
    """Turn one optimizer recommendation into a governed pending action."""
    conn = conn_()
    try:
        try:
            return inventory_ai.queue_safety_action(conn, matnr, body.new_eisbe)
        except ValueError as e:
            raise HTTPException(404, str(e))
    finally:
        conn.close()


@app.get("/api/inventory/verdict")
def inventory_verdict():
    """Whole-board AI check: score, subscores, verdict narrative, top actions."""
    conn = conn_()
    try:
        inv = _inventory(conn)
        risk = inventory_ai.stockout_risk(conn, inv["rows"])
        safety = inventory_ai.safety_recommendations(conn, inv["rows"])
        return inventory_ai.network_verdict(conn, inv, risk, safety)
    finally:
        conn.close()


@app.get("/api/inventory/plan")
def inventory_plan():
    """The agent's 7-day work plan: every attention item, sequenced."""
    conn = conn_()
    try:
        inv = _inventory(conn)
        risk = inventory_ai.stockout_risk(conn, inv["rows"])
        safety = inventory_ai.safety_recommendations(conn, inv["rows"])
        verdict = inventory_ai.network_verdict(conn, inv, risk, safety)
        return inventory_ai.work_plan(conn, inv, risk, safety, verdict)
    finally:
        conn.close()


class WhatIfBody(BaseModel):
    vendor: str = ""
    slip_days: int = 0
    demand_pct: float = 0
    safety_pct: float = 0


@app.post("/api/inventory/whatif")
def inventory_whatif(body: WhatIfBody):
    """Scenario run: perturb, re-plan in memory, summarize, roll back."""
    conn = conn_()
    try:
        return inventory_ai.what_if(conn, vendor=body.vendor,
                                    slip_days=body.slip_days,
                                    demand_pct=body.demand_pct,
                                    safety_pct=body.safety_pct)
    finally:
        conn.close()


# health board severity, most urgent first
INV_STATUSES = ["critical", "below_safety", "supply_late", "excess", "healthy"]

# day-bucket spec for the health strip: (label, first day, last day); the first
# seven are daily, then weekly, then the remainder of the 60-day horizon
BUCKET_SPEC = [("Today", 0, 0)] + [(None, k, k) for k in range(1, 7)] + \
    [("+1w", 7, 13), ("+2w", 14, 20), ("+3w", 21, 27), ("+4w", 28, 34),
     ("+1m", 35, 60)]


def _buckets(series: list[dict], safety: float, weekly: float,
             anchor: date) -> list[dict]:
    """AWS-Insights-style health squares: classify the lowest projected balance
    inside each time bucket."""
    if not series:
        return []
    daily = []
    idx, bal = 0, series[0]["b"]
    for day in range(0, 61):
        ds = db.dats(anchor + timedelta(days=day))
        while idx < len(series) and series[idx]["d"] <= ds:
            bal = series[idx]["b"]
            idx += 1
        daily.append(bal)
    out = []
    for label, a, b in BUCKET_SPEC:
        lo = min(daily[a:b + 1])
        if lo < 0:
            state = "short"
        elif safety and lo < safety:
            state = "buffer"
        elif safety and lo > 3 * safety:
            # well above target — cash sitting in stock (needs a real target
            # to compare against, so materials without safety stock stay "ok")
            state = "excess"
        else:
            state = "ok"
        d0 = anchor + timedelta(days=a)
        out.append({"label": label or f"{d0.day:02d}.{d0.month:02d}",
                    "state": state, "min": round(lo, 1)})
    return out


def _daily_projection(series: list[dict], anchor: date, days: int = 7) -> list[dict]:
    """End-of-day balances for real calendar dates, including days with no move."""
    if not series:
        return []
    ordered = sorted(series, key=lambda p: p["d"])
    idx, balance = 0, ordered[0]["b"]
    out = []
    for offset in range(days):
        dats = db.dats(anchor + timedelta(days=offset))
        while idx < len(ordered) and ordered[idx]["d"] <= dats:
            balance = ordered[idx]["b"]
            idx += 1
        out.append({"d": dats, "b": round(balance, 1)})
    return out


def _supplier_leadtime(conn, matnr: str, werks: str = agent.PLANT) -> dict | None:
    """Current-source lead-time visibility for one purchased material."""
    marc = db.one(conn, "SELECT BESKZ, PLIFZ FROM MARC WHERE MATNR=? AND WERKS=?",
                  (matnr, werks))
    if not marc or marc.get("BESKZ") != "F":
        return None
    lifnr = supply_planner.last_vendor(conn, matnr)
    stats = supply_planner.vendor_stats(conn, matnr)
    stat = stats.get(lifnr) if lifnr else None
    if not stat and stats:
        lifnr, stat = max(stats.items(), key=lambda pair: pair[1]["n"])
    master = float(marc.get("PLIFZ") or 0)
    actual = float(stat["median"]) if stat else None
    variance = round(actual - master, 1) if actual is not None else None
    on_time = round(100 * stat["rate"], 1) if stat else None
    master_gap = actual is not None and (master <= 0 or actual > master + max(2, .25 * master))
    delivery_risk = on_time is not None and on_time < 75
    delivery_watch = on_time is not None and on_time < 90
    if actual is None:
        status = "no_history"
        issue_type = "no_history"
    elif master_gap or delivery_risk:
        status = "at_risk"
        issue_type = ("planning_and_delivery" if master_gap and delivery_risk else
                      "master_data_gap" if master_gap else "delivery_reliability")
    elif (master and actual > 1.1 * master) or delivery_watch:
        status = "watch"
        issue_type = "delivery_reliability" if delivery_watch else "master_data_gap"
    else:
        status = "reliable"
        issue_type = "supported"
    nxt = db.one(conn, """SELECT e.EINDT, (e.MENGE-e.WEMNG) AS QTY, k.EBELN
                           FROM EKET e JOIN EKPO p ON p.EBELN=e.EBELN AND p.EBELP=e.EBELP
                           JOIN EKKO k ON k.EBELN=p.EBELN
                           WHERE p.MATNR=? AND p.WERKS=? AND k.LIFNR=?
                             AND IFNULL(p.LOEKZ,'')='' AND (e.MENGE-e.WEMNG)>0
                           ORDER BY e.EINDT LIMIT 1""", (matnr, werks, lifnr)) if lifnr else None
    return {
        "matnr": matnr, "material": agent.maktx(conn, matnr),
        "lifnr": lifnr, "supplier": agent.vendor_name(conn, lifnr) if lifnr else "",
        "master_days": master, "actual_days": actual, "variance_days": variance,
        "on_time_rate": on_time, "receipts": stat["n"] if stat else 0,
        "status": status, "issue_type": issue_type,
        "next_delivery": nxt["EINDT"] if nxt else "",
        "next_delivery_qty": round(nxt["QTY"], 1) if nxt else 0,
        "next_po": nxt["EBELN"] if nxt else "",
        "recommendation": (
            f"Use {actual:.0f} days for planning and review PLIFZ ({master:.0f})"
            if master_gap and actual is not None else
            f"Planning lead time matches history; agree a supplier recovery plan for {on_time:.0f}% on-time delivery"
            if delivery_risk else
            "Monitor delivery reliability over the next receipts before changing master data"
            if delivery_watch else
            "Monitor the next receipts before changing master data"
            if status == "no_history" else
            "Lead-time setting and delivery history are within tolerance"),
    }


def _leadtime_summary(rows: list[dict]) -> dict:
    counts = {k: 0 for k in ("at_risk", "watch", "reliable", "no_history")}
    for row in rows:
        counts[row["status"]] += 1
    ordered = sorted(rows, key=lambda r: (
        {"at_risk": 0, "watch": 1, "no_history": 2, "reliable": 3}[r["status"]],
        -(r["variance_days"] or 0)))
    planning_gaps = sum(r.get("issue_type") in ("master_data_gap", "planning_and_delivery")
                        for r in rows)
    delivery_risks = sum(r.get("issue_type") in ("delivery_reliability", "planning_and_delivery")
                         and r["status"] == "at_risk" for r in rows)
    return {"counts": counts, "tracked": len(rows), "rows": ordered,
            "planning_gaps": planning_gaps, "delivery_risks": delivery_risks}


def _line_impact(conn, results: dict, matnr: str, anchor: date) -> dict:
    """Build-line exposure if nothing changes: the day the first build line
    stops for lack of this material, every order line that starves, and the
    committed sales revenue sitting behind those builds (via pegging)."""
    res = results.get((matnr, agent.PLANT))
    short = [dict(d, affected_qty=d["shortfall"])
             for d in (res["demands"] if res else [])
             if (d.get("shortfall") or 0) > 1e-9]
    if not short:
        return {"line_stop_days": None, "line_stop_date": "", "lines_affected": 0,
                "revenue_blocked": 0.0, "stoppage": "LOW", "_lines": set(), "_sales": []}
    tr = agent.trace_to_sales(conn, results, matnr, agent.PLANT, short, anchor)
    first = min(d["date"] for d in short)
    lines = {(o["kind"], o["nr"]) for o in tr["orders_hit"]}
    # sales lines fed straight from this material count as stopped lines too
    lines |= {("VC", f"{d['delnr']}/{d['delps']}") for d in short if d["delkz"] == "VC"}
    return {"line_stop_days": max(0, (db.from_dats(first) - anchor).days),
            "line_stop_date": first, "lines_affected": len(lines),
            "revenue_blocked": tr["revenue"], "stoppage": tr["stoppage"],
            "_lines": lines, "_sales": tr["sales"]}


def _inventory(conn) -> dict:
    """Per-material stock-health board for the main plant, computed from the
    persisted MRP list (MDKP/MDTB) plus stock (MARD) and master data."""
    plant = agent.PLANT
    cause_of: dict[str, dict] = {}
    for c in db.rows(conn, "SELECT CAUSE_ID, MATERIALS, STATUS FROM ZCAUSE"):
        if c["STATUS"] in ("verified", "rejected"):
            continue
        for m in json.loads(c["MATERIALS"] or "[]"):
            cause_of.setdefault(m, {"cause_id": c["CAUSE_ID"], "status": c["STATUS"]})
    out, as_of = [], ""
    summary = {s: 0 for s in INV_STATUSES}
    total_value = 0.0
    lead_times: list[dict] = []
    for kp in db.rows(conn, "SELECT * FROM MDKP WHERE PLWRK=? ORDER BY MATNR", (plant,)):
        matnr = kp["MATNR"]
        as_of = kp["DSDAT"] or as_of
        mara = db.one(conn, "SELECT MTART, MEINS FROM MARA WHERE MATNR=?", (matnr,)) or {}
        st = db.one(conn, "SELECT SUM(LABST) AS L, SUM(SPEME) AS S FROM MARD "
                          "WHERE MATNR=? AND WERKS=?", (matnr, plant)) or {}
        stock, blocked = st.get("L") or 0, st.get("S") or 0
        tb = db.rows(conn, "SELECT DELKZ, MNG01, AUSNR, DAT00 FROM MDTB "
                     "WHERE DTNUM=? ORDER BY DTPOS", (kp["DTNUM"],))
        incoming = sum(r["MNG01"] or 0 for r in tb
                       if r["DELKZ"] in ("BE", "BA", "PA", "FE", "U1")
                       and (r["MNG01"] or 0) > 0)
        demand = -sum(r["MNG01"] or 0 for r in tb if r["DELKZ"] in ("VC", "SB"))
        excs = sorted({r["AUSNR"] for r in tb if r["AUSNR"]})
        daily = demand / mrp_engine.HORIZON_DAYS if demand > 0 else 0
        cover = round(stock / daily, 1) if daily else None
        # projected physical balance event by event, plus when risk first hits
        anchor = db.from_dats(kp["DSDAT"]) if kp["DSDAT"] else date.today()
        safety = kp["EISBE"] or 0
        series, bal = [], 0.0
        shortfall_in = buffer_in = None
        for r in tb:
            if r["DELKZ"] == "SH":
                continue
            if r["DELKZ"] == "WB":
                bal = r["MNG01"] or 0
            else:
                bal += r["MNG01"] or 0
            series.append({"d": r["DAT00"], "b": round(bal, 1)})
            days = max(0, (db.from_dats(r["DAT00"]) - anchor).days)
            if bal < 0 and shortfall_in is None:
                shortfall_in = days
            if safety and bal < safety and buffer_in is None:
                buffer_in = days
        horizon_totals = {}
        for horizon in (7, 30, 60):
            end = db.dats(anchor + timedelta(days=horizon - 1))
            current = [r for r in tb if (r["DAT00"] or "") <= end]
            horizon_totals[str(horizon)] = {
                "incoming": round(sum(r["MNG01"] or 0 for r in current
                                      if r["DELKZ"] in ("BE", "BA", "PA", "FE", "U1")
                                      and (r["MNG01"] or 0) > 0), 1),
                "demand": round(-sum(r["MNG01"] or 0 for r in current
                                     if r["DELKZ"] in ("VC", "SB")), 1),
            }
        # a negative projected balance means stock physically runs out before
        # supply lands, even when every demand is nominally covered (no exc 40)
        if "40" in excs or (kp["BERW1"] is not None and kp["BERW1"] < 0):
            status = "critical"
        elif "96" in excs:
            status = "below_safety"
        elif any(x in excs for x in ("07", "10", "05", "06")):
            status = "supply_late"
        elif any(x in excs for x in ("15", "20", "25")):
            status = "excess"
        else:
            status = "healthy"
        price = agent.price_of(conn, matnr, plant)
        value = round(stock * price, 2)
        total_value += value
        summary[status] += 1
        # what the buffer SHOULD be: the maintained setting when believable,
        # else the planner's days-of-cover policy (same rule ZSPLAN plans with)
        weekly = demand / (mrp_engine.HORIZON_DAYS / 7) if demand > 0 else 0
        safety_stale = weekly > 0 and safety > 2.5 * weekly
        safety_target = round(safety if safety > 0 and not safety_stale
                              else supply_planner.DOC_DEM_DAYS * daily)
        info = cause_of.get(matnr)
        lead_time = _supplier_leadtime(conn, matnr, plant)
        if lead_time:
            lead_times.append(lead_time)
        out.append({"matnr": matnr, "name": agent.maktx(conn, matnr),
                    "mtart": mara.get("MTART", ""),
                    "meins": kp["MEINS"] or mara.get("MEINS", ""),
                    "stock": stock, "blocked": blocked, "safety": kp["EISBE"] or 0,
                    "safety_target": safety_target, "safety_stale": safety_stale,
                    "min_projected": kp["BERW1"], "incoming": round(incoming, 1),
                    "demand": round(demand, 1), "cover_days": cover, "value": value,
                    "status": status, "excs": excs,
                    "n_alerts": sum(1 for r in tb if r["AUSNR"]),
                    "projection": series,
                    "daily_7": _daily_projection(series, anchor),
                    "horizon_totals": horizon_totals,
                    "buckets": _buckets(series, safety,
                                        demand / (mrp_engine.HORIZON_DAYS / 7)
                                        if demand > 0 else 0, anchor),
                    "risk_shortfall_days": shortfall_in,
                    "risk_buffer_days": buffer_in,
                    "lead_time": lead_time,
                    "consumption_value": round(demand * price, 2),
                    "cause_id": info["cause_id"] if info else "",
                    "cause_status": info["status"] if info else ""})
    _classify_abc(out)
    for row in out:
        asns = _material_asns(conn, row["matnr"])
        shortage_date = (db.dats(db.from_dats(as_of) + timedelta(days=row["risk_shortfall_days"]))
                         if as_of and row["risk_shortfall_days"] is not None else "")
        depth = -(row["min_projected"] or 0)
        cover = _asn_coverage(asns, shortage_date, depth)
        row["asns"] = asns
        row["asn_covered"] = bool(cover)
        row["asn_cover"] = cover
    # build-line exposure: re-run MRP in memory and peg every uncovered demand
    # up to the build lines and sales orders it starves
    anchor_d = db.from_dats(as_of) if as_of else date.today()
    mrp_results = mrp_engine.run_mrp(conn, today=anchor_d, persist=False)
    all_lines: set = set()
    sales_seen: dict[str, float] = {}
    first_stop = None
    for row in out:
        lt = row.get("lead_time") or {}
        row["supplier"] = lt.get("supplier") or ""
        row["lifnr"] = lt.get("lifnr") or ""
        impact = _line_impact(conn, mrp_results, row["matnr"], anchor_d)
        all_lines |= impact.pop("_lines")
        for s in impact.pop("_sales"):
            key = f"{s['vbeln']}/{s['posnr']}"
            sales_seen[key] = max(sales_seen.get(key, 0.0), s["value"] or 0.0)
        row.update(impact)
        row.update(inventory_ai.row_insight(row))
        if row["line_stop_days"] is not None:
            first_stop = (row["line_stop_days"] if first_stop is None
                          else min(first_stop, row["line_stop_days"]))
    line_impact = {"days_to_line_stop": first_stop,
                   "lines_affected": len(all_lines),
                   "revenue_blocked": round(sum(sales_seen.values()), 2),
                   "sales_lines": len(sales_seen)}
    out.sort(key=lambda r: (INV_STATUSES.index(r["status"]),
                            r["cover_days"] if r["cover_days"] is not None else 1e9))
    lead_summary = _leadtime_summary(lead_times)
    today = _inventory_today(conn, out, summary, total_value, as_of, lead_summary)
    return {"rows": out, "summary": summary, "total": len(out),
            "total_value": round(total_value, 2), "as_of": as_of,
            "lead_times": lead_summary, "today": today,
            "abc": _abc_summary(out), "line_impact": line_impact,
            "decisions": _inventory_decisions(out, as_of)}


def _classify_abc(rows: list[dict]) -> None:
    """Pareto ABC by planned consumption value: the top ~80% of spend is A,
    the next ~15% is B, the tail is C. A-class risk is what hurts most."""
    total = sum(r["consumption_value"] for r in rows) or 1.0
    running = 0.0
    for r in sorted(rows, key=lambda x: -x["consumption_value"]):
        running += r["consumption_value"]
        r["abc"] = "A" if running <= .8 * total else \
                   "B" if running <= .95 * total else "C"


def _abc_summary(rows: list[dict]) -> dict:
    out = {}
    for cls in ("A", "B", "C"):
        members = [r for r in rows if r.get("abc") == cls]
        at_risk = [r for r in members if r["status"] != "healthy"]
        out[cls] = {
            "materials": len(members), "at_risk": len(at_risk),
            "stock_value": round(sum(r["value"] for r in members), 2),
            "value_at_risk": round(sum(r["value"] for r in at_risk), 2),
            "consumption_value": round(sum(r["consumption_value"] for r in members), 2),
        }
    return out


def _inventory_today(conn, rows: list[dict], summary: dict, total_value: float,
                     as_of: str, lead_times: dict) -> dict:
    """High-level inventory position for the morning SCM review.

    Counts are deliberately document/material counts; unlike quantities, they
    remain meaningful when the board mixes EA, KG, and other units.
    """
    end_7 = db.dats(db.from_dats(as_of) + timedelta(days=6)) if as_of else "99999999"
    open_po = db.one(conn, """SELECT COUNT(*) AS N FROM (
        SELECT p.EBELN, p.EBELP FROM EKPO p JOIN EKET e
          ON e.EBELN=p.EBELN AND e.EBELP=p.EBELP
        WHERE p.WERKS=? AND IFNULL(p.LOEKZ,'')='' AND IFNULL(p.ELIKZ,'')=''
          AND (e.MENGE-e.WEMNG)>0 GROUP BY p.EBELN,p.EBELP)""", (agent.PLANT,))["N"]
    open_pr = db.one(conn, """SELECT COUNT(*) AS N FROM EBAN
        WHERE WERKS=? AND IFNULL(LOEKZ,'')=''""", (agent.PLANT,))["N"]
    due_7 = db.one(conn, """SELECT COUNT(*) AS N FROM EKET e JOIN EKPO p
        ON p.EBELN=e.EBELN AND p.EBELP=e.EBELP
        WHERE p.WERKS=? AND IFNULL(p.LOEKZ,'')='' AND (e.MENGE-e.WEMNG)>0
          AND e.EINDT>=? AND e.EINDT<=?""", (agent.PLANT, as_of, end_7))["N"]
    overdue = db.one(conn, """SELECT COUNT(*) AS N FROM EKET e JOIN EKPO p
        ON p.EBELN=e.EBELN AND p.EBELP=e.EBELP
        WHERE p.WERKS=? AND IFNULL(p.LOEKZ,'')='' AND (e.MENGE-e.WEMNG)>0
          AND e.EINDT<?""", (agent.PLANT, as_of))["N"]
    pending = db.one(conn, "SELECT COUNT(*) AS N FROM ZACTION "
                           "WHERE STATUS='pending_approval'")["N"]
    blocked_rows = [r for r in rows if r["blocked"] > 0]
    blocked_value = sum(r["blocked"] * agent.price_of(conn, r["matnr"], agent.PLANT)
                        for r in blocked_rows)
    attention = len(rows) - (summary.get("healthy") or 0)
    critical = summary.get("critical") or 0
    if critical:
        status, headline = "critical", f"Act today: {critical} material{'s' if critical != 1 else ''} can run short"
    elif attention:
        status, headline = "watch", f"Stable, with {attention} material{'s' if attention != 1 else ''} needing attention"
    else:
        status, headline = "healthy", "Inventory is healthy against the current build plan"
    return {
        "as_of": as_of, "status": status, "headline": headline,
        "total_parts": len(rows), "healthy_parts": summary.get("healthy") or 0,
        "attention_parts": attention, "critical_parts": critical,
        "health_pct": round(100 * (summary.get("healthy") or 0) / len(rows), 1) if rows else 0,
        "stock_value": round(total_value, 2),
        "attention_value": round(sum(r["value"] for r in rows if r["status"] != "healthy"), 2),
        "open_po_lines": open_po, "open_pr_lines": open_pr,
        "receipts_due_7d": due_7, "overdue_receipts": overdue,
        "open_actions": pending, "blocked_parts": len(blocked_rows),
        "blocked_value": round(blocked_value, 2),
        "suppliers_at_risk": lead_times["counts"].get("at_risk", 0),
        "summary": (f"{summary.get('healthy', 0)} of {len(rows)} materials are healthy; "
                    f"{open_po} PO lines and {open_pr} requisitions remain open. "
                    f"{pending} governed action{'s' if pending != 1 else ''} await approval."),
    }


def _inventory_decisions(rows: list[dict], as_of: str) -> list[dict]:
    """Always-available recommendations, even before the deeper agent scan.

    These are read-only decision prompts derived from the current MRP list.
    They do not create SAP actions and therefore cannot bypass governance.
    """
    decisions = []
    for r in rows:
        status, lt = r["status"], r.get("lead_time")
        if status == "healthy" and (not lt or lt["status"] != "at_risk"):
            continue
        days = r["risk_shortfall_days"]
        if days is None:
            days = r["risk_buffer_days"]
        risk_date = db.dats(db.from_dats(as_of) + timedelta(days=days)) \
            if as_of and days is not None else ""
        if status == "critical":
            queue, owner = "protect_production", "Material planner"
            priority = "P1" if days is None or days <= 7 else "P2"
            action = (f"Cover the projected shortage before {risk_date}"
                      if risk_date else "Cover the projected shortage now")
            reason = (f"Projected balance falls below zero in {days} day(s)."
                      if days is not None else "The current MRP list contains an uncovered requirement.")
        elif status == "below_safety":
            queue, owner, priority = "protect_production", "Material planner", "P2"
            action = "Confirm the next receipt and restore the safety buffer"
            reason = "Projected stock is below the approved safety-stock setting."
        elif status == "excess":
            queue, owner, priority = "release_cash", "Inventory controller", "P3"
            action = "Review open supply for deferral, reduction, or cancellation"
            reason = "Supply exceeds the current build-plan requirement."
        else:
            queue, owner, priority = "stabilize_inbound", "Buyer", "P2"
            action = "Confirm supplier recovery date and reschedule the open receipt"
            reason = "An inbound supply element is late against its requirement date."
        if status == "healthy" and lt and lt["status"] == "at_risk":
            queue, priority = "stabilize_inbound", "P2"
            if lt.get("issue_type") in ("master_data_gap", "planning_and_delivery"):
                owner = "Master-data owner"
                action = f"Review planning lead time: SAP {lt['master_days']:.0f}d vs actual {lt['actual_days']:.0f}d"
            else:
                owner = "Buyer"
                action = f"Agree a supplier recovery plan for {lt['on_time_rate']:.0f}% on-time delivery"
            reason = f"Receipt history covers {lt['receipts']} receipts; {lt['recommendation']}"
        decisions.append({
            "decision_id": f"INV-{r['matnr']}", "matnr": r["matnr"],
            "material": r["name"], "decision_queue": queue,
            "priority": priority, "status": status, "days_to_risk": days,
            "risk_date": risk_date, "recommended_action": action,
            "rationale": reason, "owner": owner, "approver": owner,
            "confidence": "high" if r["projection"] else "medium",
            "stock": r["stock"], "safety": r["safety"], "value_inr": r["value"],
        })
    order = {"P1": 0, "P2": 1, "P3": 2}
    return sorted(decisions, key=lambda r: (order[r["priority"]],
                                            r["days_to_risk"] if r["days_to_risk"] is not None else 999,
                                            r["material"]))


@app.get("/api/lead-times")
def lead_times():
    conn = conn_()
    try:
        rows = [_supplier_leadtime(conn, r["MATNR"], agent.PLANT) for r in
                db.rows(conn, "SELECT MATNR FROM MARC WHERE WERKS=? AND BESKZ='F'",
                        (agent.PLANT,))]
        return _leadtime_summary([r for r in rows if r])
    finally:
        conn.close()


@app.get("/api/dashboard")
def dashboard():
    conn = conn_()
    try:
        return _dashboard(conn)
    finally:
        conn.close()


def _dashboard(conn) -> dict:
    """Aggregates for the overview: risk ladder, exception mix, OEM exposure,
    pending spotlight, verification tallies."""
    exc_mix = db.rows(conn, """
        SELECT t.AUSNR, MAX(a.TEXT1) AS TEXT1, COUNT(*) AS N
        FROM MDTB t LEFT JOIN T458A a ON a.AUSNR = t.AUSNR
        WHERE t.AUSNR != '' GROUP BY t.AUSNR ORDER BY N DESC""")
    ladder, oem, stoppage = [], {}, {"HIGH": 0, "MEDIUM": 0, "LOW": 0}
    for c in db.rows(conn, "SELECT * FROM ZCAUSE ORDER BY IMPACT_SCORE DESC"):
        is_open = c["STATUS"] not in ("verified", "rejected")
        ladder.append({
            "cause_id": c["CAUSE_ID"], "title": c["TITLE"], "ctype": c["CAUSE_TYPE"],
            "revenue": c["REVENUE_AT_RISK"] or 0, "score": c["IMPACT_SCORE"] or 0,
            "stoppage": c["STOPPAGE_RISK"] or "LOW", "status": c["STATUS"],
            "days_late": c["DAYS_LATE"] or 0, "open": is_open,
            "materials": json.loads(c["MATERIALS"] or "[]")})
        if is_open:
            stoppage[c["STOPPAGE_RISK"] or "LOW"] = \
                stoppage.get(c["STOPPAGE_RISK"] or "LOW", 0) + 1
    # distinct-order exposure (per-cause figures overlap on shared orders)
    exposure = _exposure(conn)
    open_rev = sum(e["value"] for e in exposure.values())
    for e in exposure.values():
        if e["customer"]:
            oem[e["customer"]] = oem.get(e["customer"], 0) + e["value"]
    pending = [{"action_id": a["ACTION_ID"], "cause_id": a["CAUSE_ID"],
                "title": a["TITLE"], "type": a["ACTION_TYPE"], "bapi": a["BAPI"],
                "value": a["VALUE_INR"] or 0, "risk": a["RISK"]}
               for a in db.rows(conn, """SELECT * FROM ZACTION
                   WHERE STATUS='pending_approval' ORDER BY VALUE_INR DESC""")]
    verified = db.one(conn, "SELECT COUNT(*) AS N FROM ZACTION "
                            "WHERE VERIFIED='VERIFIED'")["N"]
    failed = db.one(conn, "SELECT COUNT(*) AS N FROM ZACTION "
                          "WHERE VERIFIED='FAILED'")["N"]
    return {"exc_mix": exc_mix, "ladder": ladder,
            "oem": sorted(({"customer": k, "value": round(v, 2)}
                           for k, v in oem.items()),
                          key=lambda x: -x["value"]),
            "stoppage": stoppage, "open_revenue": round(open_rev, 2),
            "pending": pending,
            "queue_value": round(sum(p["value"] for p in pending), 2),
            "verified": verified, "verify_failed": failed,
            "models": _models(conn)}


def _models(conn) -> list[dict]:
    """Per vehicle model: build rate, program order book, and how much of it the
    open component issues put at risk (traced through the pegging)."""
    at_risk: dict[str, float] = {}
    for key, e in _exposure(conn).items():
        vbeln, posnr = key.split("/")
        vbap = db.one(conn, "SELECT MATNR FROM VBAP WHERE VBELN=? AND POSNR=?",
                      (vbeln, posnr))
        if vbap:
            at_risk[vbap["MATNR"]] = at_risk.get(vbap["MATNR"], 0) + e["value"]
    causes_by_model: dict[str, list] = {}
    for c in db.rows(conn, "SELECT CAUSE_ID, TITLE, STATUS, PEGGING FROM ZCAUSE"):
        if c["STATUS"] in ("verified", "rejected"):
            continue
        for m in {s.get("matnr") for s in
                  json.loads(c["PEGGING"] or "{}").get("sales", [])}:
            if m:
                causes_by_model.setdefault(m, []).append(
                    {"cause_id": c["CAUSE_ID"], "title": c["TITLE"]})
    out = []
    for r in db.rows(conn, """SELECT a.MATNR, k.MAKTX FROM MARA a
                              JOIN MAKT k ON k.MATNR = a.MATNR
                              WHERE a.MTART='FERT' ORDER BY a.MATNR"""):
        m = r["MATNR"]
        ob = db.one(conn, """SELECT SUM(p.NETWR) AS V FROM VBAP p
                             WHERE p.MATNR=? AND IFNULL(p.ABGRU,'')=''""", (m,))
        wk = db.one(conn, """SELECT SUM(e.WMENG) AS Q FROM VBEP e
                             JOIN VBAP p ON p.VBELN=e.VBELN AND p.POSNR=e.POSNR
                             WHERE p.MATNR=? AND IFNULL(p.ABGRU,'')=''""", (m,))
        kun = db.one(conn, """SELECT n.NAME1 AS NAME FROM VBAK v
                              JOIN VBAP p ON p.VBELN = v.VBELN
                              JOIN KNA1 n ON n.KUNNR = v.KUNNR
                              WHERE p.MATNR=? AND IFNULL(p.ABGRU,'')=''
                              LIMIT 1""", (m,))
        order_value = ob["V"] or 0
        risk = min(at_risk.get(m, 0.0), order_value)
        out.append({"matnr": m, "name": r["MAKTX"],
                    "customer": kun["NAME"] if kun else "",
                    "weekly": round((wk["Q"] or 0) / 6),
                    "order_value": round(order_value, 2),
                    "at_risk": round(risk, 2),
                    "risk_pct": round(100 * risk / order_value, 1)
                    if order_value else 0,
                    "causes": causes_by_model.get(m, [])})
    out.sort(key=lambda x: -x["at_risk"])
    return out


def _exposure(conn) -> dict[str, dict]:
    """At-risk value per DISTINCT sales order line across open causes.
    Causes often peg the same orders — summing per-cause figures would
    double-count, which gets absurd at vehicle prices."""
    best: dict[str, dict] = {}
    for c in db.rows(conn, "SELECT PEGGING, STATUS FROM ZCAUSE"):
        if c["STATUS"] in ("verified", "rejected"):
            continue
        for s in json.loads(c["PEGGING"] or "{}").get("sales", []):
            k = f"{s.get('vbeln')}/{s.get('posnr')}"
            v = s.get("value") or 0
            if k not in best or v > best[k]["value"]:
                best[k] = {"value": v, "qty": s.get("qty") or 0,
                           "matnr": s.get("matnr") or "",
                           "customer": s.get("customer") or ""}
    return best


def _avoidable_commitment(conn) -> tuple[float, int]:
    """Potential supply release, deduplicated when two engines flag one material."""
    by_material: dict[str, float] = {}
    supply_planner.ensure_table(conn)
    for r in db.rows(conn, "SELECT MATNR, VALUE_INR FROM ZSPLAN "
                           "WHERE STATUS='open' AND RTYPE='reduce'"):
        by_material[r["MATNR"]] = max(by_material.get(r["MATNR"], 0),
                                       r["VALUE_INR"] or 0)
    for r in db.rows(conn, "SELECT c.MATERIALS, a.PARAMS, a.VALUE_INR FROM ZACTION a "
                           "JOIN ZCAUSE c ON c.CAUSE_ID=a.CAUSE_ID "
                           "WHERE a.STATUS='pending_approval' "
                           "AND a.ACTION_TYPE='fix_safety_stock'"):
        mats = {op.get("matnr") for op in json.loads(r["PARAMS"] or "[]")
                if op.get("matnr")}
        if not mats:
            mats = set(json.loads(r["MATERIALS"] or "[]"))
        if not mats:
            continue
        value_each = (r["VALUE_INR"] or 0) / len(mats)
        for matnr in mats:
            by_material[matnr] = max(by_material.get(matnr, 0), value_each)
    return round(sum(by_material.values()), 2), len(by_material)


def _kpis(conn, inventory_state: dict | None = None) -> dict:
    excs = db.one(conn, "SELECT COUNT(*) AS N FROM MDTB WHERE AUSNR != ''")["N"]
    mats = db.one(conn, "SELECT COUNT(DISTINCT k.MATNR) AS N FROM MDTB t "
                        "JOIN MDKP k ON k.DTNUM=t.DTNUM WHERE t.AUSNR != ''")["N"]
    rev = round(sum(e["value"] for e in _exposure(conn).values()), 2)
    pend = db.one(conn, "SELECT COUNT(*) AS N FROM ZACTION "
                        "WHERE STATUS='pending_approval'")["N"]
    autos = db.one(conn, "SELECT COUNT(*) AS N FROM ZACTION "
                         "WHERE STATUS='auto_executed'")["N"]
    open_causes = [c for c in agent.causes_state(conn)
                   if c["status"] not in ("verified", "rejected")]
    inv = inventory_state or _inventory(conn)
    fallback_p1 = [d for d in inv.get("decisions", [])
                   if d["priority"] == "P1" and d["decision_queue"] == "protect_production"]
    p1 = sum(1 for c in open_causes if c["priority"] == "P1") if open_causes else len(fallback_p1)
    exposure = _exposure(conn)
    units = round(sum(e.get("qty") or 0 for e in exposure.values()), 1)
    shortage_dates = [db.dats(db.from_dats(inv["as_of"]) + timedelta(days=r["risk_shortfall_days"]))
                      for r in inv.get("rows", []) if r["risk_shortfall_days"] is not None]
    avoidable, avoidable_items = _avoidable_commitment(conn)
    return {"exceptions": excs, "materials": mats, "revenue_at_risk": rev,
            "pending": pend, "auto_executed": autos,
            "p1_risks": p1, "vehicle_units_at_risk": units,
            "earliest_shortage": min(shortage_dates) if shortage_dates else "",
            "avoidable_commitment": avoidable,
            "avoidable_items": avoidable_items,
            "review_complete": bool(open_causes), "data_as_of": inv.get("as_of", ""),
            "governance_mode": "approval_only"}


def _control_tower(conn, inventory_state: dict, supply_state: dict) -> dict:
    """Consolidated control-tower figures for the Inventory Management agent:
    avoidable order shortages, excess positions, and cancellable POs — each as
    a count AND a value so no tile ever shows a placeholder."""
    exposure = _exposure(conn)
    shortage_orders = len(exposure)
    shortage_units = round(sum(e.get("qty") or 0 for e in exposure.values()), 1)
    shortage_value = round(sum(e["value"] for e in exposure.values()), 2)

    open_reduce = [r for r in supply_state.get("recs", [])
                   if r["status"] == "open" and r["rtype"] == "reduce"]
    excess_matnrs = {r["matnr"] for r in inventory_state.get("rows", [])
                     if r["status"] == "excess"} | {r["matnr"] for r in open_reduce}
    excess_value, _n = _avoidable_commitment(conn)

    # POs the plan can safely cancel: distinct PO schedule lines inside open
    # "reduce" recommendations, valued at their still-open quantity
    po_lines: dict[tuple, float] = {}
    for rec in open_reduce:
        for op in rec.get("ops", []):
            if op.get("op") != "delete_schedule_line":
                continue
            key = (op.get("ebeln"), op.get("ebelp"))
            if key in po_lines or not key[0]:
                continue
            row = db.one(conn, """SELECT p.MATNR, p.NETPR,
                       SUM(e.MENGE - IFNULL(e.WEMNG, 0)) AS OPEN_QTY
                       FROM EKPO p JOIN EKET e ON e.EBELN=p.EBELN AND e.EBELP=p.EBELP
                       WHERE p.EBELN=? AND p.EBELP=? GROUP BY p.EBELN, p.EBELP""",
                         key)
            if row:
                price = row["NETPR"] or agent.price_of(conn, row["MATNR"], agent.PLANT)
                po_lines[key] = max(0.0, (row["OPEN_QTY"] or 0)) * price
    pos_to_cancel = len({k[0] for k in po_lines})
    pos_cancel_value = round(sum(po_lines.values()), 2)
    slow_dead = _slow_dead_stock(conn, inventory_state, supply_state)

    # sister-plant (depot) stock so the deep dive can show every network site
    depot_rows = []
    for r in db.rows(conn, """SELECT d.MATNR, SUM(d.LABST) AS QTY FROM MARD d
                              WHERE d.WERKS='1100' AND d.LABST > 0
                              GROUP BY d.MATNR ORDER BY d.MATNR"""):
        price = agent.price_of(conn, r["MATNR"], agent.PLANT)
        depot_rows.append({"matnr": r["MATNR"], "name": agent.maktx(conn, r["MATNR"]),
                           "qty": r["QTY"], "meins": _meins(conn, r["MATNR"]),
                           "value": round((r["QTY"] or 0) * price, 2)})
    total_units = round(sum(r["stock"] or 0 for r in inventory_state.get("rows", []))
                        + sum(r["qty"] or 0 for r in depot_rows), 1)
    return {
        "shortage_orders": shortage_orders, "shortage_units": shortage_units,
        "shortage_value": shortage_value,
        "excess_materials": len(excess_matnrs), "excess_value": excess_value,
        "pos_to_cancel": pos_to_cancel, "pos_cancel_value": pos_cancel_value,
        "slow_dead": slow_dead,
        "depot_rows": depot_rows, "network_units": total_units,
        "sites": [
            {"werks": agent.PLANT, "name": "Chakan vehicle plant",
             "materials": inventory_state.get("total", 0),
             "units": round(sum(r["stock"] or 0
                                for r in inventory_state.get("rows", [])), 1)},
            {"werks": "1100", "name": "Nashik plant depot",
             "materials": len(depot_rows),
             "units": round(sum(r["qty"] or 0 for r in depot_rows), 1)},
        ],
    }


SLOW_COVER_DAYS = 60      # stock beyond this many days of use is a slow mover
RETURN_WINDOW_DAYS = 90   # recent enough receipts can still go back to the vendor
LIQUIDATION_MIN_INR = 500_000   # below this, recovery rarely beats the effort


def _disposition_core(conn, matnr: str, stock: float, demand: float,
                      cover_days: float | None, safety: float,
                      incoming: float, value: float) -> dict | None:
    """Classify one stocked material as dead or slow-moving and pick its
    disposition. Returns None when the material moves normally."""
    if stock <= 0:
        return None
    dead = demand <= 0
    slow = not dead and cover_days is not None and cover_days > SLOW_COVER_DAYS
    if not dead and not slow:
        return None
    today = date.today()
    price = (value or 0) / stock if stock else 0
    tied = round(value, 2) if dead else round(max(0.0, stock - demand) * price, 2)
    last = db.one(conn, "SELECT MAX(BUDAT) AS D FROM EKBE "
                        "WHERE MATNR=? AND BEWTP='E'", (matnr,))
    last_receipt = last["D"] if last and last["D"] else ""
    age = (today - db.from_dats(last_receipt)).days if last_receipt else None
    vendor = supply_planner.last_vendor(conn, matnr)
    vendor_name = agent.vendor_name(conn, vendor) if vendor else ""
    daily = demand / mrp_engine.HORIZON_DAYS if demand > 0 else 0
    strategies: list[dict] = []
    if dead and age is not None and age <= RETURN_WINDOW_DAYS and vendor:
        rec_title = "Return to supplier"
        rec_reason = (f"No consumption planned in the past or next 60 days, and the "
                      f"last receipt from {vendor_name} landed only {age} days ago — "
                      f"negotiate a return before restocking fees grow.")
    elif dead and tied >= LIQUIDATION_MIN_INR:
        rec_title = "Markdown / liquidation review"
        rec_reason = (f"₹{tied:,.0f} is parked in an orphan SKU with no demand in "
                      f"the past or next 60 days"
                      + (f" and no receipt for {age} days" if age else "")
                      + ". Recovering even part of it beats holding cost.")
    elif dead:
        rec_title = "Write-off review"
        rec_reason = (f"An orphan SKU — no past or future demand — with only "
                      f"₹{tied:,.0f} at stake; carrying and count costs likely "
                      f"exceed any recovery.")
    else:
        # slow mover: the agent proposes optimisation plays instead of an exit
        if safety and daily and safety > 28 * daily:
            rec_title = "Right-size the safety buffer"
            rec_reason = (f"Safety stock of {safety:,.0f} is {safety / daily:,.0f} "
                          f"days of use — the buffer itself is manufacturing the "
                          f"excess. Correct the master data before touching supply.")
            strategies.append({"title": "Right-size the safety buffer",
                               "note": f"Cut EISBE from {safety:,.0f} towards "
                                       f"{28 * daily:,.0f} (≈4 weeks of use) and let "
                                       f"MRP absorb the surplus."})
        elif incoming > 0:
            rec_title = "Pause replenishment"
            rec_reason = (f"{cover_days:,.0f} days of cover on hand with "
                          f"{incoming:,.0f} more inbound — defer or trim the open "
                          f"supply before it deepens the pile.")
        else:
            rec_title = "Work the stock down"
            rec_reason = (f"{cover_days:,.0f} days of cover against a "
                          f"{SLOW_COVER_DAYS}-day norm and nothing inbound to stop — "
                          f"burn it down with the plays below.")
        if incoming > 0:
            strategies.append({"title": "Defer or trim open supply",
                               "note": f"{incoming:,.0f} units still inbound — push "
                                       f"dates out or cancel lines the plan proves "
                                       f"safe to drop."})
        strategies.append({"title": "Switch to lot-for-lot ordering",
                           "note": "Order to actual demand until cover normalises — "
                                   "stops the pile growing while it burns down."})
        strategies.append({"title": "Offer to the network first",
                           "note": "Publish the surplus to sister plants so any "
                                   "network demand consumes it before anyone buys."})
        if vendor_name:
            strategies.append({"title": "Move the buffer to consignment",
                               "note": f"Ask {vendor_name} to hold stock on "
                                       f"consignment / VMI — pay on consumption, "
                                       f"not on arrival."})
    return {"cls": "dead" if dead else "slow", "tied_value": tied,
            "last_receipt": last_receipt, "age_days": age, "vendor": vendor_name,
            "rec_title": rec_title, "rec_reason": rec_reason,
            "strategies": strategies[:3]}


def _slow_dead_stock(conn, inventory_state: dict, supply_state: dict) -> dict:
    """Dead and slow-moving stock review: orphan SKUs with no past or future
    demand, and slow movers with far more cover than the plan needs — each with
    a disposition or a set of AI optimisation plays."""
    in_liquidation = {r["matnr"] for r in supply_state.get("recs", [])
                     if r["status"] == "open" and r["rtype"] == "reduce"}
    items = []
    for row in inventory_state.get("rows", []):
        if row["matnr"] in in_liquidation:
            continue
        core = _disposition_core(conn, row["matnr"], row["stock"] or 0,
                                 row["demand"] or 0, row["cover_days"],
                                 row["safety"] or 0, row["incoming"] or 0,
                                 row["value"] or 0)
        if not core:
            continue
        items.append({
            "matnr": row["matnr"], "name": row["name"], "meins": row["meins"],
            "abc": row.get("abc"), "stock": row["stock"], "demand": row["demand"],
            "cover_days": row["cover_days"], "value": row["value"], **core,
        })
    items.sort(key=lambda x: -x["tied_value"])
    return {"items": items, "count": len(items),
            "dead_count": sum(1 for x in items if x["cls"] == "dead"),
            "slow_count": sum(1 for x in items if x["cls"] == "slow"),
            "capital": round(sum(x["tied_value"] for x in items), 2)}


def _materials(conn) -> list[dict]:
    return db.rows(conn, """
        SELECT m.MATNR, k.MAKTX, m.MTART, c.WERKS, c.DISMM, c.DISPO, c.BESKZ,
               c.EISBE, c.PLIFZ, c.STRGR
        FROM MARA m JOIN MAKT k ON k.MATNR = m.MATNR
        JOIN MARC c ON c.MATNR = m.MATNR
        ORDER BY m.MTART DESC, m.MATNR""")


# ---------------------------------------------------------------- daily digest

@app.get("/api/digest")
def daily_digest():
    conn = conn_()
    try:
        return _digest(conn)
    finally:
        conn.close()


def _inr(v: float) -> str:
    """Indian short money format for prose: ₹9.1 Cr / ₹57.5 L / ₹4,300."""
    v = v or 0
    if abs(v) >= 1e7:
        return f"₹{v / 1e7:,.1f} Cr"
    if abs(v) >= 1e5:
        return f"₹{v / 1e5:,.1f} L"
    return f"₹{v:,.0f}"


def _digest(conn) -> dict:
    """The morning briefing: audience-specific stories written from the live
    plan, each with the numbers, a narrative, and a chart."""
    inv = _inventory(conn)
    supply = supply_planner.state(conn)
    control = _control_tower(conn, inv, supply)
    k = _kpis(conn, inv)
    cfg = agent.get_config(conn)
    today_state = inv["today"]
    abc = inv["abc"]
    sd = control["slow_dead"]
    rows = inv["rows"]
    open_recs = [r for r in supply["recs"] if r["status"] == "open"]
    buys = [r for r in open_recs if r["rtype"] == "buy"]
    transfers = [r for r in open_recs if r["rtype"] == "transfer"]
    reduces = [r for r in open_recs if r["rtype"] == "reduce"]
    crit = [r for r in rows if r["status"] in ("critical", "below_safety")]
    covered = [r for r in crit if r["asn_covered"]]
    act = [r for r in crit if not r["asn_covered"]]
    lt = inv["lead_times"]
    _ensure_asns(conn)
    asns = db.rows(conn, "SELECT * FROM ZASN WHERE STATUS='in_transit' ORDER BY ETA")
    asn_units = sum(a["QTY"] or 0 for a in asns)
    healthy = inv["summary"].get("healthy") or 0

    def story(tag, headline, bullets, body, route, cta, chart=None):
        return {"tag": tag, "headline": headline, "bullets": bullets,
                "body": body, "route": route, "cta": cta, "chart": chart}

    leader = [
        story("Network health",
              f"{healthy} of {inv['total']} materials are on plan — "
              f"{_inr(control['shortage_value'])} of committed builds still recoverable",
              [f"{today_state['health_pct']:.0f}% of the portfolio is healthy against the current build plan",
               f"{k['p1_risks']} P1 production risks are in play; earliest projected shortage "
               + (db.pretty(k["earliest_shortage"]) if k["earliest_shortage"] else "none in horizon"),
               f"{len(covered)} of {len(crit)} projected dips are already covered by inbound shipments"],
              "The agents reviewed every material against the 60-day plan overnight. "
              f"{'Production exposure is concentrated in ' + ', '.join(r['name'] for r in act[:2]) + '.' if act else 'No uncovered production exposure remains.'} "
              "Where goods are already in transit, no action has been raised — attention goes only where a decision is needed.",
              "inventory", "Open the control tower",
              {"type": "donut", "title": "Portfolio health",
               "items": [{"label": "Healthy", "value": healthy, "tone": "ok"},
                         {"label": "Needs attention", "value": inv["total"] - healthy - len(crit), "tone": "warn"},
                         {"label": "Run-out risk", "value": len(crit), "tone": "danger"}]}),
        story("Working capital",
              f"{_inr((control['excess_value'] + sd['capital']))} can come back to the balance sheet",
              [f"{_inr(control['excess_value'])} releasable from overstock without breaching any target",
               f"{_inr(sd['capital'])} parked in {sd['count']} dead or slow-moving SKU(s)",
               f"{control['pos_to_cancel']} purchase order(s) worth {_inr(control['pos_cancel_value'])} can still be recalled"],
              "The Rebalance agent has a disposition for every idle position — supplier returns, "
              "markdowns, write-off reviews, and safe cancellations, each pre-checked so no material "
              "dips below its plan target.",
              "rebalance", "Review the move plan",
              {"type": "bars", "format": "money", "title": "Where the capital sits",
               "items": [{"label": "Overstock", "value": control["excess_value"], "tone": ""},
                         {"label": "Dead & slow stock", "value": sd["capital"], "tone": "danger"},
                         {"label": "Cancellable POs", "value": control["pos_cancel_value"], "tone": ""}]}),
        story("Governance",
              f"{k['auto_executed']} action(s) handled on autopilot · {k['pending']} awaiting a named approver",
              [f"Autopilot is {'ON — low-risk actions up to ' + _inr(cfg['max_auto_value_inr']) + ' run unattended' if cfg['auto_execute_enabled'] else 'OFF — every change waits for approval'}",
               f"{today_state['open_actions']} governed action(s) in the approval queue",
               "Every execution is verified against a fresh plan run and remains undoable"],
              "Nothing the agents did overnight bypassed governance: autonomous actions stayed inside "
              "the approved envelope, and everything else is queued with its named approver in the "
              "Resolution Hub.",
              "resolution", "Open the Resolution Hub", None),
    ]

    top_buys = sorted(buys, key=lambda r: -(r["value_inr"] or 0))[:4]
    vendors_lt = sorted([r for r in lt["rows"] if r["on_time_rate"] is not None],
                        key=lambda r: r["on_time_rate"])[:5]
    buyer = [
        story("Orders to place",
              f"{len(buys)} purchase order(s) ready to release — {_inr(sum(r['value_inr'] or 0 for r in buys))} of coverage",
              [f"{r['mat_name']}: {r['qty']:,.0f} {r['meins']} from {r['lifnr_name'] or 'preferred vendor'} by {db.pretty(r['order_by']) if r['order_by'] else 'today'}"
               for r in top_buys[:3]] or ["No purchase orders are waiting — supply matches the plan"],
              "Each draft already carries the reliability-ranked vendor, history-based lead time, and "
              "MOQ-correct quantity. Release them from the material workbench or let a peer pick them "
              "up in the hub.",
              "material", "Draft & release POs",
              {"type": "bars", "format": "money", "title": "Top buys by value",
               "items": [{"label": r["mat_name"], "value": r["value_inr"] or 0} for r in top_buys]} if top_buys else None),
        story("Supplier watch",
              f"{lt['counts'].get('at_risk', 0)} supplier relationship(s) at risk · {lt['planning_gaps']} master-data gap(s)",
              [f"{r['supplier']}: {r['on_time_rate']:.0f}% on time, ~{r['actual_days']:.0f}d actual vs {r['master_days']:.0f}d in SAP"
               for r in vendors_lt[:3]] or ["All tracked suppliers are delivering inside tolerance"],
              "Lead times are measured from goods receipts, not the master record. Where reality has "
              "drifted, the agent recommends the correction — and its PO drafts already plan with the "
              "real number.",
              "inventory", "See the network map",
              {"type": "bars", "format": "pct", "title": "On-time delivery rate",
               "items": [{"label": r["supplier"], "value": round(r["on_time_rate"], 0),
                          "tone": "danger" if r["on_time_rate"] < 75 else "warn" if r["on_time_rate"] < 90 else "ok"}
                         for r in vendors_lt]} if vendors_lt else None),
        story("Inbound today",
              f"{len(asns)} shipment(s) in transit — {asn_units:,.0f} units on the road",
              [f"{today_state['receipts_due_7d']} receipt(s) due in the next 7 days; {today_state['overdue_receipts']} overdue",
               f"{len(covered)} in-transit shipment(s) fully cover a projected shortage — no expedite needed",
               f"Next arrivals: " + ", ".join(f"{a['ASN_ID']} ({db.pretty(a['ETA'])})" for a in asns[:3]) if asns else "No active shipping notices"],
              "Track the trucks, not the exceptions: where an ASN covers a dip the agent has already "
              "stood down the alarm, so chasing is reserved for receipts that are genuinely late.",
              "inventory", "Open run-out risk",
              {"type": "bars", "format": "num", "title": "Units in transit by ETA",
               "items": [{"label": f"{a['ASN_ID']} · {db.pretty(a['ETA'])}", "value": a["QTY"] or 0, "tone": "ok"}
                         for a in asns[:5]]} if asns else None),
    ]

    worst = sorted(act, key=lambda r: (r["risk_shortfall_days"] if r["risk_shortfall_days"] is not None else 999))[:4]
    planner = [
        story("Shortage outlook",
              (f"Attention: {len(act)} material(s) still run short without a decision"
               if act else "No unresolved shortages inside the 60-day horizon"),
              [f"{r['name']}: bottoms out at {r['min_projected']:,.0f} {r['meins']}"
               + (f" in {r['risk_shortfall_days']} day(s)" if r["risk_shortfall_days"] is not None else "")
               for r in worst[:3]] or [f"All {len(crit)} projected dips are covered by stock, supply, or in-transit ASNs"],
              f"Of {len(crit)} projected dips, {len(covered)} are already covered by inbound shipments. "
              "The rest have a prepared fix — a transfer where the network holds stock, a PO draft "
              "where it doesn't — one approval away in the hub.",
              "inventory", "Open run-out risk",
              {"type": "bars", "format": "num", "title": "Deepest projected shortfall",
               "items": [{"label": r["name"], "value": round(max(0, -(r["min_projected"] or 0))),
                          "tone": "danger"} for r in worst]} if worst else None),
        story("Coverage by ABC class",
              " · ".join(f"{abc[c]['materials'] - abc[c]['at_risk']}/{abc[c]['materials']} class-{c} covered"
                         for c in ("A", "B", "C")),
              [f"Class {c}: {abc[c]['at_risk']} of {abc[c]['materials']} flagged — {_inr(abc[c]['value_at_risk'])} of stock at risk"
               for c in ("A", "B", "C")],
              "The Pareto view keeps effort where it pays: an A-class flag outweighs a shelf of C-class "
              "noise. Use the ABC chips in the Projection explorer to focus the board the same way.",
              "inventory", "Filter by ABC",
              {"type": "stack", "title": "Covered vs flagged by class",
               "items": [{"label": f"Class {c}", "ok": abc[c]["materials"] - abc[c]["at_risk"],
                          "risk": abc[c]["at_risk"]} for c in ("A", "B", "C")]}),
        story("Moves & dispositions",
              f"{len(transfers)} transfer(s), {len(reduces)} liquidation(s), {sd['count']} disposition review(s) open",
              [f"Internal transfers beat vendor lead time on {len(transfers)} material(s)" if transfers else "No transfers pending",
               f"{_inr(sum(r['value_inr'] or 0 for r in reduces))} in safe cancellations queued" if reduces else "No cancellations queued",
               f"Dead-stock dispositions: " + ", ".join(sorted({x['rec_title'] for x in sd['items']})) if sd["items"] else "No dead stock on the books"],
              "Every move is pre-checked against demand, transit and safety stock; every disposition "
              "names its exit route. Approve, edit, or hand to a peer.",
              "rebalance", "Open the Rebalance agent",
              {"type": "bars", "format": "money", "title": "Capital by lever",
               "items": [{"label": "Liquidations", "value": sum(r["value_inr"] or 0 for r in reduces)},
                         {"label": "Dead-stock review", "value": sd["capital"], "tone": "danger"},
                         {"label": "Transfers (value protected)", "value": sum(r["value_inr"] or 0 for r in transfers), "tone": "ok"}]}),
    ]

    return {
        "date": date.today().strftime("%A, %d %B %Y"),
        "as_of": inv["as_of"], "generated": agent.now_ts(),
        "audiences": {
            "leader": {"label": "For Leadership", "stories": leader},
            "buyer": {"label": "For Buyers", "stories": buyer},
            "planner": {"label": "For Planners", "stories": planner},
        },
    }


# ---------------------------------------------------------------- supply planner

@app.get("/api/supply/state")
def supply_state():
    conn = conn_()
    try:
        return supply_planner.state(conn)
    finally:
        conn.close()


@app.post("/api/supply/plan")
def supply_plan():
    conn = conn_()
    try:
        summary = supply_planner.generate_plan(conn)
        return {"summary": summary, **supply_planner.state(conn)}
    finally:
        conn.close()


class ReleaseBody(BaseModel):
    actor: str = "Buyer"
    qty: float | None = None
    eindt: str | None = None


class DeclineBody(BaseModel):
    actor: str = "Buyer"
    reason: str


@app.post("/api/supply/recs/{rec_id}/release")
def supply_release(rec_id: str, body: ReleaseBody):
    conn = conn_()
    try:
        result = supply_planner.release_rec(conn, rec_id, body.actor,
                                            body.qty, body.eindt)
        return {"result": result, **supply_planner.state(conn)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


@app.post("/api/supply/recs/{rec_id}/decline")
def supply_decline(rec_id: str, body: DeclineBody):
    conn = conn_()
    try:
        supply_planner.decline_rec(conn, rec_id, body.actor, body.reason)
        return supply_planner.state(conn)
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


@app.post("/api/supply/recs/{rec_id}/undo")
def supply_undo(rec_id: str, body: ReleaseBody):
    conn = conn_()
    try:
        supply_planner.undo_rec(conn, rec_id, body.actor)
        return supply_planner.state(conn)
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


# ---------------------------------------------------------------- AI PO draft

@app.get("/api/materials/{matnr}/po-draft")
def po_draft(matnr: str):
    conn = conn_()
    try:
        return supply_planner.draft_po(conn, matnr)
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


class PoCreateBody(BaseModel):
    actor: str = "Material planner"
    qty: float
    eindt: str | None = None


@app.post("/api/materials/{matnr}/po-create")
def po_create(matnr: str, body: PoCreateBody):
    conn = conn_()
    try:
        result = supply_planner.create_po_from_draft(conn, matnr, body.actor,
                                                     body.qty, body.eindt)
        return {"result": result, **supply_planner.state(conn)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


# ---------------------------------------------------------------- supplier desk

class SdApproveBody(BaseModel):
    actor: str = "Buyer"
    draft: dict | None = None


class SdRejectBody(BaseModel):
    actor: str = "Buyer"
    reason: str


class SdActorBody(BaseModel):
    actor: str = "Buyer"


@app.post("/api/supply/recs/{rec_id}/draft-case")
def rec_draft_case(rec_id: str):
    """Hand-off from the Rebalance Agent: document one recommendation in the
    Supplier Desk — a PO draft for buys, a rebalance memo for moves/trims."""
    conn = conn_()
    try:
        case_id = supplier_desk.draft_rec_case(conn, rec_id)
        return {"case_id": case_id, "state": supplier_desk.state(conn)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


@app.post("/api/materials/{matnr}/po-case")
def material_po_case(matnr: str):
    """One-click hand-off from the material workbench: open (or reuse) a
    Supplier Desk create_po case for this material, sourcing options scored."""
    conn = conn_()
    try:
        case_id = supplier_desk.draft_po_case(conn, matnr)
        return {"case_id": case_id, "state": supplier_desk.state(conn)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


@app.get("/api/commitments/state")
def commitments_state():
    """Agent 05 · Commitment Monitor: ledger, breach radar and scoreboard."""
    conn = conn_()
    try:
        return commitment_monitor.state(conn)
    finally:
        conn.close()


@app.post("/api/commitments/{ebeln}/{ebelp}/case")
def commitment_case(ebeln: str, ebelp: str):
    """One-click hand-off: pre-emptive delivery-recovery case in the
    Outreach Desk for a schedule line the agent predicts will break."""
    conn = conn_()
    try:
        case_id = commitment_monitor.draft_breach_case(conn, ebeln, ebelp)
        return {"case_id": case_id, "state": supplier_desk.state(conn)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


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


# ---------------------------------------------------------------- network map

# city -> (lat, lon); the map is a schematic with true relative geography
CITY_GEO = {
    "Pune": (18.52, 73.86), "Chakan": (18.76, 73.84),
    "Hyderabad": (17.38, 78.48), "Coimbatore": (11.02, 76.97),
    "Rajkot": (22.30, 70.80), "Noida": (28.57, 77.32),
    "Ludhiana": (30.90, 75.85), "Chennai": (13.08, 80.27),
    "Bengaluru": (12.97, 77.59), "Indore": (22.72, 75.86),
    "Hosur": (12.74, 77.83), "Gurugram": (28.46, 77.03),
    "Aurangabad": (19.88, 75.34), "Kolhapur": (16.70, 74.24),
    "Nashik": (20.00, 73.79),
}


@app.get("/api/network")
def network():
    conn = conn_()
    try:
        return _network(conn)
    finally:
        conn.close()


def _network(conn) -> dict:
    inv = _inventory(conn)
    today_s = db.dats(date.today())

    plant = {"kind": "plant", "id": agent.PLANT, "name": "Chakan vehicle plant",
             "city": "Chakan", "geo": CITY_GEO["Chakan"], "summary": inv["summary"],
             "total": inv["total"],
             "attention": inv["total"] - (inv["summary"].get("healthy") or 0),
             "products": [{"matnr": r["matnr"], "name": r["name"],
                           "status": r["status"], "buckets": r["buckets"],
                           "cause_id": r["cause_id"]}
                          for r in inv["rows"]]}

    # Nashik (1100): stock-holding sister plant — what could be transferred
    chakan_rows = db.rows(conn, """
        SELECT d.MATNR, SUM(d.LABST) AS QTY FROM MARD d
        WHERE d.WERKS='1100' AND d.LABST > 0 GROUP BY d.MATNR""")
    chakan = {"kind": "warehouse", "id": "1100", "name": "Nashik plant depot",
              "city": "Nashik", "geo": CITY_GEO["Nashik"],
              "stock": [{"matnr": r["MATNR"], "name": agent.maktx(conn, r["MATNR"]),
                         "qty": r["QTY"]} for r in chakan_rows]}
    sto_pending = db.one(conn, """SELECT COUNT(*) AS N FROM ZACTION
        WHERE ACTION_TYPE='create_sto' AND STATUS IN ('proposed','pending_approval')""")["N"] > 0

    vendors = []
    for v in db.rows(conn, "SELECT * FROM LFA1 ORDER BY LIFNR"):
        vendor_lt = [r for r in inv["lead_times"]["rows"] if r["lifnr"] == v["LIFNR"]]
        actual_lt = [r["actual_days"] for r in vendor_lt if r["actual_days"] is not None]
        planned_lt = [r["master_days"] for r in vendor_lt if r["master_days"]]
        otd = [r["on_time_rate"] for r in vendor_lt if r["on_time_rate"] is not None]
        pos = db.rows(conn, """
            SELECT DISTINCT k.EBELN, p.MATNR, e.EINDT FROM EKKO k
            JOIN EKPO p ON p.EBELN=k.EBELN
            JOIN EKET e ON e.EBELN=p.EBELN AND e.EBELP=p.EBELP
            WHERE k.LIFNR=? AND IFNULL(p.LOEKZ,'')='' AND IFNULL(p.ELIKZ,'')=''
              AND (e.MENGE - IFNULL(e.WEMNG,0)) > 0
            ORDER BY e.EINDT""", (v["LIFNR"],))
        late_nrs = {r["DELNR"] for r in db.rows(conn, """
            SELECT DISTINCT t.DELNR FROM MDTB t JOIN EKKO k ON k.EBELN=t.DELNR
            WHERE k.LIFNR=? AND t.DELKZ IN ('BE','U1')
              AND t.AUSNR IN ('07','10')""", (v["LIFNR"],))}
        vendors.append({
            "kind": "vendor", "id": v["LIFNR"], "name": v["NAME1"],
            "city": v["ORT01"], "geo": CITY_GEO.get(v["ORT01"], CITY_GEO["Pune"]),
            "open_pos": len({p["EBELN"] for p in pos}), "late_pos": len(late_nrs),
            "lead_time": {
                "planned_days": round(sum(planned_lt) / len(planned_lt), 1) if planned_lt else None,
                "actual_days": round(sum(actual_lt) / len(actual_lt), 1) if actual_lt else None,
                "on_time_rate": round(sum(otd) / len(otd), 1) if otd else None,
                "materials": len(vendor_lt),
                "at_risk": sum(1 for r in vendor_lt if r["status"] == "at_risk"),
            },
            "pos": [{"ebeln": p["EBELN"], "matnr": p["MATNR"],
                     "name": agent.maktx(conn, p["MATNR"]), "eindt": p["EINDT"],
                     "late": p["EBELN"] in late_nrs or p["EINDT"] < today_s}
                    for p in pos[:6]]})

    # customer exposure over distinct at-risk orders (no double counting)
    exposure: dict[str, dict] = {}
    for key, e in _exposure(conn).items():
        if not e["customer"]:
            continue
        agg = exposure.setdefault(e["customer"], {"value": 0.0, "orders": set()})
        agg["value"] += e["value"]
        agg["orders"].add(key.split("/")[0])
    customers = []
    for k in db.rows(conn, "SELECT * FROM KNA1 ORDER BY KUNNR"):
        exp = exposure.get(k["NAME1"], {"value": 0.0, "orders": set()})
        n_orders = db.one(conn, "SELECT COUNT(*) AS N FROM VBAK WHERE KUNNR=?",
                          (k["KUNNR"],))["N"]
        customers.append({
            "kind": "customer", "id": k["KUNNR"], "name": k["NAME1"],
            "city": k["ORT01"], "geo": CITY_GEO.get(k["ORT01"], CITY_GEO["Pune"]),
            "revenue_at_risk": round(exp["value"], 2),
            "orders_at_risk": len([o for o in exp["orders"] if o]),
            "orders_open": n_orders})

    lanes = [{"frm": v["id"], "to": agent.PLANT, "kind": "supply",
              "late": v["late_pos"] > 0} for v in vendors]
    if chakan["stock"]:
        lanes.append({"frm": "1100", "to": agent.PLANT, "kind": "sto",
                      "active": sto_pending})
    lanes += [{"frm": agent.PLANT, "to": c["id"], "kind": "sales",
               "at_risk": c["revenue_at_risk"] > 0} for c in customers]

    return {"plant": plant, "warehouse": chakan, "vendors": vendors,
            "customers": customers, "lanes": lanes, "sto_pending": sto_pending}


# ---------------------------------------------------------------- agent scan (SSE)

@app.post("/api/agent/scan")
@app.get("/api/agent/scan")
def scan_stream():
    def gen():
        conn = conn_()
        it = agent.scan(conn)
        try:
            for ev in it:
                yield f"data: {json.dumps(ev)}\n\n"
                if ev["type"] in ("narration", "status", "card"):
                    time.sleep(NARRATION_DELAY)
                if ev["type"] == "reasoning":
                    pass  # frontend types it out client-side
            # One daily review produces both the risk diagnosis and a governed
            # supply proposal.  They remain separate engines internally but are
            # one planner workflow in the product.
            summary = supply_planner.generate_plan(conn)
            yield f"data: {json.dumps({'type': 'supply', 'summary': summary, **supply_planner.state(conn)})}\n\n"
            yield f"data: {json.dumps({'type': 'kpi', 'kpis': _kpis(conn)})}\n\n"
            yield f"data: {json.dumps({'type': 'brief', 'text': _network_brief(conn)})}\n\n"
        except GeneratorExit:
            # client disconnected mid-stream (tab closed / navigation): finish
            # the scan cycle anyway so the board is never left half-written
            for _ in it:
                pass
            supply_planner.generate_plan(conn)
            raise
        finally:
            conn.close()
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


def _network_brief(conn) -> str:
    """Morning network brief for the review overlay: an analyst's paragraph
    composed from the freshly-reviewed plan (every number is live)."""
    inv = _inventory(conn)
    t, li = inv["today"], inv["line_impact"]
    pieces = [f"I reviewed all {t['total_parts']} materials against today's "
              f"build plan: {t['healthy_parts']} are healthy, "
              f"{t['attention_parts']} need attention"
              + (f" and {t['critical_parts']} can run short." if t["critical_parts"]
                 else ".")]
    if li["days_to_line_stop"] is not None:
        when = ("today" if li["days_to_line_stop"] == 0
                else f"in {li['days_to_line_stop']} day"
                     f"{'s' if li['days_to_line_stop'] != 1 else ''}")
        pieces.append(f"Left alone, the first build line stops {when}, with "
                      f"₹{li['revenue_blocked']:,.0f} of committed sales blocked "
                      f"across {li['sales_lines']} order lines.")
    else:
        pieces.append("No build line stops inside the 60-day horizon.")
    worst = next((r for r in inv["rows"] if r["status"] in
                  ("critical", "below_safety")), None)
    if worst:
        pieces.append(f"The sharpest risk is {worst['name']}"
                      + (": an inbound shipment already covers the dip, so no "
                         "expedite is needed." if worst["asn_covered"] else
                         f" — projected to breach in "
                         f"{worst['risk_shortfall_days'] if worst['risk_shortfall_days'] is not None else worst['risk_buffer_days']} "
                         f"day(s); the fix is drafted."))
    if t["open_actions"]:
        pieces.append(f"{t['open_actions']} governed action"
                      f"{'s are' if t['open_actions'] != 1 else ' is'} waiting for "
                      "a named approver — nothing executes without you.")
    else:
        pieces.append("No SAP writes are pending; the board is clean.")
    return " ".join(pieces)


# ---------------------------------------------------------------- fix preview

@app.post("/api/actions/{action_id}/preview")
def preview_action(action_id: str):
    conn = conn_()
    try:
        return _preview(conn, action_id)
    finally:
        conn.close()


def _preview(conn, action_id: str) -> dict:
    """Simulate a pending fix and return projected stock before vs after, per
    affected material. All changes happen inside the open transaction and are
    rolled back — nothing persists."""
    a = db.one(conn, "SELECT * FROM ZACTION WHERE ACTION_ID=?", (action_id,))
    if not a:
        raise HTTPException(404, f"unknown action {action_id}")
    cause = db.one(conn, "SELECT * FROM ZCAUSE WHERE CAUSE_ID=?", (a["CAUSE_ID"],))
    ops = json.loads(a["PARAMS"] or "[]")
    mats = {cl["matnr"] for cl in json.loads(cause["EXCEPTIONS"] or "[]")} if cause else set()
    mats |= {op["matnr"] for op in ops if op.get("matnr")}
    matlist = [(m, agent.PLANT) for m in sorted(mats)]
    today = date.today()
    before = mrp_engine.run_mrp(conn, materials=matlist, today=today, persist=False)
    try:
        for op in ops:
            agent.apply_op(conn, dict(op), today)
        after = mrp_engine.run_mrp(conn, materials=matlist, today=today, persist=False)
    finally:
        conn.rollback()   # preview only — nothing persists
    out = []
    for m, w in matlist:
        b, aft = before.get((m, w)), after.get((m, w))
        if not b or not aft:
            continue
        out.append({"matnr": m, "name": agent.maktx(conn, m),
                    "meins": _meins(conn, m), "safety": b["eisbe"],
                    "before": _phys_series(b, today),
                    "after": _phys_series(aft, today),
                    "before_min": round(b["min_physical"], 1),
                    "after_min": round(aft["min_physical"], 1),
                    "exc_before": len(b["exceptions"]),
                    "exc_after": len(aft["exceptions"])})
    return {"action_id": action_id, "cause_id": a["CAUSE_ID"],
            "title": a["TITLE"], "value_inr": a["VALUE_INR"] or 0,
            "materials": out,
            "exc_before": sum(x["exc_before"] for x in out),
            "exc_after": sum(x["exc_after"] for x in out)}


def _phys_series(res: dict, today: date) -> list[dict]:
    """Projected physical balance as (date, balance) event points."""
    bal = res["stock"]
    pts = [{"d": db.dats(today), "b": round(bal, 1)}]
    for el in res["elements"]:
        if el["delkz"] in ("WB", "SH"):
            continue
        bal += el["qty"]
        pts.append({"d": el["date"], "b": round(bal, 1)})
    return pts


def _meins(conn, matnr: str) -> str:
    r = db.one(conn, "SELECT MEINS FROM MARA WHERE MATNR=?", (matnr,))
    return r["MEINS"] if r else ""


# ---------------------------------------------------------------- actions

class ApproveBody(BaseModel):
    actor: str = "Planner"
    edited_ops: list | None = None


class RejectBody(BaseModel):
    actor: str = "Planner"
    reason: str


@app.post("/api/actions/{action_id}/approve")
def approve(action_id: str, body: ApproveBody):
    conn = conn_()
    try:
        v = agent.approve_action(conn, action_id, body.actor, body.edited_ops)
        return {"ok": True, "verify": v, "cause": _cause_of_action(conn, action_id),
                "queue": agent.queue_state(conn), "kpis": _kpis(conn),
                "log": agent.log_state(conn)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


@app.post("/api/actions/{action_id}/reject")
def reject(action_id: str, body: RejectBody):
    conn = conn_()
    try:
        agent.reject_action(conn, action_id, body.actor, body.reason)
        return {"ok": True, "cause": _cause_of_action(conn, action_id),
                "queue": agent.queue_state(conn), "kpis": _kpis(conn),
                "log": agent.log_state(conn)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


@app.post("/api/actions/{action_id}/undo")
def undo(action_id: str, body: ApproveBody):
    conn = conn_()
    try:
        agent.undo_action(conn, action_id, body.actor)
        return {"ok": True, "cause": _cause_of_action(conn, action_id),
                "queue": agent.queue_state(conn), "kpis": _kpis(conn),
                "log": agent.log_state(conn)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


def _cause_of_action(conn, action_id: str) -> dict:
    a = db.one(conn, "SELECT CAUSE_ID FROM ZACTION WHERE ACTION_ID=?", (action_id,))
    return agent.public_cause(conn, a["CAUSE_ID"]) if a else {}


# ---------------------------------------------------------------- MD04 drill-down

def _material_usage(conn, matnr: str, werks: str = agent.PLANT) -> list[dict]:
    """Explode the BOM upward and return every finished vehicle using a part."""
    frontier = [(matnr, 1.0, [matnr])]
    models: dict[str, dict] = {}
    guard = 0
    while frontier and guard < 500:
        child, child_qty, path = frontier.pop(0)
        guard += 1
        parents = db.rows(conn, """SELECT m.MATNR AS PARENT, s.MENGE,
                                      COALESCE(k.BMENG, 1) AS BMENG, a.MTART
                               FROM MAST m JOIN STPO s ON s.STLNR=m.STLNR
                               LEFT JOIN STKO k ON k.STLNR=m.STLNR AND k.STLAL=m.STLAL
                               JOIN MARA a ON a.MATNR=m.MATNR
                               WHERE m.WERKS=? AND s.IDNRK=?""", (werks, child))
        for row in parents:
            parent = row["PARENT"]
            if parent in path:
                continue
            qty = child_qty * (row["MENGE"] or 0) / (row["BMENG"] or 1)
            next_path = path + [parent]
            if row["MTART"] == "FERT":
                existing = models.get(parent)
                if existing:
                    existing["qty_per_vehicle"] += qty
                    continue
                customers = [r["NAME1"] for r in db.rows(conn, """SELECT DISTINCT n.NAME1
                    FROM VBAP p JOIN VBAK v ON v.VBELN=p.VBELN
                    JOIN KNA1 n ON n.KUNNR=v.KUNNR
                    WHERE p.MATNR=? AND IFNULL(p.ABGRU,'')=''""", (parent,))]
                demand = db.one(conn, """SELECT SUM(e.WMENG) AS Q FROM VBEP e
                    JOIN VBAP p ON p.VBELN=e.VBELN AND p.POSNR=e.POSNR
                    WHERE p.MATNR=? AND IFNULL(p.ABGRU,'')=''""", (parent,))
                models[parent] = {
                    "matnr": parent, "name": agent.maktx(conn, parent),
                    "qty_per_vehicle": round(qty, 3),
                    "via": [agent.maktx(conn, p) for p in next_path[1:-1]],
                    "customers": customers,
                    "weekly_build": round((demand["Q"] or 0) / 6, 1) if demand else 0,
                }
            else:
                frontier.append((parent, qty, next_path))
    return sorted(models.values(), key=lambda m: (-m["weekly_build"], m["matnr"]))


def _material_bom(conn, matnr: str, werks: str = agent.PLANT) -> dict:
    """Downward BOM explosion plus direct where-used parents for one material."""
    def explode(parent: str, depth: int, seen: frozenset) -> list[dict]:
        if depth > 4 or parent in seen:
            return []
        rows = db.rows(conn, """SELECT s.IDNRK, s.MENGE, s.MEINS FROM MAST m
            JOIN STPO s ON s.STLNR=m.STLNR
            WHERE m.MATNR=? AND m.WERKS=? ORDER BY s.POSNR""", (parent, werks))
        out = []
        for r in rows:
            child = r["IDNRK"]
            mara = db.one(conn, "SELECT MTART, MEINS FROM MARA WHERE MATNR=?",
                          (child,)) or {}
            st = db.one(conn, "SELECT SUM(LABST) AS L FROM MARD WHERE MATNR=? "
                              "AND WERKS=?", (child, werks)) or {}
            node = {"matnr": child, "name": agent.maktx(conn, child),
                    "mtart": mara.get("MTART", ""),
                    "qty_per": round(r["MENGE"] or 0, 3),
                    "meins": r["MEINS"] or mara.get("MEINS", "ST"),
                    "stock": round(st.get("L") or 0, 1)}
            if node["mtart"] == "ROH":
                lifnr = supply_planner.last_vendor(conn, child)
                node["supplier"] = agent.vendor_name(conn, lifnr) if lifnr else ""
            node["children"] = explode(child, depth + 1, seen | {parent})
            out.append(node)
        return out

    def where_used(child: str, depth: int, path: frozenset) -> list[dict]:
        """Upward hierarchy: every BOM parent of `child`, recursively to FERT."""
        if depth > 4:
            return []
        rows = db.rows(conn, """SELECT m.MATNR, s.MENGE, a.MTART FROM MAST m
            JOIN STPO s ON s.STLNR=m.STLNR JOIN MARA a ON a.MATNR=m.MATNR
            WHERE m.WERKS=? AND s.IDNRK=? ORDER BY a.MTART, m.MATNR""",
                       (werks, child))
        out = []
        for r in rows:
            parent = r["MATNR"]
            if parent in path:
                continue
            node = {"matnr": parent, "name": agent.maktx(conn, parent),
                    "mtart": r["MTART"], "qty_per": round(r["MENGE"] or 0, 3),
                    "children": []}
            if r["MTART"] == "FERT":
                demand = db.one(conn, """SELECT SUM(e.WMENG) AS Q FROM VBEP e
                    JOIN VBAP p ON p.VBELN=e.VBELN AND p.POSNR=e.POSNR
                    WHERE p.MATNR=? AND IFNULL(p.ABGRU,'')=''""", (parent,))
                node["weekly_build"] = round((demand["Q"] or 0) / 6, 1) \
                    if demand else 0
            else:
                node["children"] = where_used(parent, depth + 1, path | {parent})
            out.append(node)
        return out

    parents = db.rows(conn, """SELECT m.MATNR, s.MENGE, a.MTART FROM MAST m
        JOIN STPO s ON s.STLNR=m.STLNR JOIN MARA a ON a.MATNR=m.MATNR
        WHERE m.WERKS=? AND s.IDNRK=? ORDER BY a.MTART, m.MATNR""", (werks, matnr))
    return {
        "components": explode(matnr, 0, frozenset()),
        "where_used": where_used(matnr, 0, frozenset({matnr})),
        "parents": [{"matnr": p["MATNR"], "name": agent.maktx(conn, p["MATNR"]),
                     "mtart": p["MTART"], "qty_per": round(p["MENGE"] or 0, 3)}
                    for p in parents],
    }


def _production_plan_vs_actual(conn, matnr: str, werks: str,
                               marc: dict) -> dict | None:
    """Plan adherence for in-house materials: promised production-order finish
    (AFKO.GLTRP) versus the actual completion posting (AFPO.LTRMI)."""
    closed = db.rows(conn, """SELECT k.AUFNR, k.GSTRP, k.GLTRP, p.PSMNG,
               p.WEMNG, p.LTRMI FROM AFKO k JOIN AFPO p ON p.AUFNR=k.AUFNR
        WHERE k.PLNBEZ=? AND p.PWERK=? AND p.ELIKZ='X'
          AND IFNULL(p.LTRMI,'') != '' ORDER BY p.LTRMI DESC""", (matnr, werks))
    if not closed:
        return None
    receipts, deltas, cycles = [], [], []
    qty_planned = qty_received = on_time = 0.0
    for r in closed:
        delta = (db.from_dats(r["LTRMI"]) - db.from_dats(r["GLTRP"])).days \
            if r["GLTRP"] else None
        cycle = (db.from_dats(r["LTRMI"]) - db.from_dats(r["GSTRP"])).days \
            if r["GSTRP"] else None
        if delta is not None:
            deltas.append(delta)
            if delta <= 0:
                on_time += 1
        if cycle is not None:
            cycles.append(cycle)
        qty_planned += r["PSMNG"] or 0
        qty_received += r["WEMNG"] or 0
        receipts.append({
            "ebeln": r["AUFNR"], "lifnr": werks,
            "supplier": "Chakan in-house assembly",
            "ordered": r["GSTRP"] or "", "promised": r["GLTRP"] or "",
            "received": r["LTRMI"], "delta_days": delta, "lead_days": cycle,
            "qty_planned": round(r["PSMNG"] or 0, 1),
            "qty_received": round(r["WEMNG"] or 0, 1)})
    dzeit = float(marc.get("DZEIT") or 0)
    actual = statistics.median(cycles) if cycles else None
    line = {
        "lifnr": werks, "supplier": "Chakan in-house assembly",
        "receipts": len(receipts), "planned_days": dzeit,
        "actual_days": round(actual, 1) if actual is not None else None,
        "variance_days": round(actual - dzeit, 1)
        if actual is not None and dzeit else None,
        "on_time_pct": round(100 * on_time / len(deltas)) if deltas else None,
        "avg_slip_days": round(sum(deltas) / len(deltas), 1) if deltas else None,
        "qty_planned": round(qty_planned, 1),
        "qty_received": round(qty_received, 1),
        "last_receipt": receipts[0]["received"] if receipts else ""}
    summary = {
        "beskz": marc.get("BESKZ", ""), "planned_days": dzeit,
        "actual_days": line["actual_days"],
        "on_time_pct": line["on_time_pct"], "receipts": len(receipts),
        "qty_planned": round(qty_planned, 1),
        "qty_received": round(qty_received, 1),
        "fill_pct": round(100 * qty_received / qty_planned)
        if qty_planned else None,
    }
    return {"mode": "production", "summary": summary, "suppliers": [line],
            "receipts": receipts[:14]}


def _plan_vs_actual(conn, matnr: str, werks: str = agent.PLANT) -> dict:
    """Supplier promise-keeping for one material: EKET planned dates and
    quantities versus EKBE goods-receipt reality, per supplier and per receipt.
    In-house materials report production-order plan adherence instead."""
    marc = db.one(conn, "SELECT BESKZ, PLIFZ, DZEIT FROM MARC "
                        "WHERE MATNR=? AND WERKS=?", (matnr, werks)) or {}
    planned_days = float(marc.get("PLIFZ") or 0)
    recs = db.rows(conn, """
        SELECT b.EBELN, b.BUDAT, b.MENGE AS RCV, k.LIFNR, k.BEDAT,
               (SELECT MIN(e.EINDT) FROM EKET e
                 WHERE e.EBELN=b.EBELN AND e.EBELP=b.EBELP) AS EINDT,
               (SELECT SUM(e.MENGE) FROM EKET e
                 WHERE e.EBELN=b.EBELN AND e.EBELP=b.EBELP) AS PLN
        FROM EKBE b JOIN EKKO k ON k.EBELN=b.EBELN
        WHERE b.MATNR=? AND b.WERKS=? AND b.BEWTP='E' AND k.LIFNR != ''
        ORDER BY b.BUDAT DESC""", (matnr, werks))
    receipts, by_vendor = [], {}
    for r in recs:
        delta = (db.from_dats(r["BUDAT"]) - db.from_dats(r["EINDT"])).days \
            if r["EINDT"] and r["BUDAT"] else None
        lead = (db.from_dats(r["BUDAT"]) - db.from_dats(r["BEDAT"])).days \
            if r["BEDAT"] and r["BUDAT"] else None
        receipts.append({
            "ebeln": r["EBELN"], "lifnr": r["LIFNR"],
            "supplier": agent.vendor_name(conn, r["LIFNR"]),
            "ordered": r["BEDAT"] or "", "promised": r["EINDT"] or "",
            "received": r["BUDAT"] or "", "delta_days": delta, "lead_days": lead,
            "qty_planned": round(r["PLN"] or 0, 1),
            "qty_received": round(r["RCV"] or 0, 1)})
        s = by_vendor.setdefault(r["LIFNR"], {
            "leads": [], "deltas": [], "on_time": 0, "n": 0,
            "qty_planned": 0.0, "qty_received": 0.0, "last": ""})
        s["n"] += 1
        if lead is not None:
            s["leads"].append(lead)
        if delta is not None:
            s["deltas"].append(delta)
            if delta <= 0:
                s["on_time"] += 1
        s["qty_planned"] += r["PLN"] or 0
        s["qty_received"] += r["RCV"] or 0
        s["last"] = max(s["last"], r["BUDAT"] or "")
    suppliers = []
    for lifnr, s in by_vendor.items():
        actual = statistics.median(s["leads"]) if s["leads"] else None
        suppliers.append({
            "lifnr": lifnr, "supplier": agent.vendor_name(conn, lifnr),
            "receipts": s["n"], "planned_days": planned_days,
            "actual_days": round(actual, 1) if actual is not None else None,
            "variance_days": round(actual - planned_days, 1)
            if actual is not None and planned_days else None,
            "on_time_pct": round(100 * s["on_time"] / len(s["deltas"]))
            if s["deltas"] else None,
            "avg_slip_days": round(sum(s["deltas"]) / len(s["deltas"]), 1)
            if s["deltas"] else None,
            "qty_planned": round(s["qty_planned"], 1),
            "qty_received": round(s["qty_received"], 1),
            "last_receipt": s["last"]})
    suppliers.sort(key=lambda s: -s["receipts"])
    all_leads = [r["lead_days"] for r in receipts if r["lead_days"] is not None]
    all_deltas = [r["delta_days"] for r in receipts if r["delta_days"] is not None]
    qty_planned = sum(r["qty_planned"] for r in receipts)
    qty_received = sum(r["qty_received"] for r in receipts)
    summary = {
        "beskz": marc.get("BESKZ", ""), "planned_days": planned_days,
        "actual_days": round(statistics.median(all_leads), 1) if all_leads else None,
        "on_time_pct": round(100 * sum(1 for d in all_deltas if d <= 0)
                             / len(all_deltas)) if all_deltas else None,
        "receipts": len(receipts),
        "qty_planned": round(qty_planned, 1),
        "qty_received": round(qty_received, 1),
        "fill_pct": round(100 * qty_received / qty_planned) if qty_planned else None,
    }
    if not receipts:
        production = _production_plan_vs_actual(conn, matnr, werks, marc)
        if production:
            return production
    return {"mode": "supplier", "summary": summary, "suppliers": suppliers,
            "receipts": receipts[:14]}


def _supply_pipeline(conn, matnr: str, werks: str, as_of: str) -> dict:
    """Everything already on order for a material: open POs with schedule-line
    progress, the in-transit shipment on each, and (for in-house parts) open
    production and planned orders."""
    _ensure_asns(conn)
    pos = []
    items = db.rows(conn, """SELECT p.EBELN, p.EBELP, p.MENGE, p.MEINS, p.NETPR,
               k.LIFNR, k.BEDAT, k.BSART, k.RESWK
        FROM EKPO p JOIN EKKO k ON k.EBELN=p.EBELN
        WHERE p.MATNR=? AND p.WERKS=? AND IFNULL(p.LOEKZ,'')=''
          AND IFNULL(p.ELIKZ,'')='' ORDER BY k.BEDAT""", (matnr, werks))
    for it in items:
        lines = db.rows(conn, "SELECT EINDT, MENGE, IFNULL(WEMNG,0) AS WEMNG "
                              "FROM EKET WHERE EBELN=? AND EBELP=? ORDER BY EINDT",
                        (it["EBELN"], it["EBELP"]))
        total = sum(l["MENGE"] or 0 for l in lines) or (it["MENGE"] or 0)
        received = sum(l["WEMNG"] for l in lines)
        remaining = max(0.0, total - received)
        if remaining <= 0:
            continue
        open_lines = [l for l in lines if (l["MENGE"] or 0) > l["WEMNG"]]
        next_due = min((l["EINDT"] for l in open_lines if l["EINDT"]), default="")
        overdue = bool(next_due and as_of and next_due < as_of)
        asn = db.one(conn, "SELECT * FROM ZASN WHERE EBELN=? AND MATNR=? AND "
                           "STATUS='in_transit'", (it["EBELN"], matnr))
        supplier = (agent.vendor_name(conn, it["LIFNR"]) if it["LIFNR"]
                    else f"Plant {it['RESWK']} transfer" if it["RESWK"] else "—")
        pos.append({
            "ebeln": it["EBELN"], "supplier": supplier, "bsart": it["BSART"],
            "sto": bool(it["RESWK"]), "ordered": it["BEDAT"] or "",
            "qty": round(total, 1), "received": round(received, 1),
            "remaining": round(remaining, 1), "meins": it["MEINS"],
            "next_due": next_due, "overdue": overdue,
            "status": "in_transit" if asn else "overdue" if overdue else "scheduled",
            "value_inr": round(remaining * (it["NETPR"] or 0), 2),
            "asn": {"asn_id": asn["ASN_ID"], "eta": asn["ETA"],
                    "carrier": asn["CARRIER"], "qty": asn["QTY"]} if asn else None,
            "lines": [{"eindt": l["EINDT"], "qty": round(l["MENGE"] or 0, 1),
                       "received": round(l["WEMNG"], 1)} for l in lines]})
    orders = []
    for r in db.rows(conn, """SELECT k.AUFNR, k.GSTRP, k.GLTRP, k.GAMNG,
               IFNULL(p.WEMNG,0) AS DLV FROM AFKO k
        LEFT JOIN AFPO p ON p.AUFNR=k.AUFNR
        WHERE k.PLNBEZ=? AND IFNULL(p.ELIKZ,'')='' ORDER BY k.GLTRP""", (matnr,)):
        orders.append({"kind": "production", "ref": r["AUFNR"],
                       "start": r["GSTRP"] or "", "finish": r["GLTRP"] or "",
                       "qty": round(r["GAMNG"] or 0, 1),
                       "delivered": round(r["DLV"], 1)})
    for r in db.rows(conn, "SELECT PLNUM, PSTTR, PEDTR, GSMNG FROM PLAF "
                           "WHERE MATNR=? AND PLWRK=? ORDER BY PEDTR",
                     (matnr, werks)):
        orders.append({"kind": "planned", "ref": r["PLNUM"],
                       "start": r["PSTTR"] or "", "finish": r["PEDTR"] or "",
                       "qty": round(r["GSMNG"] or 0, 1), "delivered": 0})
    orders.sort(key=lambda o: o["finish"] or "99999999")
    return {"pos": pos, "orders": orders}


def _demand_source(conn, element: dict, usage: list[dict]) -> tuple[str, list[dict]]:
    """Explain which assembly/model creates one MD04 demand line."""
    if element["DELKZ"] == "VC":
        row = db.one(conn, "SELECT MATNR FROM VBAP WHERE VBELN=? AND POSNR=?",
                     (element["DELNR"], element["DELPS"]))
        if row:
            models = [m for m in usage if m["matnr"] == row["MATNR"]]
            return agent.maktx(conn, row["MATNR"]), models or usage
    if element["DELKZ"] == "SB":
        resb = db.one(conn, "SELECT BAUGR, AUFNR, PLNUM FROM RESB "
                      "WHERE RSNUM=? AND RSPOS=?", (element["DELNR"], element["DELPS"]))
        if resb:
            assembly = resb.get("BAUGR") or ""
            if not assembly and resb.get("AUFNR"):
                parent = db.one(conn, "SELECT MATNR FROM AFPO WHERE AUFNR=?",
                                (resb["AUFNR"],))
                assembly = parent["MATNR"] if parent else ""
            if not assembly and resb.get("PLNUM"):
                parent = db.one(conn, "SELECT MATNR FROM PLAF WHERE PLNUM=?",
                                (resb["PLNUM"],))
                assembly = parent["MATNR"] if parent else ""
            models = _material_usage(conn, assembly) if assembly else usage
            return (f"{agent.maktx(conn, assembly)} ({assembly})" if assembly else
                    "Dependent production demand", models or usage)
    return "", []


def _material_recommendations(conn, matnr: str, lead_time: dict | None,
                              asn_cover: dict | None = None,
                              stats: dict | None = None,
                              safety: float = 0) -> list[dict]:
    """Unify the risk agent and supply planner into material-level AI actions."""
    recs: list[dict] = []
    if asn_cover:
        recs.append({
            "source": "asn_monitor", "priority": "P3",
            "title": "No expedite needed — inbound shipment covers the dip",
            "reason": (f"{asn_cover['qty']:,.0f} units are already in transit on "
                       f"{asn_cover['asn_id']} ({asn_cover['carrier']}, PO "
                       f"{asn_cover['ebeln']}) and land {db.pretty(asn_cover['eta'])}, "
                       f"before the projected shortage. Track the shipment instead "
                       f"of raising new supply."),
            "owner": "Material planner", "confidence": "HIGH",
            "approval_required": False,
        })
    if stats:
        core = _disposition_core(conn, matnr, stats["stock"],
                                 stats["outbound_units"], stats["days_on_hand"],
                                 safety, stats["inbound_units"],
                                 stats["stock"] * agent.price_of(conn, matnr, agent.PLANT))
        if core:
            reason = core["rec_reason"]
            if core["strategies"]:
                reason += " Plays: " + " · ".join(s["title"] for s in core["strategies"]) + "."
            recs.append({
                "source": "dead_stock" if core["cls"] == "dead" else "slow_mover",
                "priority": "P2" if core["cls"] == "dead" else "P3",
                "title": core["rec_title"], "reason": reason,
                "owner": "Inventory controller", "confidence": "HIGH",
                "approval_required": False,
            })
    for cause in agent.causes_state(conn):
        if matnr not in cause["materials"] or cause["status"] in ("verified", "rejected"):
            continue
        # an in-transit shipment already covers the dip — raising the same
        # shortage again would contradict the agent's own coverage check
        if asn_cover and cause.get("decision_queue", "protect_production") != "release_cash":
            continue
        action = cause.get("action")
        recs.append({
            "source": "risk_agent", "priority": cause["priority"],
            "title": action["title"] if action else "Review uncovered material demand",
            "reason": cause["reasoning"], "owner": cause["approver"],
            "confidence": cause["confidence"],
            "action_id": action["action_id"] if action else "",
            "approval_required": bool(action),
        })
    supply_planner.ensure_table(conn)
    for rec in supply_planner.state(conn)["recs"]:
        if rec["matnr"] != matnr or rec["status"] != "open":
            continue
        if asn_cover and rec["rtype"] in ("buy", "transfer"):
            continue   # the shipment on the road makes new supply redundant
        verb = {"buy": "Buy", "transfer": "Transfer", "reduce": "Reduce"}[rec["rtype"]]
        recs.append({
            "source": "supply_planner", "priority": rec["priority"],
            "title": f"{verb} {rec['qty']:,.0f} {rec['meins']}",
            "reason": rec["rationale"], "owner": rec["approver"],
            "confidence": rec["confidence"], "rec_id": rec["rec_id"],
            "approval_required": True,
        })
    if lead_time and lead_time["status"] == "at_risk" and not any(
            r["source"] == "risk_agent" and "lead time" in r["title"].lower() for r in recs):
        recs.append({
            "source": "lead_time_monitor", "priority": "P2",
            "title": lead_time["recommendation"],
            "reason": (f"{lead_time['supplier']} takes a median {lead_time['actual_days']:.0f} "
                       f"days versus {lead_time['master_days']:.0f} days in SAP, based on "
                       f"{lead_time['receipts']} receipts."),
            "owner": "Master-data owner", "confidence": "HIGH",
            "approval_required": True,
        })
    if not recs:
        recs.append({
            "source": "monitor", "priority": "P3",
            "title": "No immediate inventory action",
            "reason": "Projected stock remains covered inside the selected 60-day planning horizon.",
            "owner": "Material planner", "confidence": "HIGH",
            "approval_required": False,
        })
    order = {"P1": 0, "P2": 1, "P3": 2}
    # an in-transit shipment that covers the dip leads: it turns "act now"
    # into "track the truck" and that context must frame everything below it
    return sorted(recs, key=lambda r: (0 if r["source"] == "asn_monitor" else 1,
                                       order.get(r["priority"], 9)))


def _md04(conn, matnr: str, werks: str = "1000") -> dict:
    kp = db.one(conn, "SELECT * FROM MDKP WHERE MATNR=? AND PLWRK=?", (matnr, werks))
    if not kp:
        raise ValueError(f"no MRP list for {matnr}/{werks}")
    usage = _material_usage(conn, matnr, werks)
    tb = db.rows(conn, "SELECT * FROM MDTB WHERE DTNUM=? ORDER BY DTPOS", (kp["DTNUM"],))
    for row in tb:
        row["DELKZ_TEXT"] = DELKZ_TEXT.get(row["DELKZ"], row["DELKZ"])
        source, models = _demand_source(conn, row, usage)
        row["DEMAND_SOURCE"] = source
        row["MODELS"] = models
    lead_time = _supplier_leadtime(conn, matnr, werks)
    asns = _material_asns(conn, matnr)
    first_short = next((r["DAT00"] for r in tb
                        if r["DELKZ"] not in ("SH",) and (r["MNG02"] or 0) < 0), "")
    if first_short:
        # a dip dated before the MRP run can only start "now" — same clamp the
        # control tower applies, so both views agree on ASN coverage
        first_short = max(first_short, kp["DSDAT"] or first_short)
    depth = -(kp["BERW1"] or 0)
    asn_cover = _asn_coverage(asns, first_short, depth)
    stats = _material_stats(conn, matnr, werks, tb)
    return {"header": kp, "maktx": agent.maktx(conn, matnr), "elements": tb,
            "used_in_models": usage, "lead_time": lead_time,
            "bom": _material_bom(conn, matnr, werks),
            "plan_vs_actual": _plan_vs_actual(conn, matnr, werks),
            "pipeline": _supply_pipeline(conn, matnr, werks, kp["DSDAT"] or ""),
            "asns": asns, "asn_cover": asn_cover,
            "recommendations": _material_recommendations(conn, matnr, lead_time,
                                                         asn_cover, stats,
                                                         kp["EISBE"] or 0),
            "available_horizons": [7, 30, 60],
            "stats": stats}


def _material_stats(conn, matnr: str, werks: str, tb: list[dict]) -> dict:
    """Transaction-level figures for the material workbench KPI strip."""
    inbound = [r for r in tb if r["DELKZ"] in ("BE", "BA", "PA", "FE", "U1")
               and (r["MNG01"] or 0) > 0]
    outbound = [r for r in tb if r["DELKZ"] in ("VC", "SB")]
    demand = -sum(r["MNG01"] or 0 for r in outbound)
    avg_daily = demand / mrp_engine.HORIZON_DAYS if demand > 0 else 0
    st = db.one(conn, "SELECT SUM(LABST) AS L FROM MARD WHERE MATNR=? AND WERKS=?",
                (matnr, werks)) or {}
    stock = st.get("L") or 0
    po = db.one(conn, """SELECT COUNT(DISTINCT p.EBELN) AS N,
                SUM(e.MENGE - IFNULL(e.WEMNG, 0)) AS QTY
                FROM EKPO p JOIN EKET e ON e.EBELN=p.EBELN AND e.EBELP=p.EBELP
                WHERE p.MATNR=? AND p.WERKS=? AND IFNULL(p.LOEKZ,'')=''
                  AND IFNULL(p.ELIKZ,'')='' AND (e.MENGE - IFNULL(e.WEMNG,0)) > 0""",
                (matnr, werks)) or {}
    return {
        "inbound_tx": len(inbound), "outbound_tx": len(outbound),
        "inbound_units": round(sum(r["MNG01"] or 0 for r in inbound), 1),
        "outbound_units": round(demand, 1),
        "open_po_count": po.get("N") or 0,
        "open_po_units": round(po.get("QTY") or 0, 1),
        "avg_daily_consumption": round(avg_daily, 1),
        "stock": round(stock, 1),
        "days_on_hand": round(stock / avg_daily, 1) if avg_daily else None,
    }

@app.get("/api/md04/{matnr}")
def md04(matnr: str, werks: str = "1000"):
    conn = conn_()
    try:
        return _md04(conn, matnr, werks)
    except ValueError as e:
        raise HTTPException(404, str(e))
    finally:
        conn.close()


# ---------------------------------------------------------------- data browser

@app.get("/api/dataset")
def dataset_overview():
    """Live shape of the synthetic SAP dataset for the Dataset page."""
    conn = conn_()
    try:
        tables = {}
        for name in TABLES:
            cols = conn.execute(f"PRAGMA table_info({name})").fetchall()
            count = conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            tables[name] = {"rows": count, "cols": len(cols)}
        by_type = dict(conn.execute(
            "SELECT MTART, COUNT(*) FROM MARA GROUP BY MTART").fetchall())
        facts = {
            "materials": sum(by_type.values()),
            "vehicles": by_type.get("FERT", 0),
            "aggregates": by_type.get("HALB", 0),
            "purchased": by_type.get("ROH", 0),
            "plants": conn.execute(
                "SELECT COUNT(DISTINCT WERKS) FROM MARC").fetchone()[0],
            "vendors": conn.execute("SELECT COUNT(*) FROM LFA1").fetchone()[0],
            "customers": conn.execute("SELECT COUNT(*) FROM KNA1").fetchone()[0],
            "bom_links": tables["STPO"]["rows"],
            "receipts": conn.execute(
                "SELECT COUNT(*) FROM EKBE WHERE BEWTP='E'").fetchone()[0],
            "history_days": conn.execute(
                "SELECT CAST(julianday('now') - julianday("
                "substr(MIN(BUDAT),1,4)||'-'||substr(MIN(BUDAT),5,2)||'-'||"
                "substr(MIN(BUDAT),7,2)) AS INTEGER) FROM EKBE").fetchone()[0],
            "exceptions": conn.execute(
                "SELECT COUNT(*) FROM MDTB WHERE AUSKZ='X'").fetchone()[0],
            "stock_value": conn.execute(
                "SELECT COALESCE(SUM(SALK3),0) FROM MBEW").fetchone()[0],
        }
        return {"tables": tables, "facts": facts,
                "total_tables": len(tables),
                "total_cols": sum(t["cols"] for t in tables.values()),
                "total_rows": sum(t["rows"] for t in tables.values())}
    finally:
        conn.close()


@app.get("/api/table/{name}")
def table(name: str, limit: int = 200):
    if name.upper() not in TABLES:
        raise HTTPException(404, "unknown table")
    conn = conn_()
    try:
        return {"name": name.upper(),
                "rows": db.rows(conn, f"SELECT * FROM {name.upper()} LIMIT ?", (limit,))}
    finally:
        conn.close()


# ---------------------------------------------------------------- config / chat / reset

class ConfigBody(BaseModel):
    auto_execute_enabled: bool | None = None
    max_auto_value_inr: float | None = None
    auto_allowed_types: list[str] | None = None


@app.post("/api/config")
def set_config(body: ConfigBody):
    conn = conn_()
    try:
        updates = {}
        if body.auto_execute_enabled is not None:
            updates["auto_execute_enabled"] = "true" if body.auto_execute_enabled else "false"
            # autopilot needs assisted governance; switching it off returns
            # the pilot to strict approval-only mode
            updates["governance_mode"] = ("assisted" if body.auto_execute_enabled
                                          else "approval_only")
        if body.max_auto_value_inr is not None:
            updates["max_auto_value_inr"] = str(body.max_auto_value_inr)
        if body.auto_allowed_types is not None:
            updates["auto_allowed_types"] = ",".join(body.auto_allowed_types)
        for k, v in updates.items():
            conn.execute("INSERT OR REPLACE INTO ZCONFIG VALUES (?,?)", (k, v))
        agent.log(conn, "Planner", "config", detail=json.dumps(updates))
        conn.commit()
        return {"ok": True, "config": agent.get_config(conn)}
    finally:
        conn.close()


class ChatBody(BaseModel):
    text: str
    context: dict | list | None = None


def _focus_answer(conn, matnr: str, text: str) -> dict | None:
    """Copilot answers scoped to one double-clicked material row."""
    inv = _inventory(conn)
    row = next((r for r in inv["rows"] if r["matnr"] == matnr), None)
    if not row:
        return None
    name, lt = row["name"], row.get("lead_time") or {}
    spark = {"type": "spark", "title": f"{name} · projected balance, next 60 days",
             "points": row.get("projection") or [], "safety": row.get("safety") or 0}
    facts = "\n".join(f"• {f['label']}: {f['value']}"
                      for f in (row.get("ai_why") or [])[:8])

    if any(k in text for k in ("why", "reason", "flag", "explain")):
        return {"reply": f"{name} — my read:\n{row.get('ai_read', '')}\n\n"
                         f"The evidence behind it:\n{facts}",
                "route": "material", "matnr": matnr}
    if any(k in text for k in ("risk", "odds", "chance", "probab", "stop")):
        r = inventory_ai.single_material_risk(conn, matnr)
        if not r:
            return {"reply": f"{name} carries no demand inside the 60-day horizon, "
                             "so there is no line-stop exposure to score.",
                    "route": "material", "matnr": matnr}
        window = (f"The run-out lands around {db.pretty(r['p50'])} "
                  f"(P10 {db.pretty(r['p10'])} · P90 {db.pretty(r['p90'])})."
                  if r["p50"] else "Most simulated futures hold through the horizon.")
        return {"reply": f"Across {r['sims']} simulated futures, {name} hits a line "
                         f"stop in {r['p']:.0f}% of them — {r['band']}. {window} "
                         f"What drives it: {', '.join(r['drivers']).lower()}. "
                         f"Confidence {r['confidence']} from the receipt history.",
                "route": "material", "matnr": matnr, "viz": spark}
    if any(k in text for k in ("supplier", "vendor", "lead", "reliab", "on-time",
                               "on time", "record")):
        if not lt:
            return {"reply": f"{name} is built in-house — supplier reliability doesn't "
                             "apply; its promises live with the shop floor in the "
                             "Commitment Monitor.", "route": "material", "matnr": matnr}
        return {"reply": f"{lt.get('supplier', 'The supplier')} supplies {name}: "
                         f"{lt.get('actual_days', 0):.0f}-day actual lead time against "
                         f"{lt.get('master_days', 0):.0f} in SAP, "
                         f"{lt.get('on_time_rate') if lt.get('on_time_rate') is not None else '—'}% "
                         f"on-time over {lt.get('receipts', 0)} receipts. "
                         f"{lt.get('recommendation', '')}",
                "route": "material", "matnr": matnr}
    if any(k in text for k in ("fix", "should", "action", "recommend", "next step")):
        supply_planner.ensure_table(conn)
        rec = next((r for r in supply_planner.state(conn)["recs"]
                    if r["matnr"] == matnr and r["status"] == "open"), None)
        if rec:
            kind = {"buy": "a purchase order", "transfer": "a stock transfer",
                    "reduce": "a supply reduction"}.get(rec["rtype"], "an action")
            return {"reply": f"The fix is already drafted: {kind} for "
                             f"{rec['qty']:,.0f} {rec['meins']} worth ₹{rec['value_inr']:,.0f}. "
                             f"{rec['rationale']} It waits on {rec['approver']} — "
                             "nothing executes without the approval.",
                    "route": "rebalance" if rec["rtype"] != "buy" else "material",
                    "matnr": matnr}
        return {"reply": f"{name}: {row.get('ai_read', 'nothing urgent on the board.')} "
                         "Open it in the Material agent and I'll draft whatever the "
                         "plan needs.", "route": "material", "matnr": matnr}
    if any(k in text for k in ("safety", "buffer", "eisbe")):
        s = inventory_ai.safety_recommendations(conn, [row])
        if not s["rows"]:
            return {"reply": f"{name} is an in-house part — its buffer belongs to "
                             "production planning, not the purchased-material optimizer.",
                    "route": "material", "matnr": matnr}
        x = s["rows"][0]
        return {"reply": f"Buffer check for {name}: maintained {x['current']:,.0f}, "
                         f"the optimizer says {x['recommended']:,.0f} at "
                         f"{x['service_level']} service ({x['verdict'].replace('_', ' ')}). "
                         f"{x['why']} One governed update closes it — the master-data "
                         "owner approves.", "route": "material", "matnr": matnr}
    if any(k in text for k in ("cover", "runway", "projection", "run out", "runout",
                               "when", "days", "plan")):
        return {"reply": f"{name} holds {row['stock']:,.0f} {row.get('meins', '')} "
                         f"({row['cover_days'] if row['cover_days'] is not None else '∞'} "
                         f"days of cover). Over 60 days: {row['demand']:,.0f} demanded, "
                         f"{row['incoming']:,.0f} inbound, deepest projected point "
                         f"{row['min_projected']:,.0f}.",
                "route": "material", "matnr": matnr, "viz": spark}
    if any(k in text for k in ("revenue", "impact", "cost", "value")):
        if row.get("revenue_blocked"):
            return {"reply": f"{name} starves {row.get('lines_affected', 0)} build "
                             f"line(s), with ₹{row['revenue_blocked']:,.0f} of committed "
                             f"sales blocked behind them"
                             + (f" — first stop in {row['line_stop_days']} day(s)."
                                if row.get("line_stop_days") is not None else "."),
                    "route": "material", "matnr": matnr}
        return {"reply": f"No committed sales revenue sits behind {name} right now — "
                         f"its stock is worth ₹{row.get('value', 0):,.0f} at standard price.",
                "route": "material", "matnr": matnr}
    # default: the focused overview (also serves the __focus__ intro)
    return {"reply": f"Locked on {name} — {statusline(row)} {row.get('ai_read', '')} "
                     "Ask me why, the line-stop risk, the supplier record, the buffer, "
                     "or the fix. Clear the focus chip to ask about the whole network.",
            "route": "material", "matnr": matnr, "viz": spark}


def statusline(row: dict) -> str:
    label = {"critical": "flagged stock-out risk", "below_safety": "below its safety buffer",
             "supply_late": "waiting on late supply", "excess": "sitting in excess",
             "healthy": "healthy"}.get(row.get("status"), row.get("status", ""))
    return f"{label}, ABC class {row.get('abc', '?')}."


_SEV = {"critical": 0, "below_safety": 1, "supply_late": 2, "excess": 3, "healthy": 4}


def _multi_focus_answer(conn, matnrs: list[str], text: str) -> dict | None:
    """Comparative copilot answers across several double-clicked materials."""
    inv = _inventory(conn)
    rows = [r for r in inv["rows"] if r["matnr"] in set(matnrs)]
    if len(rows) < 2:
        return _focus_answer(conn, rows[0]["matnr"], text) if rows else None
    rows.sort(key=lambda r: (_SEV.get(r["status"], 9),
                             r.get("line_stop_days") if r.get("line_stop_days") is not None else 99,
                             -(r.get("revenue_blocked") or 0)))
    names = ", ".join(r["name"] for r in rows)

    if any(k in text for k in ("risk", "odds", "chance", "probab")):
        scored = [(r, inventory_ai.single_material_risk(conn, r["matnr"])) for r in rows]
        scored.sort(key=lambda pair: -(pair[1]["p"] if pair[1] else -1))
        lines = [f"• {r['name']} — " + (f"{s['p']:.0f}% line-stop odds ({s['band']}), "
                 f"run-out around {db.pretty(s['p50']) or 'beyond the horizon'}"
                 if s else "no demand in the horizon, nothing to score")
                 for r, s in scored]
        top = scored[0][0]
        return {"reply": "Line-stop odds, worst first:\n" + "\n".join(lines) +
                         f"\n{top['name']} is the one to move on first.",
                "route": "material", "matnr": top["matnr"],
                "viz": {"type": "bars", "format": "num", "title": "Line-stop odds (%)",
                        "items": [{"label": r["name"], "value": round(s["p"]) if s else 0,
                                   "tone": "danger" if s and s["p"] >= 70 else ""}
                                  for r, s in scored]}}
    if any(k in text for k in ("supplier", "vendor", "lead", "reliab", "on time", "on-time")):
        lines = []
        for r in rows:
            lt = r.get("lead_time") or {}
            lines.append(f"• {r['name']} — " + (
                f"{lt['supplier']}: {lt.get('actual_days', 0):.0f}d actual vs "
                f"{lt.get('master_days', 0):.0f}d planned, "
                f"{lt.get('on_time_rate', 0):.0f}% on-time over {lt.get('receipts', 0)} receipts"
                if lt.get("actual_days") is not None else "built in-house / no receipt history"))
        return {"reply": "Supplier records side by side:\n" + "\n".join(lines)}
    if any(k in text for k in ("safety", "buffer", "eisbe")):
        s = inventory_ai.safety_recommendations(conn, rows)
        if not s["rows"]:
            return {"reply": "None of the selected materials is purchased — buffers for "
                             "in-house parts live with production planning."}
        lines = [f"• {x['name']} — set {x['current']:,.0f}, needs {x['recommended']:,.0f} "
                 f"at {x['service_level']} service ({x['verdict'].replace('_', ' ')})"
                 for x in s["rows"]]
        return {"reply": "Buffer check across the selection:\n" + "\n".join(lines) +
                         "\nEach fix is one governed update from the safety-stock optimizer."}
    if any(k in text for k in ("why", "reason", "flag", "explain")):
        lines = [f"• {r['name']}: {r.get('ai_read', '')}" for r in rows]
        return {"reply": "My read on each:\n" + "\n".join(lines)}
    if any(k in text for k in ("fix", "should", "first", "order", "priorit", "which",
                               "compare", "worse", "tackle")):
        lines = []
        for i, r in enumerate(rows, start=1):
            why = (f"stops a line in {r['line_stop_days']} day(s)"
                   if r.get("line_stop_days") is not None else
                   f"₹{r['revenue_blocked']:,.0f} blocked" if r.get("revenue_blocked") else
                   statusline(r)[:-1])
            lines.append(f"{i}. {r['name']} — {why}")
        return {"reply": "Tackle them in this order:\n" + "\n".join(lines) +
                         "\nSeverity first, then whoever hurts soonest, then the money at stake — "
                         "the same rule the board sorts by.",
                "route": "material", "matnr": rows[0]["matnr"]}
    # default / __focus__: the comparison overview
    scored = {r["matnr"]: inventory_ai.single_material_risk(conn, r["matnr"]) for r in rows}
    lines = []
    for r in rows:
        s = scored.get(r["matnr"])
        bits = [statusline(r)[:-1],
                f"{r['cover_days'] if r['cover_days'] is not None else '∞'}d cover"]
        if s:
            bits.append(f"{s['p']:.0f}% line-stop odds")
        if r.get("revenue_blocked"):
            bits.append(f"₹{r['revenue_blocked']:,.0f} blocked")
        lines.append(f"• {r['name']} — " + ", ".join(bits))
    return {"reply": f"Locked on {len(rows)} materials ({names}):\n" + "\n".join(lines) +
                     "\nAsk me to compare risk, suppliers, buffers, the fixes — or which "
                     "to tackle first.",
            "viz": {"type": "bars", "format": "num", "title": "Line-stop odds (%)",
                    "items": [{"label": r["name"],
                               "value": round(scored[r["matnr"]]["p"]) if scored.get(r["matnr"]) else 0,
                               "tone": "danger" if scored.get(r["matnr"]) and scored[r["matnr"]]["p"] >= 70 else ""}
                              for r in rows]}}


def _metric_answer(conn, label: str, value: str, text: str) -> dict | None:
    """Copilot answers for a double-clicked KPI tile: what the number is,
    where it comes from, and what to do with it."""
    key = (label or "").strip().lower()
    if not key:
        return None
    inv = _inventory(conn)
    t, li = inv["today"], inv["line_impact"]
    lead = f"{label} reads {value}. " if value else f"{label}: "
    if "line stop" in key:
        reply = (f"It's the day the first build line starves if nothing changes — "
                 f"currently {li['days_to_line_stop']} day(s) out, from pegging every "
                 f"uncovered demand up the BOM to the vehicles it feeds. Work the "
                 f"7-day plan's day-1 tasks to push it out."
                 if li.get("days_to_line_stop") is not None else
                 "No build line stops inside the 60-day horizon right now.")
    elif "lines affected" in key or "build lines" in key:
        reply = (f"{li.get('lines_affected', 0)} production and sales lines currently "
                 f"starve on short materials — traced through BOM pegging, so a line is "
                 "counted once no matter how many parts it's missing.")
    elif "revenue" in key:
        reply = (f"₹{li.get('revenue_blocked', 0):,.0f} of committed sales orders sit "
                 f"behind the projected shortages across {li.get('sales_lines', 0)} "
                 "order lines — deduplicated, so a vehicle is never counted twice. "
                 "Clearing the day-1 tasks in the 7-day plan releases it.")
    elif "units in network" in key or "materials tracked" in key or "network cover" in key:
        reply = (f"The board watches {t['total_parts']} materials: {t['healthy_parts']} "
                 f"healthy, {t['attention_parts']} flagged, stock worth "
                 f"₹{t['stock_value']:,.0f} on hand. Every figure comes from the live "
                 "MRP tables — nothing is cached from yesterday.")
    elif "high-risk" in key or "expected stock-out" in key or "on watch" in key \
            or "stock-outs averted" in key or "at stake" in key:
        reply = ("It comes from the Monte Carlo engine: 250 simulated futures per "
                 "material, receipt dates jittered by each supplier's real lead-time "
                 "record, demand by its observed variability. ≥40% line-stop odds "
                 "counts as high-risk; the expected count is the sum of probabilities.")
    elif "cash releas" in key or "buffer gap" in key or "no buffer" in key \
            or "well set" in key or "buffers set right" in key or "buffer discipline" in key:
        s = inventory_ai.safety_recommendations(conn, inv["rows"])["summary"]
        reply = (f"The optimizer sizes every buffer from measured demand and lead-time "
                 f"variability: {s['gaps']} are set too thin, {s['no_buffer']} run with "
                 f"none at all, and ₹{s['cash_releasable']:,.0f} is parked in over-set "
                 "buffers. Each fix is one governed update with undo.")
    elif "supply reliability" in key:
        c = inv["lead_times"]["counts"]
        reply = (f"Scored from goods-receipt history: {c.get('at_risk', 0)} suppliers "
                 f"at risk and {c.get('watch', 0)} on watch of "
                 f"{inv['lead_times']['tracked']} tracked. It improves only when "
                 "promises are kept — start with the day-5 recovery conversations.")
    elif "capital efficiency" in key or "overstock" in key or "cash parked" in key:
        parked = sum(r.get("value") or 0 for r in inv["rows"] if r["status"] == "excess")
        reply = (f"₹{parked:,.0f} sits in stock above plan targets, against "
                 f"₹{t['stock_value']:,.0f} on hand overall. The Rebalance Agent holds "
                 "the move/trim/liquidate plan for every position.")
    elif "network health" in key or "the week lands" in key:
        reply = ("A weighted blend of the four legs — reliability 30%, exposure 25%, "
                 "buffer discipline 25%, capital 20% — recomputed from the live plan "
                 "on every check. The 7-day plan is sequenced to move exactly these.")
    elif "recoverable shortage" in key or "protect" in key:
        reply = ("Shortage units the agent can still recover before they stop a line, "
                 "and the committed revenue protected by acting — both from pegging "
                 "the current MRP exceptions to sales orders.")
    elif "cancellable" in key or "recall" in key:
        reply = ("Open purchase orders no demand actually needs inside the horizon — "
                 "cancelling them recalls committed spend without touching any target. "
                 "The Rebalance Agent lists each one with its release value.")
    else:
        reply = (f"{value + ' — ' if value else ''}this figure is computed live from "
                 "the SAP tables behind the board; every number traces to a row. "
                 "Ask a follow-up, or clear the focus chip to widen back out.")
        return {"reply": lead + reply if value else label + ": " + reply}
    return {"reply": lead + reply}


@app.post("/api/chat")
def chat(body: ChatBody):
    """Intent router for the copilot drawer: live answers from the plan."""
    text = body.text.strip().lower()
    conn = conn_()
    try:
        if text in ("scan", "rescan", "run", "run scan", "check", "check now",
                    "review", "run review"):
            return {"reply": "On it — reviewing every material against the "
                             "current build plan now…", "trigger_scan": True}
        raw = body.context
        ctx_list = [c for c in (raw if isinstance(raw, list) else [raw]) if c] if raw else []
        mat_ids = [c["matnr"] for c in ctx_list
                   if c.get("kind") == "material" and c.get("matnr")]
        metric_ctxs = [c for c in ctx_list
                       if c.get("kind") in ("metric", "task") and c.get("label")]
        focused = None
        if len(mat_ids) >= 2:
            focused = _multi_focus_answer(conn, mat_ids, text)
        elif len(mat_ids) == 1:
            focused = _focus_answer(conn, mat_ids[0], text)
        elif len(metric_ctxs) == 1:
            focused = _metric_answer(conn, metric_ctxs[0]["label"],
                                     metric_ctxs[0].get("value") or "", text)
        elif metric_ctxs:
            parts = []
            for c in metric_ctxs[:4]:
                a = _metric_answer(conn, c["label"], c.get("value") or "", text)
                if a:
                    parts.append(a["reply"])
            if parts:
                focused = {"reply": "\n\n".join(parts)}
        if focused:
            return focused
        if text.startswith("explain"):
            cid = text.split()[-1].upper()
            c = agent.public_cause(conn, cid)
            if not c:
                return {"reply": f"No cause {cid} on the board. Try 'explain RC01'."}
            return {"reply": f"{c['title']}\n\n{c['reasoning']}"}
        if "autopilot" in text or "governance" in text or text.startswith("threshold"):
            cfg = agent.get_config(conn)
            autos = db.one(conn, "SELECT COUNT(*) AS N FROM ZACTION "
                                 "WHERE STATUS='auto_executed'")["N"]
            if cfg["auto_execute_enabled"]:
                return {"reply": f"Autopilot is ON: I execute low-risk "
                                 f"{', '.join(cfg['auto_allowed_types']) or 'no'} actions up to "
                                 f"₹{cfg['max_auto_value_inr']:,.0f} on my own — {autos} so far. "
                                 f"Everything else still waits for its named approver."}
            return {"reply": "Autopilot is OFF — every change I propose waits for a "
                             "named approver. You can enable it from the Autopilot "
                             "panel in the Resolution Hub."}
        if any(phrase in text for phrase in ("shortage", "stockout", "stock-out",
                                             "stock out", "run out", "runs out",
                                             "running out", "worried")):
            inv = _inventory(conn)
            crit = [r for r in inv["rows"] if r["status"] in ("critical", "below_safety")][:5]
            if not crit:
                return {"reply": "No materials are projected to run short inside the 60-day plan."}
            covered = [r for r in crit if r["asn_covered"]]
            act = [r for r in crit if not r["asn_covered"]]
            lines = []
            for r in crit:
                if r["asn_covered"]:
                    lines.append(f"• {r['name']} — dip is covered: {r['asn_cover']['qty']:,.0f} "
                                 f"already in transit on {r['asn_cover']['asn_id']}, lands "
                                 f"{db.pretty(r['asn_cover']['eta'])}. No action needed.")
                else:
                    lines.append(f"• {r['name']} — bottoms out at {r['min_projected']:,.0f} "
                                 f"({r['cover_days'] if r['cover_days'] is not None else '∞'} days of cover)")
            headline = (f"{len(covered)} of {len(crit)} projected dips are already covered "
                        f"by inbound shipments — only {len(act)} need(s) a decision.\n"
                        if covered else "The materials I'm most worried about:\n")
            return {"reply": headline + "\n".join(lines) +
                             "\nOpen one in the Material agent and I'll draft the fix.",
                    "route": "material", "matnr": (act or crit)[0]["matnr"],
                    "viz": {"type": "bars", "format": "num", "title": "Deepest projected shortfall (units)",
                            "items": [{"label": r["name"], "value": round(max(0, -(r["min_projected"] or 0)), 0),
                                       "tone": "ok" if r["asn_covered"] else "danger"}
                                      for r in crit]}}
        if "asn" in text or "transit" in text or "shipment" in text or "inbound" in text:
            _ensure_asns(conn)
            asns = db.rows(conn, "SELECT * FROM ZASN WHERE STATUS='in_transit' ORDER BY ETA LIMIT 8")
            if not asns:
                return {"reply": "No shipping notices are active right now."}
            inv = _inventory(conn)
            cover_of = {r["asn_cover"]["asn_id"]: r["name"] for r in inv["rows"]
                        if r.get("asn_cover")}
            lines = [f"• {a['ASN_ID']} · {agent.maktx(conn, a['MATNR'])} — "
                     f"{a['QTY']:,.0f} units, ETA {db.pretty(a['ETA'])} via {a['CARRIER']}"
                     + (" ✓ covers a projected shortage" if a["ASN_ID"] in cover_of else "")
                     for a in asns]
            return {"reply": f"{len(asns)} shipment(s) in transit:\n" + "\n".join(lines),
                    "viz": {"type": "bars", "format": "num", "title": "Units in transit by ETA",
                            "items": [{"label": f"{a['ASN_ID']} · {db.pretty(a['ETA'])}",
                                       "value": round(a["QTY"], 0),
                                       "tone": "ok" if a["ASN_ID"] in cover_of else ""}
                                      for a in asns]}}
        if "abc" in text or "class" in text or "pareto" in text:
            inv = _inventory(conn)
            abc = inv["abc"]
            lines = [f"• Class {c}: {abc[c]['at_risk']} of {abc[c]['materials']} materials "
                     f"flagged — ₹{abc[c]['value_at_risk']:,.0f} of stock value at risk"
                     for c in ("A", "B", "C")]
            worst = next((r for r in inv["rows"] if r.get("abc") == "A"
                          and r["status"] != "healthy"), None)
            return {"reply": "ABC risk view (by consumption value):\n" + "\n".join(lines) +
                             (f"\nBiggest worry: {worst['name']} — A-class and {worst['status'].replace('_', ' ')}."
                              if worst else "\nNo A-class material is at risk right now."),
                    "route": "material" if worst else None,
                    "matnr": worst["matnr"] if worst else None,
                    "viz": {"type": "bars", "format": "money", "title": "Stock value at risk by class",
                            "items": [{"label": f"Class {c} · {abc[c]['at_risk']}/{abc[c]['materials']} flagged",
                                       "value": abc[c]["value_at_risk"],
                                       "tone": "danger" if c == "A" and abc[c]["at_risk"] else ""}
                                      for c in ("A", "B", "C")]}}
        if any(k in text for k in ("dead", "slow", "aging", "obsolete", "inactive",
                                   "write-off", "write off", "markdown")):
            inv = _inventory(conn)
            sd = _slow_dead_stock(conn, inv, supply_planner.state(conn))
            if not sd["items"]:
                return {"reply": "No dead or slow-moving stock right now — every SKU "
                                 "with stock on hand has planned movement inside 60 days."}
            lines = []
            for x in sd["items"][:5]:
                movement = ("no planned movement" if x["cls"] == "dead"
                            else f"{x['cover_days']:,.0f} days of cover")
                lines.append(f"• {x['name']} — {movement}, "
                             f"₹{x['tied_value']:,.0f} tied up → {x['rec_title']}")
            return {"reply": f"₹{sd['capital']:,.0f} is sitting in {sd['count']} "
                             f"inactive position(s) ({sd['dead_count']} dead, "
                             f"{sd['slow_count']} slow movers):\n" + "\n".join(lines) +
                             "\nThe full review with dispositions is in the Rebalance agent.",
                    "route": "rebalance",
                    "viz": {"type": "bars", "format": "money", "title": "Capital tied in inactive SKUs",
                            "items": [{"label": x["name"], "value": x["tied_value"],
                                       "tone": "danger" if x["cls"] == "dead" else ""}
                                      for x in sd["items"][:6]]}}
        if "excess" in text or "overstock" in text or "idle" in text:
            value, items = _avoidable_commitment(conn)
            supply_planner.ensure_table(conn)
            reduce_recs = [r for r in supply_planner.state(conn)["recs"]
                           if r["status"] == "open" and r["rtype"] == "reduce"][:6]
            return {"reply": f"I can free about ₹{value:,.0f} across {items} "
                             f"overstocked position(s) without letting any material dip "
                             f"below its target. The move plan is in the Rebalance agent.",
                    "route": "rebalance",
                    "viz": {"type": "bars", "format": "money", "title": "Cash trapped per position",
                            "items": [{"label": r["mat_name"], "value": r["value_inr"]}
                                      for r in reduce_recs]} if reduce_recs else None}
        if text in ("status", "state", "how are we", "summary"):
            k = _kpis(conn)
            earliest = (db.from_dats(k["earliest_shortage"]).strftime("%d %b %Y")
                        if k["earliest_shortage"] else "no projected shortage")
            return {"reply": f"Right now: {k['p1_risks']} P1 production risks, "
                             f"{k['vehicle_units_at_risk']:,.0f} vehicle units exposed, "
                             f"earliest shortage {earliest}, {k['pending']} actions awaiting "
                             f"approval, {k['auto_executed']} handled on autopilot."}
        # material lookup: score query words against material numbers and names
        stop = {"tell", "about", "what", "whats", "show", "give", "stock",
                "material", "status", "the", "this", "have", "much", "many",
                "how", "when", "will", "does"}
        tokens = [t for t in "".join(c if c.isalnum() or c == "-" else " "
                                     for c in text).split()
                  if len(t) >= 4 and t not in stop]
        best, best_score = None, 0
        for m in db.rows(conn, """SELECT k.MATNR, k.MAKTX FROM MAKT k
                                  JOIN MDKP d ON d.MATNR=k.MATNR"""):
            name = m["MAKTX"].lower()
            code = m["MATNR"].lower()
            score = sum(2 if t == code else 1 for t in tokens
                        if t in name or t in code)
            if score > best_score:
                best, best_score = m, score
        if best:
            row = _md04(conn, best["MATNR"])
            stats = row["stats"]
            rec = row["recommendations"][0] if row["recommendations"] else None
            asn_note = ""
            if row["asn_cover"]:
                a = row["asn_cover"]
                asn_note = (f"\nGood news: {a['qty']:,.0f} units are already in transit "
                            f"({a['asn_id']}, ETA {db.pretty(a['eta'])}) — the projected "
                            f"dip is covered, no action needed.")
            elif row["asns"]:
                a = row["asns"][0]
                asn_note = (f"\nInbound: {a['qty']:,.0f} units on {a['asn_id']} "
                            f"land {db.pretty(a['eta'])} via {a['carrier']}.")
            points = [{"d": el["DAT00"], "b": round(el["MNG02"] or 0, 1)}
                      for el in row["elements"] if el["DELKZ"] != "SH"]
            return {"reply": f"{best['MAKTX']} ({best['MATNR']}): {stats['stock']:,.0f} on hand, "
                             f"{stats['open_po_units']:,.0f} on order across "
                             f"{stats['open_po_count']} PO(s), burning "
                             f"{stats['avg_daily_consumption']:,.0f}/day."
                             + asn_note
                             + (f"\nMy call: {rec['title']} — {rec['reason'].splitlines()[0]}"
                                if rec and not row["asn_cover"] else ""),
                    "route": "material", "matnr": best["MATNR"],
                    "viz": {"type": "spark", "title": "60-day projected balance",
                            "points": points,
                            "safety": row["header"]["EISBE"] or 0} if points else None}
        return {"reply": "Ask me things like: 'status' — where we stand | 'shortages' — "
                         "what runs out first | 'excess' — where cash is idle | 'abc' — "
                         "risk by value class | 'asn' — what's already on a truck | a "
                         "material name or code for its position | 'scan' — full plan "
                         "review | 'autopilot' — what I'm allowed to do alone."}
    finally:
        conn.close()


# ---------------------------------------------------------------- collaborative resolution hub

WORKFLOW_STATUSES = {"awaiting", "in_progress", "review", "resolved"}


def _ensure_workflow(conn):
    """Persistent collaboration metadata layered over agent-generated work."""
    conn.execute("""CREATE TABLE IF NOT EXISTS ZWORKFLOW (
        ITEM_ID TEXT PRIMARY KEY,
        STATUS TEXT NOT NULL DEFAULT 'awaiting',
        ASSIGNEE TEXT NOT NULL DEFAULT 'Unassigned',
        DUE_TEXT TEXT NOT NULL DEFAULT 'Today',
        UPDATED_AT TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    conn.commit()


def _workflow(conn) -> list[dict]:
    _ensure_workflow(conn)
    items = []
    causes = {c["cause_id"]: c for c in agent.causes_state(conn)}
    for q in agent.queue_state(conn):
        c = causes.get(q["cause_id"], {})
        material = (c.get("materials") or [""])[0]
        items.append({
            "item_id": q["action_id"], "source_id": q["action_id"],
            "source": "Inventory Management", "kind": "approval",
            "title": q["title"], "material": material,
            "material_name": agent.maktx(conn, material) if material else "Multiple materials",
            "priority": c.get("priority", "P2"), "ai_flagged": True,
            "ai_note": c.get("priority_reason") or "AI traced this exception to a governed action.",
            "action_label": "Review approval", "value_inr": q.get("value_inr") or 0,
        })
    supply_planner.ensure_table(conn)
    for r in supply_planner.state(conn)["recs"]:
        if r["status"] != "open":
            continue
        label = {"buy": "Create purchase order", "transfer": "Release transfer",
                 "reduce": "Cancel excess supply"}[r["rtype"]]
        items.append({
            "item_id": r["rec_id"], "source_id": r["rec_id"],
            "source": "Material Management" if r["rtype"] == "buy" else "Rebalance Agent",
            "kind": r["rtype"], "title": f"{label}: {r['mat_name']}",
            "material": r["matnr"], "material_name": r["mat_name"],
            "priority": r.get("priority") or "P2", "ai_flagged": True,
            "ai_note": r["rationale"], "action_label": label,
            "value_inr": r.get("value_inr") or 0,
        })
    saved = {r["ITEM_ID"]: r for r in db.rows(conn, "SELECT * FROM ZWORKFLOW")}
    for item in items:
        meta = saved.get(item["item_id"], {})
        seeded_status = "in_progress" if item["kind"] == "transfer" else "awaiting"
        seeded_assignee = "Aarav Patel" if item["kind"] == "transfer" else "Unassigned"
        item.update({
            "status": meta.get("STATUS", seeded_status),
            "assignee": meta.get("ASSIGNEE", seeded_assignee),
            "due_text": meta.get("DUE_TEXT", "Today"),
            "updated_at": meta.get("UPDATED_AT", ""),
        })
    order = {"P1": 0, "P2": 1, "P3": 2}
    return sorted(items, key=lambda x: (order.get(x["priority"], 9), -x["value_inr"]))


@app.get("/api/workflow")
def workflow_state():
    conn = conn_()
    try:
        return {"items": _workflow(conn)}
    finally:
        conn.close()


class WorkflowBody(BaseModel):
    status: str | None = None
    assignee: str | None = None
    due_text: str | None = None


@app.post("/api/workflow/{item_id}")
def workflow_update(item_id: str, body: WorkflowBody):
    conn = conn_()
    try:
        _ensure_workflow(conn)
        if body.status is not None and body.status not in WORKFLOW_STATUSES:
            raise HTTPException(400, "unknown workflow status")
        current = db.one(conn, "SELECT * FROM ZWORKFLOW WHERE ITEM_ID=?", (item_id,)) or {}
        conn.execute("""INSERT OR REPLACE INTO ZWORKFLOW
            (ITEM_ID, STATUS, ASSIGNEE, DUE_TEXT, UPDATED_AT)
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)""", (
                item_id, body.status or current.get("STATUS", "awaiting"),
                body.assignee if body.assignee is not None else current.get("ASSIGNEE", "Unassigned"),
                body.due_text if body.due_text is not None else current.get("DUE_TEXT", "Today"),
            ))
        agent.log(conn, body.assignee or "Planner", "workflow_update", action_id=item_id,
                  detail=json.dumps(body.model_dump(exclude_none=True)))
        conn.commit()
        return {"items": _workflow(conn)}
    finally:
        conn.close()


@app.post("/api/reset")
def reset():
    generate_dataset.main()
    conn = conn_()
    try:
        agent.log(conn, "Planner", "reset", detail="dataset regenerated")
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


# ---------------------------------------------------------------- frontend

@app.get("/")
def index():
    # no-store: the entry page must always be fresh so its versioned asset
    # URLs (?v=N) can never pair a stale HTML with a newer script, or vice
    # versa — that mismatch renders the shell with no data and dead controls
    return FileResponse(os.path.join(FRONTEND, "index.html"),
                        headers={"Cache-Control": "no-store"})


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8730)
