"""Automotive material-risk agent.

The agent augments SAP MRP: it diagnoses purchased-production-material
exceptions, traces them to vehicle production, places each decision in one of
three fixed queues, and proposes governed corrective actions.  Pilot mode is
approval-only; every write has a named business owner and is verified by a
fresh MRP run.

All state lives in Z-tables (ZCAUSE / ZACTION / ZLOG / ZCONFIG) so every
action is traceable and reversible (before-images in ZACTION.BEFORE_IMAGE).
"""
from __future__ import annotations

import json
import sqlite3
import statistics
from datetime import date, datetime, timedelta

from . import db, mrp_engine

PLANT = "1000"
PLANT_NAME = {"1000": "Chakan", "1100": "Nashik"}

ACTION_META = {
    "expedite_po":          ("BAPI_PO_CHANGE", "medium"),
    "fix_leadtime":         ("BAPI_MATERIAL_SAVEDATA + BAPI_PO_CHANGE", "medium"),
    "create_sto":           ("BAPI_PO_CREATE1 (UB)", "medium"),
    "convert_planned_to_pr":("BAPI_PLANNEDORDER_CONVERT", "low"),
    "fix_safety_stock":     ("BAPI_MATERIAL_SAVEDATA + cancel surplus", "low"),
    "release_blocked":      ("BAPI_GOODSMVT_CREATE (mvmt 343)", "medium"),
}

ACTION_APPROVER = {
    "expedite_po": "Operational buyer",
    "fix_leadtime": "Master-data owner",
    "create_sto": "Material planner",
    "convert_planned_to_pr": "Material planner",
    "fix_safety_stock": "Master-data owner",
    "release_blocked": "Quality team",
}


def now_ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_config(conn) -> dict:
    cfg = {r["PARAM"]: r["VALUE"] for r in db.rows(conn, "SELECT * FROM ZCONFIG")}
    governance_mode = cfg.get("governance_mode", "approval_only")
    return {
        "governance_mode": governance_mode,
        "auto_execute_enabled": (governance_mode != "approval_only" and
                                 cfg.get("auto_execute_enabled", "false") == "true"),
        "max_auto_value_inr": float(cfg.get("max_auto_value_inr", "50000")),
        "auto_allowed_types": [t for t in cfg.get("auto_allowed_types", "").split(",") if t],
        "planner_name": cfg.get("planner_name", "Planner"),
    }


def log(conn, actor: str, event: str, action_id: str = "", cause_id: str = "",
        detail: str = "") -> None:
    db.insert(conn, "ZLOG", {"TS": now_ts(), "ACTOR": actor, "EVENT": event,
                             "ACTION_ID": action_id, "CAUSE_ID": cause_id,
                             "DETAIL": detail})


# ==========================================================================
# helpers: names, prices, EKBE statistics
# ==========================================================================

def maktx(conn, matnr: str) -> str:
    r = db.one(conn, "SELECT MAKTX FROM MAKT WHERE MATNR=?", (matnr,))
    return r["MAKTX"] if r else matnr


def vendor_name(conn, lifnr: str) -> str:
    r = db.one(conn, "SELECT NAME1 FROM LFA1 WHERE LIFNR=?", (lifnr,))
    return r["NAME1"] if r else lifnr


def customer_name(conn, kunnr: str) -> str:
    r = db.one(conn, "SELECT NAME1 FROM KNA1 WHERE KUNNR=?", (kunnr,))
    return r["NAME1"] if r else kunnr


def price_of(conn, matnr: str, werks: str = PLANT) -> float:
    r = db.one(conn, "SELECT STPRS, VERPR, PEINH FROM MBEW WHERE MATNR=? AND BWKEY=?",
               (matnr, werks))
    if not r:
        return 0.0
    return (r["STPRS"] or r["VERPR"] or 0) / (r["PEINH"] or 1)


def ekbe_leadtime_stats(conn, matnr: str) -> dict:
    """Actual vendor lead times from goods-receipt history (EKBE vs EKKO.BEDAT)."""
    recs = db.rows(conn, """
        SELECT b.BUDAT, k.BEDAT FROM EKBE b JOIN EKKO k ON k.EBELN = b.EBELN
        WHERE b.MATNR = ? AND b.BEWTP = 'E'""", (matnr,))
    lags = [(db.from_dats(r["BUDAT"]) - db.from_dats(r["BEDAT"])).days for r in recs]
    return {"n": len(lags), "median": statistics.median(lags) if lags else None}


# ==========================================================================
# pegging trace: component demands -> parent orders -> ... -> sales orders
# ==========================================================================

def trace_to_sales(conn, results: dict, matnr: str, werks: str,
                   demand_subset: list[dict], today: date) -> dict:
    """BFS a set of affected demands up the pegging chain to OEM sales orders.

    Affected quantities propagate proportionally through each hop.
    Returns sales impact, orders hit and line-stoppage assessment.
    """
    sales: dict[str, dict] = {}
    orders_hit: list[dict] = []
    hops: list[str] = []
    stoppage = "LOW"
    frontier = [(matnr, d, d.get("affected_qty", d["qty"])) for d in demand_subset]
    guard = 0
    while frontier and guard < 500:
        guard += 1
        m, dem, aff_qty = frontier.pop(0)
        if aff_qty <= 0:
            continue
        if dem["delkz"] == "VC":
            vbap = db.one(conn, "SELECT * FROM VBAP WHERE VBELN=? AND POSNR=?",
                          (dem["delnr"], dem["delps"]))
            if vbap:
                key = f"{dem['delnr']}/{dem['delps']}"
                s = sales.setdefault(key, {
                    "vbeln": dem["delnr"], "posnr": dem["delps"],
                    "matnr": vbap["MATNR"], "kunnr": dem.get("kunnr", ""),
                    "customer": customer_name(conn, dem.get("kunnr", "")),
                    "qty": 0.0, "netpr": vbap["NETPR"] or 0, "value": 0.0,
                    "kwmeng": vbap["KWMENG"] or 0, "edatu": dem["date"]})
                add = min(aff_qty, dem["qty"])
                # at-risk quantity can never exceed the ordered quantity
                s["qty"] = min(s["qty"] + add, s["kwmeng"] or s["qty"] + add)
                s["value"] = round(s["qty"] * s["netpr"], 2)
            continue
        if dem["delkz"] != "SB":
            continue
        # parent order of this reservation
        parent = None
        if dem.get("aufnr"):
            r = db.one(conn, "SELECT MATNR, KDAUF, KDPOS, PSMNG FROM AFPO WHERE AUFNR=?",
                       (dem["aufnr"],))
            if r:
                parent = {"kind": "FE", "nr": dem["aufnr"], "matnr": r["MATNR"],
                          "kdauf": r["KDAUF"], "kdpos": r["KDPOS"], "qty": r["PSMNG"]}
        elif dem.get("plnum"):
            r = db.one(conn, "SELECT MATNR, KDAUF, KDPOS, GSMNG FROM PLAF WHERE PLNUM=?",
                       (dem["plnum"],))
            if r:
                parent = {"kind": "PA", "nr": dem["plnum"], "matnr": r["MATNR"],
                          "kdauf": r["KDAUF"], "kdpos": r["KDPOS"], "qty": r["GSMNG"]}
        if not parent:
            continue
        frac = min(1.0, aff_qty / dem["qty"]) if dem["qty"] else 0
        parent_aff = (parent["qty"] or 0) * frac
        orders_hit.append({"kind": parent["kind"], "nr": parent["nr"],
                           "matnr": parent["matnr"], "date": dem["date"],
                           "affected_qty": round(parent_aff, 1)})
        hops.append(f"{m} -> RESB {dem['delnr']}/{dem['delps']} -> "
                    f"{'prod.order' if parent['kind']=='FE' else 'planned order'} "
                    f"{parent['nr']} ({parent['matnr']})")
        need_in = (db.from_dats(dem["date"]) - today).days
        if dem.get("aufnr") and need_in <= 7:
            stoppage = "HIGH"
        elif need_in <= 14 and stoppage != "HIGH":
            stoppage = "MEDIUM"
        if parent["kdauf"]:
            vbap = db.one(conn, "SELECT * FROM VBAP WHERE VBELN=? AND POSNR=?",
                          (parent["kdauf"], parent["kdpos"]))
            vbak = db.one(conn, "SELECT KUNNR FROM VBAK WHERE VBELN=?", (parent["kdauf"],))
            if vbap:
                key = f"{parent['kdauf']}/{parent['kdpos']}"
                s = sales.setdefault(key, {
                    "vbeln": parent["kdauf"], "posnr": parent["kdpos"],
                    "matnr": vbap["MATNR"], "kunnr": vbak["KUNNR"] if vbak else "",
                    "customer": customer_name(conn, vbak["KUNNR"]) if vbak else "",
                    "qty": 0.0, "netpr": vbap["NETPR"] or 0, "value": 0.0,
                    "kwmeng": vbap["KWMENG"] or 0, "edatu": dem["date"]})
                s["qty"] = min(s["qty"] + parent_aff,
                               s["kwmeng"] or s["qty"] + parent_aff)
                s["value"] = round(s["qty"] * s["netpr"], 2)
            continue
        # follow the parent material's own pegging: which demands does this order serve?
        pres = results.get((parent["matnr"], werks))
        if not pres:
            continue
        rkey = f"{parent['kind']}:{parent['nr']}::"
        pegged = pres["pegs"].get(rkey, [])
        dem_by_key = {mrp_engine.element_key(d): d for d in pres["demands"]}
        for peg in pegged:
            pdem = dem_by_key.get(peg["demand"])
            if pdem:
                frontier.append((parent["matnr"], pdem, peg["qty"] * frac))
    revenue = round(sum(s["value"] for s in sales.values()), 2)
    return {"sales": sorted(sales.values(), key=lambda s: -s["value"]),
            "orders_hit": orders_hit, "hops": hops[:12], "revenue": revenue,
            "stoppage": stoppage,
            "oems": sorted({s["customer"] for s in sales.values() if s["customer"]})}


def affected_demands_of_receipt(res: dict, receipt_key: str,
                                include_all: bool = False) -> list[dict]:
    """Demands pegged to a receipt. By default only those dated before the
    receipt arrives (waiting on it); include_all=True returns every pegged
    demand (used for overdue documents, where the whole chain is at risk)."""
    rec = next((r for r in res["receipts"] if mrp_engine.element_key(r) == receipt_key), None)
    dem_by_key = {mrp_engine.element_key(d): d for d in res["demands"]}
    out = []
    for peg in res["pegs"].get(receipt_key, []):
        d = dem_by_key.get(peg["demand"])
        if d and rec and (include_all or d["date"] < rec["date"]):
            out.append(dict(d, affected_qty=peg["qty"]))
    return out


# ==========================================================================
# diagnosis -> grouped causes
# ==========================================================================

def diagnose(conn, results: dict, today: date | None = None) -> list[dict]:
    today = today or date.today()
    causes: dict[tuple, dict] = {}

    def cause(key: tuple, **defaults) -> dict:
        c = causes.get(key)
        if c is None:
            c = dict(defaults, key=key, exceptions=[], materials=[], facts={})
            causes[key] = c
        return c

    for (matnr, werks), res in results.items():
        excs = res["exceptions"]
        if not excs:
            continue
        marc = db.one(conn, "SELECT * FROM MARC WHERE MATNR=? AND WERKS=?",
                      (matnr, werks)) or {}
        weekly = res["weekly_demand"]
        by_nr = {}
        for e in excs:
            by_nr.setdefault(e["AUSNR"], []).append(e)

        # ---- STO opportunity: shortage here, stock at the other plant / blocked ----
        if any(n in by_nr for n in ("10", "40")):
            other = db.one(conn, """SELECT WERKS, LABST FROM MARD
                                    WHERE MATNR=? AND WERKS != ? AND LABST > 0""",
                           (matnr, werks))
            blocked = db.one(conn, """SELECT SPEME FROM MARD
                                      WHERE MATNR=? AND WERKS=? AND SPEME > 0""",
                             (matnr, werks))
            if other and other["LABST"] >= weekly:
                c = cause(("sto", matnr), ctype="stock_elsewhere")
                c["exceptions"] += excs
                c["materials"].append(matnr)
                c["facts"][matnr] = {"res": res, "other_plant": other["WERKS"],
                                     "other_qty": other["LABST"],
                                     "blocked": blocked["SPEME"] if blocked else 0,
                                     "marc": marc}
                continue
            # no sister-plant stock — but a lot stuck on quality hold here
            # could cover the gap until the (late) supplier delivery lands
            if blocked and (blocked["SPEME"] or 0) >= weekly:
                c = cause(("blocked", matnr), ctype="blocked_stock")
                c["exceptions"] += excs
                c["materials"].append(matnr)
                c["facts"][matnr] = {"res": res, "blocked": blocked["SPEME"],
                                     "marc": marc}
                continue

        # ---- overdue purchase order: master-data lie vs simple lateness ----
        if "07" in by_nr:
            stats = ekbe_leadtime_stats(conn, matnr)
            plifz = marc.get("PLIFZ") or 0
            if stats["median"] and plifz and stats["median"] >= 1.8 * plifz:
                c = cause(("leadtime", "PLIFZ"), ctype="leadtime_mismatch")
            else:
                c = cause(("overdue_po", matnr), ctype="overdue_po")
            c["exceptions"] += by_nr["07"]
            c["materials"].append(matnr)
            c["facts"][matnr] = {"res": res, "ekbe": stats, "marc": marc}
            continue

        # ---- late vendor PO (reschedule-in) ----
        if "10" in by_nr:
            e = by_nr["10"][0]
            po = db.one(conn, "SELECT LIFNR FROM EKKO WHERE EBELN=?", (e["DELNR"],))
            lifnr = po["LIFNR"] if po else ""
            c = cause(("late_po", lifnr), ctype="late_vendor_po", lifnr=lifnr)
            c["exceptions"] += by_nr["10"]
            c["materials"].append(matnr)
            c["facts"][matnr] = {"res": res, "marc": marc}
            continue

        # ---- overdue planned order for a purchased part -> convert to PR ----
        if ("05" in by_nr or "06" in by_nr) and marc.get("BESKZ") == "F":
            c = cause(("convert", matnr), ctype="overdue_planned_order")
            c["exceptions"] += by_nr.get("05", []) + by_nr.get("06", [])
            c["materials"].append(matnr)
            c["facts"][matnr] = {"res": res, "marc": marc}
            continue

        # ---- stale safety stock: phantom shortages / surplus supply ----
        eisbe = marc.get("EISBE") or 0
        if "96" in by_nr and weekly and eisbe > 2.5 * weekly:
            c = cause(("stale_safety", matnr), ctype="stale_safety_stock")
            c["exceptions"] += by_nr["96"] + by_nr.get("20", [])
            c["materials"].append(matnr)
            c["facts"][matnr] = {"res": res, "marc": marc}
            continue

        # ---- anything left: monitor ----
        c = cause(("review", matnr), ctype="review")
        c["exceptions"] += excs
        c["materials"].append(matnr)
        c["facts"][matnr] = {"res": res, "marc": marc}

    out = []
    for c in causes.values():
        out.append(_enrich(conn, results, c, today))
    out.sort(key=lambda c: -c["impact_score"])
    return out


def _enrich(conn, results: dict, c: dict, today: date) -> dict:
    """Compute impact (revenue at risk, OEMs, stoppage), title and reasoning."""
    ctype = c["ctype"]
    werks = PLANT
    affected: list[dict] = []
    for matnr in c["materials"]:
        res = c["facts"][matnr]["res"]
        for e in c["exceptions"]:
            if e["MATNR"] != matnr:
                continue
            if e["AUSNR"] in ("10", "07"):
                for r in res["receipts"]:
                    if r["delnr"] == e["DELNR"] and r["delkz"] == e["DELKZ"]:
                        affected += [(matnr, d) for d in
                                     affected_demands_of_receipt(
                                         res, mrp_engine.element_key(r),
                                         include_all=(e["AUSNR"] == "07"))]
            elif e["AUSNR"] == "40":
                for d in res["demands"]:
                    if d.get("shortfall", 0) > 0:
                        affected.append((matnr, dict(d, affected_qty=d["shortfall"])))

    # trace each material's affected demands
    sales, oems, orders_hit, hops = {}, set(), [], []
    stoppage = "LOW"
    revenue = 0.0
    by_mat: dict[str, list[dict]] = {}
    for matnr, d in affected:
        by_mat.setdefault(matnr, []).append(d)
    for matnr, dems in by_mat.items():
        tr = trace_to_sales(conn, results, matnr, werks, dems, today)
        revenue += tr["revenue"]
        for s in tr["sales"]:
            k = f"{s['vbeln']}/{s['posnr']}"
            if k in sales:
                cap = sales[k].get("kwmeng") or 0
                merged = sales[k]["qty"] + s["qty"]
                sales[k]["qty"] = min(merged, cap) if cap else merged
                sales[k]["value"] = round(sales[k]["qty"] * sales[k]["netpr"], 2)
            else:
                sales[k] = dict(s)
        oems |= set(tr["oems"])
        orders_hit += tr["orders_hit"]
        hops += tr["hops"]
        if tr["stoppage"] == "HIGH" or (tr["stoppage"] == "MEDIUM" and stoppage == "LOW"):
            stoppage = tr["stoppage"]

    days_late = 0
    for e in c["exceptions"]:
        if e["AUSNR"] == "10" and e["DAT01"]:
            days_late = max(days_late, (db.from_dats(e["DAT00"]) -
                                        db.from_dats(e["DAT01"])).days)
        elif e["AUSNR"] in ("07", "06", "05"):
            days_late = max(days_late, (today - db.from_dats(e["DAT00"])).days)

    working_capital = 0.0
    if ctype == "stale_safety_stock":
        for matnr in c["materials"]:
            marc = c["facts"][matnr]["marc"]
            res = c["facts"][matnr]["res"]
            excess = max(0.0, (marc.get("EISBE") or 0) - res["weekly_demand"])
            working_capital += excess * price_of(conn, matnr)
    working_capital = round(working_capital, 2)

    revenue = round(revenue, 2)
    score = revenue + 0.3 * working_capital + \
        {"HIGH": 500000, "MEDIUM": 100000, "LOW": 0}[stoppage] + 20000 * days_late

    c.update(title=_title(conn, c), revenue=revenue, working_capital=working_capital,
             sales=sorted(sales.values(), key=lambda s: -s["value"]),
             oems=sorted(oems), orders_hit=orders_hit[:20], hops=hops[:12],
             stoppage=stoppage, days_late=days_late, impact_score=round(score, 2))
    c["reasoning"] = _reasoning(conn, c, today)
    return c


def _title(conn, c: dict) -> str:
    mats = sorted(set(c["materials"]))
    first = maktx(conn, mats[0])
    if c["ctype"] == "late_vendor_po":
        n_po = len({e["DELNR"] for e in c["exceptions"]})
        return (f"{vendor_name(conn, c['lifnr'])} is running late on {n_po} "
                f"purchase order(s)")
    if c["ctype"] == "leadtime_mismatch":
        return (f"Supplier lead times are set too low for {len(mats)} materials - "
                f"orders keep going out late")
    if c["ctype"] == "stock_elsewhere":
        m = mats[0]
        f = c["facts"][m]
        return (f"{first} is short in {PLANT_NAME.get(PLANT, PLANT)} while "
                f"{PLANT_NAME.get(f['other_plant'], f['other_plant'])} holds stock")
    if c["ctype"] == "overdue_planned_order":
        return f"A supply plan for {first} was never sent to purchasing"
    if c["ctype"] == "blocked_stock":
        return f"{first} is stuck on quality hold while the line runs short"
    if c["ctype"] == "stale_safety_stock":
        return f"Safety stock for {first} is set far too high"
    if c["ctype"] == "overdue_po":
        return f"A purchase order for {first} is overdue"
    return f"Minor alerts on {', '.join(mats)} - keeping watch"


def _reasoning(conn, c: dict, today: date) -> str:
    """Streamed explanation for the card - plain language first, SAP refs in
    parentheses so a buyer can read it and a key user can verify it."""
    lines = []
    t = c["ctype"]
    if t == "late_vendor_po":
        vn = vendor_name(conn, c["lifnr"])
        lines.append(f"I found {len(c['exceptions'])} late-supply alerts and they all "
                     f"trace back to one supplier: {vn} (vendor {c['lifnr']}).")
        for e in c["exceptions"]:
            if e["AUSNR"] == "10":
                days = (db.from_dats(e["DAT00"]) - db.from_dats(e["DAT01"])).days
                lines.append(f"{maktx(conn, e['MATNR'])}: the order (PO {e['DELNR']}) "
                             f"is due {db.pretty(e['DAT00'])}, but production needs it "
                             f"by {db.pretty(e['DAT01'])} - {days} days too late.")
    elif t == "leadtime_mismatch":
        for m in sorted(set(c["materials"])):
            f = c["facts"][m]
            lines.append(f"{maktx(conn, m)} ({m}): the system assumes delivery in "
                         f"{f['marc'].get('PLIFZ'):.0f} days (PLIFZ), but the last "
                         f"{f['ekbe']['n']} deliveries actually took about "
                         f"{f['ekbe']['median']:.0f} days (receipt history, EKBE). "
                         f"Orders keep going out too late - today's open order is "
                         f"already overdue.")
        lines.append("Rushing this one order won't stop it happening again next "
                     "month: the lead-time setting itself needs to change.")
    elif t == "stock_elsewhere":
        m = c["materials"][0]
        f = c["facts"][m]
        lines.append(f"{maktx(conn, m)} ({m}) is running out in "
                     f"{PLANT_NAME.get(PLANT, PLANT)}, but the "
                     f"{PLANT_NAME.get(f['other_plant'], f['other_plant'])} warehouse "
                     f"holds {f['other_qty']:.0f} units ready to use.")
        if f.get("blocked"):
            lines.append(f"There are also {f['blocked']:.0f} units sitting in blocked "
                         f"stock here (a quality hold that was never released).")
        lines.append("The supplier's next delivery lands too late to protect "
                     "production - moving stock between our own plants is faster.")
    elif t == "blocked_stock":
        m = c["materials"][0]
        f = c["facts"][m]
        lines.append(f"{maktx(conn, m)} ({m}) is running out, but {f['blocked']:.0f} "
                     f"units are sitting in blocked stock right here in the plant - "
                     f"a goods-receipt lot that went on quality hold and was never "
                     f"dispositioned.")
        lines.append("The next supplier delivery lands too late to protect "
                     "production. Releasing the held lot (after a quality sign-off) "
                     "covers the gap immediately, at zero freight cost.")
    elif t == "overdue_planned_order":
        m = c["materials"][0]
        for e in c["exceptions"]:
            lines.append(f"The system planned a replenishment for {maktx(conn, m)} "
                         f"({m}) that should have started on {db.pretty(e['DAT00'])} - "
                         f"but it was never handed to purchasing, so no one has "
                         f"ordered it (planned order {e['DELNR']}).")
        lines.append("The material isn't needed for a while yet, so converting the "
                     "plan into a purchase requisition now keeps everything on time.")
    elif t == "stale_safety_stock":
        m = c["materials"][0]
        f = c["facts"][m]
        w = f["res"]["weekly_demand"]
        weeks = f["marc"].get("EISBE") / max(w, 1)
        lines.append(f"The safety-stock target for {maktx(conn, m)} ({m}) is set to "
                     f"{f['marc'].get('EISBE'):.0f} units - about {weeks:.1f} weeks of "
                     f"use. Real stock never actually runs out; the "
                     f"{sum(1 for e in c['exceptions'] if e['AUSNR'] == '96')} shortage "
                     f"alerts only exist because the target is inflated.")
        lines.append("The system has also ordered surplus supply chasing that target. "
                     "Right-sizing the setting clears the false alarms and frees up "
                     "cash tied in stock.")
    else:
        lines.append(f"{len(c['exceptions'])} minor alert(s) on "
                     f"{sorted(set(c['materials']))} - no clear pattern yet, so I'm "
                     "keeping watch rather than acting.")
    if c.get("hops"):
        lines.append("Traced through the plan: " + c["hops"][0] +
                     (f" (+{len(c['hops'])-1} more chains)" if len(c["hops"]) > 1 else ""))
    if c.get("revenue"):
        lines.append(f"If nothing changes, Rs {c['revenue']:,.0f} of committed "
                     f"vehicle builds are at risk across {len(c.get('sales', []))} "
                     f"program group(s); line-stoppage risk is {c['stoppage']}.")
    if c.get("working_capital"):
        lines.append(f"Cash tied up by the inflated target: "
                     f"~Rs {c['working_capital']:,.0f}.")
    return "\n".join(lines)


# ==========================================================================
# action proposals
# ==========================================================================

def build_action(conn, results: dict, c: dict, today: date) -> dict | None:
    t = c["ctype"]
    ops: list[dict] = []
    claimed: list[dict] = []
    value = 0.0
    title, tradeoffs = "", ""

    if t in ("late_vendor_po", "overdue_po"):
        for e in c["exceptions"]:
            if e["AUSNR"] not in ("10", "07"):
                continue
            new_dt = e["DAT01"] if e["AUSNR"] == "10" else db.dats(today + timedelta(days=6))
            eket = db.rows(conn, "SELECT * FROM EKET WHERE EBELN=? AND EBELP=?",
                           (e["DELNR"], e["DELPS"] or "00010"))
            for line in eket:
                if (line["MENGE"] or 0) > (line["WEMNG"] or 0):
                    ops.append({"bapi": "BAPI_PO_CHANGE", "op": "reschedule",
                                "ebeln": line["EBELN"], "ebelp": line["EBELP"],
                                "etenr": line["ETENR"], "new_eindt": new_dt,
                                "old_eindt": line["EINDT"]})
                    value += ((line["MENGE"] or 0) - (line["WEMNG"] or 0)) * \
                        _po_price(conn, line["EBELN"], line["EBELP"])
            claimed.append({"matnr": e["MATNR"], "ausnr": e["AUSNR"], "delnr": e["DELNR"]})
        title = "Pull the late deliveries forward to the dates production needs"
        tradeoffs = ("+ Protects the build schedule without changing any settings. "
                     "- Likely an expedite/freight surcharge; leans on supplier "
                     "goodwill, and the new date still needs their confirmation.")

    elif t == "leadtime_mismatch":
        for m in sorted(set(c["materials"])):
            f = c["facts"][m]
            new_plifz = int(round(f["ekbe"]["median"]))
            ops.append({"bapi": "BAPI_MATERIAL_SAVEDATA", "op": "set_param",
                        "matnr": m, "werks": PLANT,
                        "changes": {"PLIFZ": new_plifz},
                        "old": {"PLIFZ": f["marc"].get("PLIFZ")}})
            for e in c["exceptions"]:
                if e["MATNR"] != m:
                    continue
                eket = db.rows(conn, "SELECT * FROM EKET WHERE EBELN=?", (e["DELNR"],))
                for line in eket:
                    if (line["MENGE"] or 0) > (line["WEMNG"] or 0):
                        ops.append({"bapi": "BAPI_PO_CHANGE", "op": "reschedule",
                                    "ebeln": line["EBELN"], "ebelp": line["EBELP"],
                                    "etenr": line["ETENR"],
                                    "new_eindt": db.dats(today + timedelta(days=6)),
                                    "old_eindt": line["EINDT"]})
                        value += ((line["MENGE"] or 0) - (line["WEMNG"] or 0)) * \
                            _po_price(conn, line["EBELN"], line["EBELP"])
                claimed.append({"matnr": m, "ausnr": "07", "delnr": e["DELNR"]})
        title = "Set delivery lead times to what suppliers actually take, and chase the overdue orders"
        tradeoffs = ("+ Fixes the root cause so this stops recurring every month. "
                     "- Longer lead times mean ordering earlier and holding a bit "
                     "more pipeline stock; the overdue orders still need "
                     "supplier-confirmed dates.")

    elif t == "stock_elsewhere":
        m = c["materials"][0]
        f = c["facts"][m]
        res = f["res"]
        # cover demand until the vendor PO lands
        vendor_eindt = max((r["date"] for r in res["receipts"]), default=db.dats(today))
        need = sum(d["qty"] for d in res["demands"] if d["date"] <= vendor_eindt)
        qty = max(0.0, need - res["stock"] + 0.5 * res["weekly_demand"])
        qty = float(int(qty + 1))
        qty = min(qty, f["other_qty"])
        ops.append({"bapi": "BAPI_PO_CREATE1", "op": "create_sto", "matnr": m,
                    "qty": qty, "from_werks": f["other_plant"], "to_werks": PLANT,
                    "eindt": db.dats(today + timedelta(days=3))})
        value = qty * price_of(conn, m)
        for e in c["exceptions"]:
            claimed.append({"matnr": m, "ausnr": e["AUSNR"], "delnr": e["DELNR"]})
        title = (f"Move {qty:.0f} units of {maktx(conn, m)} from "
                 f"{PLANT_NAME.get(f['other_plant'], f['other_plant'])} "
                 f"(3-day transit)")
        tradeoffs = ("+ Fastest recovery - the stock already exists in our network, "
                     "no supplier involved. - Thins the other plant's buffer and adds "
                     f"freight; releasing the {f.get('blocked', 0):.0f} blocked units "
                     "here would be cheaper but needs a quality sign-off, which is "
                     "slower.")

    elif t == "blocked_stock":
        m = c["materials"][0]
        f = c["facts"][m]
        res = f["res"]
        vendor_eindt = max((r["date"] for r in res["receipts"]), default=db.dats(today))
        need = sum(d["qty"] for d in res["demands"] if d["date"] <= vendor_eindt)
        qty = max(0.0, need - res["stock"] + 0.5 * res["weekly_demand"])
        qty = min(float(int(qty + 1)), f["blocked"])
        ops.append({"bapi": "BAPI_GOODSMVT_CREATE", "op": "release_blocked",
                    "matnr": m, "werks": PLANT, "qty": qty})
        value = qty * price_of(conn, m)
        for e in c["exceptions"]:
            claimed.append({"matnr": m, "ausnr": e["AUSNR"], "delnr": e["DELNR"]})
        title = (f"Release {qty:.0f} units of {maktx(conn, m)} from quality hold "
                 f"(movement 343)")
        tradeoffs = ("+ Instant and free - the stock is already in the building, "
                     "no supplier or freight involved. - Needs the quality team's "
                     "sign-off first; only right if the hold was procedural (a "
                     "missing certificate, not an actual defect).")

    elif t == "overdue_planned_order":
        m = c["materials"][0]
        marc = c["facts"][m]["marc"]
        for e in c["exceptions"]:
            plaf = db.one(conn, "SELECT * FROM PLAF WHERE PLNUM=?", (e["DELNR"],))
            if not plaf:
                continue
            lfdat = db.dats(today + timedelta(
                days=int((marc.get("PLIFZ") or 7) + (marc.get("WEBAZ") or 1))))
            ops.append({"bapi": "BAPI_PLANNEDORDER_CONVERT", "op": "convert",
                        "plnum": e["DELNR"], "matnr": m, "qty": plaf["GSMNG"],
                        "lfdat": lfdat, "flief": plaf["FLIEF"]})
            value += (plaf["GSMNG"] or 0) * price_of(conn, m)
            claimed.append({"matnr": m, "ausnr": e["AUSNR"], "delnr": e["DELNR"]})
        title = f"Send the overdue supply plan to purchasing ({maktx(conn, m)})"
        tradeoffs = ("+ Low risk - hands the need to purchasing while the dates "
                     "still hold. - Commits spend a little earlier; the quantity is "
                     "locked once the requisition becomes an order.")

    elif t == "stale_safety_stock":
        m = c["materials"][0]
        f = c["facts"][m]
        res = f["res"]
        new_eisbe = max(0, int(0.9 * res["min_physical"]))
        ops.append({"bapi": "BAPI_MATERIAL_SAVEDATA", "op": "set_param",
                    "matnr": m, "werks": PLANT, "changes": {"EISBE": new_eisbe},
                    "old": {"EISBE": f["marc"].get("EISBE")}})
        for e in c["exceptions"]:
            claimed.append({"matnr": m, "ausnr": e["AUSNR"], "delnr": e["DELNR"]})
        # cancel surplus receipts whose removal keeps min balance >= new EISBE;
        # cancel at schedule-line level so sibling deliveries survive
        for rec in _safe_cancellations(res, new_eisbe):
            if rec["delkz"] in ("BE", "U1"):
                ops.append({"bapi": "BAPI_PO_CHANGE", "op": "delete_schedule_line",
                            "ebeln": rec["delnr"], "ebelp": rec["delps"],
                            "etenr": rec.get("delet", "")})
            elif rec["delkz"] == "PA":
                ops.append({"bapi": "BAPI_PLANNEDORDER_DELETE", "op": "delete_plaf",
                            "plnum": rec["delnr"]})
            value += rec["qty"] * price_of(conn, m)
        title = (f"Right-size the safety stock for {maktx(conn, m)} "
                 f"({f['marc'].get('EISBE'):.0f} -> {new_eisbe}) and cancel the "
                 f"surplus supply")
        tradeoffs = ("+ Clears the false alarms and frees up cash tied in stock. "
                     "- A thinner buffer against genuine demand spikes; worth "
                     "revisiting at the next planning cycle.")
    else:
        return None

    if not ops:
        return None
    return {"ctype_action": _action_type(t), "title": title, "tradeoffs": tradeoffs,
            "ops": ops, "claimed": claimed, "value": round(value, 2)}


def _action_type(ctype: str) -> str:
    return {"late_vendor_po": "expedite_po", "overdue_po": "expedite_po",
            "leadtime_mismatch": "fix_leadtime", "stock_elsewhere": "create_sto",
            "overdue_planned_order": "convert_planned_to_pr",
            "stale_safety_stock": "fix_safety_stock",
            "blocked_stock": "release_blocked"}[ctype]


def _po_price(conn, ebeln: str, ebelp: str) -> float:
    r = db.one(conn, "SELECT NETPR, PEINH FROM EKPO WHERE EBELN=? AND EBELP=?",
               (ebeln, ebelp))
    return (r["NETPR"] or 0) / (r["PEINH"] or 1) if r else 0.0


def _safe_cancellations(res: dict, new_eisbe: float) -> list[dict]:
    """Fully-unpegged receipts we can cancel while keeping projected physical
    balance >= the new safety stock (simulated before recommending)."""
    unpegged = [r for r in res["receipts"]
                if r["left"] >= r["qty"] - 1e-9 and not res["pegs"].get(
                    mrp_engine.element_key(r))]
    keep_out: list[dict] = []
    removed: set[str] = set()
    # biggest first: a small free schedule line must not lock out cancelling
    # the actual surplus document
    for rec in sorted(unpegged, key=lambda r: (-r["qty"], r["date"])):
        trial = removed | {mrp_engine.element_key(rec)}
        bal = res["stock"]
        ok = True
        events = sorted([("R", r) for r in res["receipts"]
                         if mrp_engine.element_key(r) not in trial] +
                        [("D", d) for d in res["demands"]],
                        key=lambda e: (e[1]["date"], 0 if e[0] == "R" else 1))
        for kind, el in events:
            bal += el["qty"] if kind == "R" else -el["qty"]
            if kind == "D" and bal < new_eisbe:
                ok = False
                break
        if ok:
            removed = trial
            keep_out.append(rec)
    return keep_out


# ==========================================================================
# simulated BAPIs (each returns before-image snapshots)
# ==========================================================================

def apply_op(conn, op: dict, today: date) -> list[dict]:
    snaps: list[dict] = []
    b = op["bapi"]
    if b == "BAPI_PO_CHANGE" and op["op"] == "reschedule":
        snaps.append(db.snapshot(conn, "EKET", "EBELN=? AND EBELP=? AND ETENR=?",
                                 (op["ebeln"], op["ebelp"], op["etenr"])))
        conn.execute("UPDATE EKET SET EINDT=?, SLFDT=? WHERE EBELN=? AND EBELP=? AND ETENR=?",
                     (op["new_eindt"], op["new_eindt"],
                      op["ebeln"], op["ebelp"], op["etenr"]))
        snaps.append(db.snapshot(conn, "EKKO", "EBELN=?", (op["ebeln"],)))
        conn.execute("UPDATE EKKO SET AEDAT=? WHERE EBELN=?",
                     (db.dats(today), op["ebeln"]))
    elif b == "BAPI_PO_CHANGE" and op["op"] == "delete_item":
        snaps.append(db.snapshot(conn, "EKPO", "EBELN=? AND EBELP=?",
                                 (op["ebeln"], op["ebelp"])))
        conn.execute("UPDATE EKPO SET LOEKZ='L' WHERE EBELN=? AND EBELP=?",
                     (op["ebeln"], op["ebelp"]))
    elif b == "BAPI_PO_CHANGE" and op["op"] == "delete_schedule_line":
        snaps.append(db.snapshot(conn, "EKET", "EBELN=? AND EBELP=? AND ETENR=?",
                                 (op["ebeln"], op["ebelp"], op["etenr"])))
        conn.execute("DELETE FROM EKET WHERE EBELN=? AND EBELP=? AND ETENR=?",
                     (op["ebeln"], op["ebelp"], op["etenr"]))
    elif b == "BAPI_PLANNEDORDER_DELETE":
        snaps.append(db.snapshot(conn, "PLAF", "PLNUM=?", (op["plnum"],)))
        snaps.append(db.snapshot(conn, "RESB", "PLNUM=?", (op["plnum"],)))
        conn.execute("DELETE FROM RESB WHERE PLNUM=?", (op["plnum"],))
        conn.execute("DELETE FROM PLAF WHERE PLNUM=?", (op["plnum"],))
    elif b == "BAPI_PLANNEDORDER_CONVERT":
        banfn = _next_banfn(conn)
        snaps.append(db.snapshot(conn, "PLAF", "PLNUM=?", (op["plnum"],)))
        snaps.append(db.snapshot(conn, "EBAN", "BANFN=?", (banfn,)))
        conn.execute("DELETE FROM PLAF WHERE PLNUM=?", (op["plnum"],))
        db.insert(conn, "EBAN", {
            "BANFN": banfn, "BNFPO": "00010", "MATNR": op["matnr"], "WERKS": PLANT,
            "LGORT": "0001", "MENGE": op["qty"], "MEINS": "ST",
            "BADAT": db.dats(today), "LFDAT": op["lfdat"], "FRGDT": db.dats(today),
            "EKGRP": "001", "FLIEF": op.get("flief", ""), "DISPO": "M01",
            "BSART": "NB", "ESTKZ": "B", "STATU": "N", "LOEKZ": "", "PSTYP": "0",
            "KNTTP": "", "AFNAM": "MRP-AGENT", "BEDNR": op["plnum"], "PREIS": 0})
        op["banfn"] = banfn
    elif b == "BAPI_PO_CREATE1" and op["op"] == "create_sto":
        ebeln = _next_sto_ebeln(conn)
        snaps.append(db.snapshot(conn, "EKKO", "EBELN=?", (ebeln,)))
        snaps.append(db.snapshot(conn, "EKPO", "EBELN=?", (ebeln,)))
        snaps.append(db.snapshot(conn, "EKET", "EBELN=?", (ebeln,)))
        db.insert(conn, "EKKO", {"EBELN": ebeln, "BUKRS": "1000", "BSTYP": "F",
                                 "BSART": "UB", "LIFNR": "", "RESWK": op["from_werks"],
                                 "EKORG": "1000", "EKGRP": "001", "WAERS": "INR",
                                 "BEDAT": db.dats(today), "AEDAT": db.dats(today),
                                 "ERNAM": "MRP-AGENT", "ZTERM": "", "STATU": "",
                                 "FRGKE": "R"})
        price = 0.0
        db.insert(conn, "EKPO", {"EBELN": ebeln, "EBELP": "00010",
                                 "MATNR": op["matnr"], "WERKS": op["to_werks"],
                                 "LGORT": "0001", "MENGE": op["qty"], "MEINS": "ST",
                                 "NETPR": price, "PEINH": 1, "NETWR": 0, "ELIKZ": "",
                                 "LOEKZ": "", "PSTYP": "7", "KNTTP": "", "MATKL": "RO",
                                 "PLIFZ": 3})
        db.insert(conn, "EKET", {"EBELN": ebeln, "EBELP": "00010", "ETENR": "0001",
                                 "EINDT": op["eindt"], "SLFDT": op["eindt"],
                                 "MENGE": op["qty"], "WEMNG": 0, "BANFN": "",
                                 "BNFPO": ""})
        op["ebeln"] = ebeln
    elif b == "BAPI_PO_CREATE1" and op["op"] == "create_po":
        ebeln = _next_nb_ebeln(conn)
        snaps.append(db.snapshot(conn, "EKKO", "EBELN=?", (ebeln,)))
        snaps.append(db.snapshot(conn, "EKPO", "EBELN=?", (ebeln,)))
        snaps.append(db.snapshot(conn, "EKET", "EBELN=?", (ebeln,)))
        db.insert(conn, "EKKO", {"EBELN": ebeln, "BUKRS": "1000", "BSTYP": "F",
                                 "BSART": "NB", "LIFNR": op["lifnr"], "RESWK": "",
                                 "EKORG": "1000", "EKGRP": "001", "WAERS": "INR",
                                 "BEDAT": db.dats(today), "AEDAT": db.dats(today),
                                 "ERNAM": "SUPPLY-PLANNER", "ZTERM": "", "STATU": "",
                                 "FRGKE": "R"})
        db.insert(conn, "EKPO", {"EBELN": ebeln, "EBELP": "00010",
                                 "MATNR": op["matnr"], "WERKS": op.get("werks", PLANT),
                                 "LGORT": "0001", "MENGE": op["qty"], "MEINS": "ST",
                                 "NETPR": op.get("netpr", 0), "PEINH": 1,
                                 "NETWR": round(op["qty"] * (op.get("netpr") or 0), 2),
                                 "ELIKZ": "", "LOEKZ": "", "PSTYP": "0", "KNTTP": "",
                                 "MATKL": "RO", "PLIFZ": op.get("plifz", 0)})
        db.insert(conn, "EKET", {"EBELN": ebeln, "EBELP": "00010", "ETENR": "0001",
                                 "EINDT": op["eindt"], "SLFDT": op["eindt"],
                                 "MENGE": op["qty"], "WEMNG": 0, "BANFN": "",
                                 "BNFPO": ""})
        op["ebeln"] = ebeln
    elif b == "BAPI_GOODSMVT_CREATE" and op["op"] == "release_blocked":
        # movement 343: blocked stock -> unrestricted use
        snaps.append(db.snapshot(conn, "MARD", "MATNR=? AND WERKS=?",
                                 (op["matnr"], op["werks"])))
        conn.execute("UPDATE MARD SET LABST = LABST + ?, SPEME = MAX(0, SPEME - ?) "
                     "WHERE MATNR=? AND WERKS=? AND SPEME > 0",
                     (op["qty"], op["qty"], op["matnr"], op["werks"]))
    elif b == "BAPI_MATERIAL_SAVEDATA":
        snaps.append(db.snapshot(conn, "MARC", "MATNR=? AND WERKS=?",
                                 (op["matnr"], op["werks"])))
        sets = ", ".join(f"{k}=?" for k in op["changes"])
        conn.execute(f"UPDATE MARC SET {sets} WHERE MATNR=? AND WERKS=?",
                     tuple(op["changes"].values()) + (op["matnr"], op["werks"]))
    else:
        raise ValueError(f"unknown BAPI op: {op}")
    return snaps


def _next_banfn(conn) -> str:
    r = db.one(conn, "SELECT MAX(BANFN) AS M FROM EBAN")
    return str(int(r["M"]) + 1) if r and r["M"] else "1000000001"


def _next_sto_ebeln(conn) -> str:
    r = db.one(conn, "SELECT MAX(EBELN) AS M FROM EKKO WHERE BSART='UB'")
    return str(int(r["M"]) + 1) if r and r["M"] else "4700000001"


def _next_nb_ebeln(conn) -> str:
    r = db.one(conn, "SELECT MAX(EBELN) AS M FROM EKKO WHERE BSART='NB'")
    return str(int(r["M"]) + 1) if r and r["M"] else "4500000001"


# ==========================================================================
# action lifecycle: execute / verify / approve / reject / undo
# ==========================================================================

def execute_action(conn, action_id: str, actor: str) -> dict:
    a = db.one(conn, "SELECT * FROM ZACTION WHERE ACTION_ID=?", (action_id,))
    if not a:
        raise ValueError(f"unknown action {action_id}")
    if a["STATUS"] not in ("proposed", "pending_approval"):
        raise ValueError(f"action {action_id} is {a['STATUS']}, cannot execute")
    today = date.today()
    ops = json.loads(a["PARAMS"])
    snaps: list[dict] = []
    for op in ops:
        snaps += apply_op(conn, op, today)
    status = "auto_executed" if actor == "agent" else "executed"
    conn.execute("""UPDATE ZACTION SET STATUS=?, BEFORE_IMAGE=?, PARAMS=?, ACTOR=?,
                    EXECUTED_AT=?, UPDATED_AT=? WHERE ACTION_ID=?""",
                 (status, db.snap_dumps(snaps), json.dumps(ops), actor,
                  now_ts(), now_ts(), action_id))
    log(conn, actor, "execute", action_id, a["CAUSE_ID"],
        f"{len(ops)} BAPI op(s) applied")
    conn.commit()
    return verify_action(conn, action_id)


def verify_action(conn, action_id: str) -> dict:
    """Re-run the MRP logic on the mutated tables and confirm the claimed
    exceptions cleared."""
    a = db.one(conn, "SELECT * FROM ZACTION WHERE ACTION_ID=?", (action_id,))
    cause = db.one(conn, "SELECT * FROM ZCAUSE WHERE CAUSE_ID=?", (a["CAUSE_ID"],))
    claimed = json.loads(cause["EXCEPTIONS"]) if cause else []
    mats = sorted({(cl["matnr"], PLANT) for cl in claimed})
    results = mrp_engine.run_mrp(conn, materials=list(mats))
    remaining = []
    for cl in claimed:
        for e in mrp_engine.all_exceptions(results):
            if e["MATNR"] == cl["matnr"] and e["AUSNR"] == cl["ausnr"] and \
                    (not cl.get("delnr") or e["DELNR"] == cl["delnr"]):
                remaining.append(cl)
                break
    ok = not remaining
    note = "exception(s) cleared on MRP re-run" if ok else \
        f"still open: {remaining}"
    conn.execute("UPDATE ZACTION SET VERIFIED=?, VERIFY_NOTE=?, UPDATED_AT=? "
                 "WHERE ACTION_ID=?",
                 ("VERIFIED" if ok else "FAILED", note, now_ts(), action_id))
    if cause:
        conn.execute("UPDATE ZCAUSE SET STATUS=?, UPDATED_AT=? WHERE CAUSE_ID=?",
                     ("verified" if ok else "verify_failed", now_ts(), a["CAUSE_ID"]))
    log(conn, "agent", "verify", action_id, a["CAUSE_ID"], note)
    conn.commit()
    return {"verified": ok, "note": note}


def approve_action(conn, action_id: str, actor: str, edited_ops: list | None = None) -> dict:
    a = db.one(conn, "SELECT * FROM ZACTION WHERE ACTION_ID=?", (action_id,))
    if not a:
        raise ValueError(f"unknown action {action_id}")
    if a["STATUS"] != "pending_approval":
        raise ValueError(f"action {action_id} is {a['STATUS']}")
    # Segregation of duties for the two decisions that can silently create
    # quality or planning risk.  Other actions retain the demo's flexible
    # planner/buyer approval while still exposing their named owner in the UI.
    actor_l = actor.lower()
    if a["ACTION_TYPE"] == "release_blocked" and not any(
            token in actor_l for token in ("quality", "qa")):
        raise ValueError("blocked stock requires Quality-team approval")
    if a["ACTION_TYPE"] in ("fix_leadtime", "fix_safety_stock") and not any(
            token in actor_l for token in ("master", "data owner")):
        raise ValueError("planning-parameter changes require Master-data-owner approval")
    if edited_ops is not None:
        conn.execute("UPDATE ZACTION SET PARAMS=?, EDITED='X', UPDATED_AT=? "
                     "WHERE ACTION_ID=?",
                     (json.dumps(edited_ops), now_ts(), action_id))
        log(conn, actor, "edit", action_id, a["CAUSE_ID"],
            "planner adjusted quantities/dates before approval")
    log(conn, actor, "approve", action_id, a["CAUSE_ID"], "")
    conn.commit()
    return execute_action(conn, action_id, actor)


def reject_action(conn, action_id: str, actor: str, reason: str) -> None:
    if not reason or not reason.strip():
        raise ValueError("a rejection reason is required")
    a = db.one(conn, "SELECT * FROM ZACTION WHERE ACTION_ID=?", (action_id,))
    if not a:
        raise ValueError(f"unknown action {action_id}")
    conn.execute("UPDATE ZACTION SET STATUS='rejected', REJECT_REASON=?, ACTOR=?, "
                 "UPDATED_AT=? WHERE ACTION_ID=?",
                 (reason.strip(), actor, now_ts(), action_id))
    conn.execute("UPDATE ZCAUSE SET STATUS='rejected', UPDATED_AT=? WHERE CAUSE_ID=?",
                 (now_ts(), a["CAUSE_ID"]))
    log(conn, actor, "reject", action_id, a["CAUSE_ID"], reason.strip())
    conn.commit()


def undo_action(conn, action_id: str, actor: str) -> None:
    a = db.one(conn, "SELECT * FROM ZACTION WHERE ACTION_ID=?", (action_id,))
    if not a or a["STATUS"] not in ("executed", "auto_executed"):
        raise ValueError("only executed actions can be undone")
    snaps = db.snap_loads(a["BEFORE_IMAGE"] or "[]")
    for snap in reversed(snaps):
        db.restore(conn, snap)
    conn.execute("UPDATE ZACTION SET STATUS='undone', VERIFIED='', VERIFY_NOTE='', "
                 "UPDATED_AT=? WHERE ACTION_ID=?", (now_ts(), action_id))
    conn.execute("UPDATE ZCAUSE SET STATUS='reopened', UPDATED_AT=? WHERE CAUSE_ID=?",
                 (now_ts(), a["CAUSE_ID"]))
    log(conn, actor, "undo", action_id, a["CAUSE_ID"],
        f"restored {len(snaps)} table snapshot(s)")
    # refresh MRP list for affected materials
    cause = db.one(conn, "SELECT * FROM ZCAUSE WHERE CAUSE_ID=?", (a["CAUSE_ID"],))
    if cause:
        mats = sorted({(cl["matnr"], PLANT) for cl in json.loads(cause["EXCEPTIONS"])})
        mrp_engine.run_mrp(conn, materials=list(mats))
    conn.commit()


# ==========================================================================
# the scan: one full agent cycle, yielded as UI events
# ==========================================================================

def scan(conn: sqlite3.Connection, today: date | None = None):
    """Generator of event dicts consumed by the SSE endpoint (or tests)."""
    today = today or date.today()
    cfg = get_config(conn)

    yield {"type": "status", "status": "Monitoring"}
    yield {"type": "narration", "text": "Checking supply and demand for every material "
                                        "in the plant (MRP run)..."}
    results = mrp_engine.run_mrp(conn, today=today)
    excs = mrp_engine.all_exceptions(results)
    n_mat = len({e["MATNR"] for e in excs})
    yield {"type": "narration",
           "text": f"Found {len(excs)} alert(s) on {n_mat} of {len(results)} "
                   f"materials. Digging into what's behind them..."}
    yield {"type": "status", "status": "Diagnosing"}

    # wipe previous open state; keep executed/rejected history
    conn.execute("DELETE FROM ZCAUSE")
    conn.execute("DELETE FROM ZACTION WHERE STATUS IN ('proposed','pending_approval')")
    conn.commit()

    # ids must continue past the kept history: action inserts collide otherwise,
    # and a reused cause id would inherit an old scan's action in the UI
    r = db.one(conn, "SELECT MAX(CAST(SUBSTR(ACTION_ID, 2) AS INTEGER)) AS M FROM ZACTION")
    next_action_no = (r["M"] or 0) + 1
    r = db.one(conn, "SELECT VALUE FROM ZCONFIG WHERE PARAM='next_cause_no'")
    next_cause_no = int(r["VALUE"]) if r else 1

    causes = diagnose(conn, results, today)
    conn.execute("INSERT OR REPLACE INTO ZCONFIG VALUES ('next_cause_no', ?)",
                 (str(next_cause_no + len(causes)),))
    conn.commit()
    actionable = [c for c in causes if c["ctype"] != "review"]
    yield {"type": "narration",
           "text": f"Traced every alert back to its source - the {len(excs)} alerts "
                   f"boil down to {len(causes)} root cause(s), {len(actionable)} of "
                   f"which I can fix."}

    queue_n = auto_n = 0
    for i, c in enumerate(causes, start=1):
        cause_id = f"RC{next_cause_no + i - 1:02d}"
        c["cause_id"] = cause_id
        action = build_action(conn, results, c, today) if c["ctype"] != "review" else None
        claimed = action["claimed"] if action else \
            [{"matnr": e["MATNR"], "ausnr": e["AUSNR"], "delnr": e["DELNR"]}
             for e in c["exceptions"]]
        db.insert(conn, "ZCAUSE", {
            "CAUSE_ID": cause_id, "CAUSE_TYPE": c["ctype"],
            "CAUSE_KEY": "|".join(str(k) for k in c["key"]), "TITLE": c["title"],
            "DIAGNOSIS": c["title"], "REASONING": c["reasoning"],
            "MATERIALS": json.dumps(sorted(set(c["materials"]))),
            "EXCEPTIONS": json.dumps(claimed),
            "PEGGING": json.dumps({"hops": c["hops"], "sales": c["sales"],
                                   "orders_hit": c["orders_hit"]}),
            "REVENUE_AT_RISK": c["revenue"],
            "ORDERS_AFFECTED": json.dumps([s["vbeln"] for s in c["sales"]]),
            "OEMS_AFFECTED": json.dumps(c["oems"]),
            "STOPPAGE_RISK": c["stoppage"], "DAYS_LATE": c["days_late"],
            "IMPACT_SCORE": c["impact_score"],
            "STATUS": "diagnosed", "CREATED_AT": now_ts(), "UPDATED_AT": now_ts()})
        conn.commit()
        yield {"type": "card", "cause": public_cause(conn, cause_id)}
        yield {"type": "reasoning", "cause_id": cause_id, "text": c["reasoning"]}

        if not action:
            conn.execute("UPDATE ZCAUSE SET STATUS='monitoring' WHERE CAUSE_ID=?",
                         (cause_id,))
            conn.commit()
            yield {"type": "card", "cause": public_cause(conn, cause_id)}
            continue

        action_id = f"A{next_action_no:03d}"
        next_action_no += 1
        atype = action["ctype_action"]
        bapi, risk = ACTION_META[atype]
        auto_ok = (cfg["auto_execute_enabled"] and atype in cfg["auto_allowed_types"]
                   and action["value"] <= cfg["max_auto_value_inr"] and risk == "low")
        db.insert(conn, "ZACTION", {
            "ACTION_ID": action_id, "CAUSE_ID": cause_id, "ACTION_TYPE": atype,
            "BAPI": bapi, "TITLE": action["title"], "TRADEOFFS": action["tradeoffs"],
            "PARAMS": json.dumps(action["ops"]), "VALUE_INR": action["value"],
            "RISK": risk, "AUTO_ELIGIBLE": "X" if auto_ok else "",
            "STATUS": "proposed", "REJECT_REASON": "", "EDITED": "",
            "BEFORE_IMAGE": "", "VERIFIED": "", "VERIFY_NOTE": "", "ACTOR": "",
            "CREATED_AT": now_ts(), "EXECUTED_AT": "", "UPDATED_AT": now_ts()})
        conn.commit()

        if auto_ok:
            auto_n += 1
            yield {"type": "status", "status": "Executing"}
            yield {"type": "narration",
                   "text": f"{cause_id}: {risk} risk and Rs {action['value']:,.0f} is "
                           f"under your Rs {cfg['max_auto_value_inr']:,.0f} limit - "
                           f"fixing it now."}
            conn.execute("UPDATE ZCAUSE SET STATUS='executing' WHERE CAUSE_ID=?",
                         (cause_id,))
            conn.commit()
            v = execute_action(conn, action_id, "agent")
            yield {"type": "narration",
                   "text": f"{cause_id}: re-checked the plan - "
                           f"{'the alert is gone. Fixed and verified.' if v['verified'] else 'the alert is still there: ' + v['note']}"}
        else:
            queue_n += 1
            conn.execute("UPDATE ZACTION SET STATUS='pending_approval', UPDATED_AT=? "
                         "WHERE ACTION_ID=?", (now_ts(), action_id))
            conn.execute("UPDATE ZCAUSE SET STATUS='awaiting_approval' WHERE CAUSE_ID=?",
                         (cause_id,))
            conn.commit()
            log(conn, "agent", "queue", action_id, cause_id,
                f"Rs {action['value']:,.0f} {atype} routed to approval queue")
        yield {"type": "card", "cause": public_cause(conn, cause_id)}
        yield {"type": "queue", "queue": queue_state(conn)}

    yield {"type": "status", "status": "Awaiting approval" if queue_n else "Monitoring"}
    yield {"type": "narration",
           "text": (f"Done: {len(causes)} root cause(s) - {auto_n} fixed and verified "
                    f"automatically, {queue_n} waiting for your say-so."
                    if auto_n else
                    f"Done: {len(causes)} root cause(s), {queue_n} action(s) ready for "
                    "approval. No SAP changes were executed automatically.")}
    yield {"type": "done", "summary": {"exceptions": len(excs), "causes": len(causes),
                                       "auto": auto_n, "queued": queue_n}}


# ==========================================================================
# state readers for the API
# ==========================================================================

def public_cause(conn, cause_id: str) -> dict:
    c = db.one(conn, "SELECT * FROM ZCAUSE WHERE CAUSE_ID=?", (cause_id,))
    if not c:
        return {}
    a = db.one(conn, "SELECT * FROM ZACTION WHERE CAUSE_ID=? "
                     "ORDER BY ACTION_ID DESC", (cause_id,))
    decision = _decision_context(conn, dict(c), dict(a) if a else None)
    return {
        "cause_id": c["CAUSE_ID"], "ctype": c["CAUSE_TYPE"], "title": c["TITLE"],
        "reasoning": c["REASONING"], "materials": json.loads(c["MATERIALS"]),
        "exceptions": json.loads(c["EXCEPTIONS"]),
        "pegging": json.loads(c["PEGGING"] or "{}"),
        "revenue_at_risk": c["REVENUE_AT_RISK"],
        "orders_affected": json.loads(c["ORDERS_AFFECTED"] or "[]"),
        "oems": json.loads(c["OEMS_AFFECTED"] or "[]"),
        "stoppage_risk": c["STOPPAGE_RISK"], "days_late": c["DAYS_LATE"],
        "impact_score": c["IMPACT_SCORE"], "status": c["STATUS"],
        **decision,
        "action": public_action(a) if a else None,
    }


def _decision_context(conn, c: dict, action: dict | None) -> dict:
    """Planner-facing fields derived from persisted evidence, not an opaque score."""
    exceptions = json.loads(c.get("EXCEPTIONS") or "[]")
    pegging = json.loads(c.get("PEGGING") or "{}")
    materials = json.loads(c.get("MATERIALS") or "[]")
    numbers = {e.get("ausnr") for e in exceptions}
    ctype = c.get("CAUSE_TYPE") or "review"

    if ctype == "stale_safety_stock" or numbers and numbers <= {"15", "20", "25"}:
        decision_queue = "release_cash"
    elif (c.get("STOPPAGE_RISK") == "HIGH" or ctype in
          ("stock_elsewhere", "blocked_stock") or numbers & {"26", "40"}):
        decision_queue = "protect_production"
    else:
        decision_queue = "stabilize_inbound"

    risk_dates: list[date] = []
    shortage_qty = 0.0
    for matnr in materials:
        kp = db.one(conn, "SELECT DTNUM, BERW1 FROM MDKP WHERE MATNR=? AND PLWRK=?",
                    (matnr, PLANT))
        if not kp:
            continue
        shortage_qty += max(0.0, -(kp.get("BERW1") or 0))
        for row in db.rows(conn, "SELECT AUSNR, DAT00, DAT01 FROM MDTB WHERE DTNUM=? "
                           "AND AUSNR != ''", (kp["DTNUM"],)):
            if numbers and row["AUSNR"] not in numbers:
                continue
            ds = row["DAT01"] if row["AUSNR"] == "10" and row["DAT01"] else row["DAT00"]
            if ds:
                risk_dates.append(db.from_dats(ds))
    earliest = min(risk_dates) if risk_dates else None
    days_to_risk = max(0, (earliest - date.today()).days) if earliest else None

    if decision_queue == "release_cash":
        priority = "P3"
        priority_reason = "Avoidable inventory or committed supply"
    elif (decision_queue == "protect_production" and
          (c.get("STOPPAGE_RISK") == "HIGH" or
           (days_to_risk is not None and days_to_risk <= 7))):
        priority = "P1"
        priority_reason = "Production exposure within 7 days"
    elif (decision_queue == "protect_production" or
          c.get("STOPPAGE_RISK") == "MEDIUM" or
          (decision_queue == "stabilize_inbound" and
           days_to_risk is not None and days_to_risk <= 21)):
        priority = "P2"
        priority_reason = ("Material exposure within 21 days" if days_to_risk is not None
                           and days_to_risk <= 21 else "Inbound plan requires intervention")
    else:
        priority = "P3"
        priority_reason = "Planning-horizon exception"

    sales: dict[str, dict] = {}
    for s in pegging.get("sales", []):
        key = f"{s.get('vbeln')}/{s.get('posnr')}"
        if key not in sales or (s.get("qty") or 0) > (sales[key].get("qty") or 0):
            sales[key] = s
    units = round(sum(s.get("qty") or 0 for s in sales.values()), 1)
    production_orders = {o.get("nr") for o in pegging.get("orders_hit", [])
                         if o.get("kind") == "FE" and o.get("nr")}
    doc_count = len({e.get("delnr") for e in exceptions if e.get("delnr")})
    evidence = [f"{len(exceptions)} SAP MRP exception(s)"]
    if doc_count:
        evidence.append(f"{doc_count} linked supply document(s)")
    if pegging.get("hops"):
        evidence.append(f"{len(pegging['hops'])} BOM/pegging chain(s)")
    confidence = "LOW" if ctype == "review" else "MEDIUM" if ctype == "blocked_stock" else "HIGH"
    as_of = db.one(conn, "SELECT MAX(DSDAT) AS D FROM MDKP WHERE PLWRK=?", (PLANT,))
    action_type = action.get("ACTION_TYPE") if action else ""
    return {
        "decision_queue": decision_queue,
        "priority": priority,
        "priority_reason": priority_reason,
        "earliest_risk_date": db.dats(earliest) if earliest else "",
        "days_to_risk": days_to_risk,
        "shortage_qty": round(shortage_qty, 1),
        "production_orders_at_risk": len(production_orders),
        "vehicle_units_at_risk": units,
        "confidence": confidence,
        "evidence": evidence,
        "data_as_of": as_of["D"] if as_of else "",
        "approver": ACTION_APPROVER.get(action_type, "Material planner"),
        "approval_required": bool(action),
    }


def public_action(a) -> dict:
    if not a:
        return None
    a = dict(a)
    return {
        "action_id": a["ACTION_ID"], "cause_id": a["CAUSE_ID"],
        "type": a["ACTION_TYPE"], "bapi": a["BAPI"], "title": a["TITLE"],
        "tradeoffs": a["TRADEOFFS"], "ops": json.loads(a["PARAMS"] or "[]"),
        "value_inr": a["VALUE_INR"], "risk": a["RISK"],
        "auto_eligible": a["AUTO_ELIGIBLE"] == "X", "status": a["STATUS"],
        "reject_reason": a["REJECT_REASON"], "edited": a["EDITED"] == "X",
        "verified": a["VERIFIED"], "verify_note": a["VERIFY_NOTE"],
        "actor": a["ACTOR"], "executed_at": a["EXECUTED_AT"],
        "approver": ACTION_APPROVER.get(a["ACTION_TYPE"], "Material planner"),
        "approval_required": True,
    }


def causes_state(conn) -> list[dict]:
    ids = [r["CAUSE_ID"] for r in
           db.rows(conn, "SELECT CAUSE_ID FROM ZCAUSE ORDER BY IMPACT_SCORE DESC")]
    return [public_cause(conn, i) for i in ids]


def queue_state(conn) -> list[dict]:
    return [public_action(a) for a in
            db.rows(conn, "SELECT * FROM ZACTION WHERE STATUS='pending_approval' "
                          "ORDER BY VALUE_INR DESC")]


def log_state(conn, limit: int = 200) -> list[dict]:
    return db.rows(conn, "SELECT * FROM ZLOG ORDER BY LOG_ID DESC LIMIT ?", (limit,))
