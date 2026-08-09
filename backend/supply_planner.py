"""The supply planner agent: decides HOW to meet demand.

Where the inventory agent watches the current plan and fixes exceptions, the
supply planner generates the forward plan: net requirements per purchased
material, sourcing (buy from a vendor vs transfer from another plant), order
quantity/dates from lead times, and purchase-order recommendations that a
buyer reviews and releases. It also recommends trimming surplus supply.

Modelled on AWS Supply Chain "Auto Replenishment":
  * inventory policy per material: abs_level (safety stock, MARC.EISBE) or
    doc_dem (days-of-cover from average demand) when no safety stock is set
  * effective vendor lead time: receipt history (EKBE) overrides the static
    master-data value (MARC.PLIFZ) when history shows it is wrong
  * in-flight supply (open POs / PRs / planned orders) counts as inventory
  * output is PO requests, reviewed and *released* to the (simulated) ERP

State lives in ZSPLAN; releases are applied via the same simulated BAPI layer
as the inventory agent (before-images kept, so releases can be undone).
"""
from __future__ import annotations

import json
import math
import sqlite3
import statistics
from datetime import date, timedelta

from . import agent, db, mrp_engine

PLANT = agent.PLANT
DOC_DEM_DAYS = 7        # days-of-cover target when no safety stock is set
TRANSFER_DAYS = 3       # inter-plant transit time
LOT_ROUND = 10          # round order quantities up to packs of 10


# ==========================================================================
# helpers
# ==========================================================================

def ensure_table(conn: sqlite3.Connection) -> None:
    """Existing demo databases predate ZSPLAN — create it on first use."""
    from .sap_schema import TABLES
    conn.execute(TABLES["ZSPLAN"].replace("CREATE TABLE ZSPLAN",
                                          "CREATE TABLE IF NOT EXISTS ZSPLAN"))
    conn.commit()


def last_vendor(conn, matnr: str) -> str:
    """Preferred vendor: the most recent purchase order for the material."""
    r = db.one(conn, """
        SELECT k.LIFNR FROM EKKO k JOIN EKPO p ON p.EBELN = k.EBELN
        WHERE p.MATNR=? AND k.LIFNR != '' ORDER BY k.BEDAT DESC LIMIT 1""",
               (matnr,))
    return r["LIFNR"] if r else ""


def vendor_stats(conn, matnr: str) -> dict[str, dict]:
    """Per-vendor delivery record for a material from goods-receipt history:
    receipts, median actual lead time, and on-time rate vs the scheduled date."""
    recs = db.rows(conn, """
        SELECT k.LIFNR, b.BUDAT, k.BEDAT, e.EINDT FROM EKBE b
        JOIN EKKO k ON k.EBELN = b.EBELN
        JOIN EKET e ON e.EBELN = b.EBELN AND e.EBELP = b.EBELP
        WHERE b.MATNR = ? AND b.BEWTP = 'E' AND k.LIFNR != ''""", (matnr,))
    out: dict[str, dict] = {}
    for r in recs:
        s = out.setdefault(r["LIFNR"], {"lags": [], "on_time": 0, "n": 0})
        s["n"] += 1
        s["lags"].append((db.from_dats(r["BUDAT"]) - db.from_dats(r["BEDAT"])).days)
        if r["BUDAT"] <= r["EINDT"]:
            s["on_time"] += 1
    for s in out.values():
        s["median"] = statistics.median(s["lags"])
        s["rate"] = s["on_time"] / s["n"]
    return out


def choose_vendor(conn, matnr: str, plifz: float) -> tuple[str, float, str]:
    """AWS-style sourcing: pick the vendor by delivery reliability, not recency.
    Returns (vendor, planned lead-time days, note)."""
    stats = vendor_stats(conn, matnr)
    last = last_vendor(conn, matnr)
    if not stats:
        return last, float(plifz or DOC_DEM_DAYS), ""
    lifnr, s = max(stats.items(), key=lambda kv: (kv[1]["rate"], -kv[1]["median"]))
    lt = max(1.0, float(round(s["median"])))
    note = ""
    if last and lifnr != last and last in stats:
        ls = stats[last]
        note = (f"Switching supplier: {agent.vendor_name(conn, last)} delivered on "
                f"time {ls['on_time']} of {ls['n']} times (~{ls['median']:.0f} days "
                f"actual), while {agent.vendor_name(conn, lifnr)} was on time "
                f"{s['on_time']} of {s['n']} (~{s['median']:.0f} days).")
    elif plifz and lt > 1.5 * plifz:
        note = (f"Master data says {plifz:.0f} days, but the last {s['n']} "
                f"deliveries took ~{s['median']:.0f} — planning with reality.")
    return lifnr, lt, note


def _phys_walk(res: dict) -> list[tuple[str, float]]:
    """(date, projected physical balance) event points."""
    bal = res["stock"]
    out = []
    for el in res["elements"]:
        if el["delkz"] in ("WB", "SH"):
            continue
        bal += el["qty"]
        out.append((el["date"], bal))
    return out


# ==========================================================================
# plan generation
# ==========================================================================

def generate_plan(conn: sqlite3.Connection, today: date | None = None) -> dict:
    """Regenerate open recommendations (released/declined history is kept)."""
    today = today or date.today()
    ensure_table(conn)
    conn.execute("DELETE FROM ZSPLAN WHERE STATUS='open'")
    r = db.one(conn, "SELECT MAX(CAST(SUBSTR(REC_ID, 3) AS INTEGER)) AS M FROM ZSPLAN")
    next_no = (r["M"] or 0) + 1

    results = mrp_engine.run_mrp(conn, today=today, persist=False)
    n_buy = n_transfer = n_reduce = 0
    for (matnr, werks), res in sorted(results.items()):
        if werks != PLANT:
            continue
        marc = db.one(conn, "SELECT * FROM MARC WHERE MATNR=? AND WERKS=?",
                      (matnr, werks)) or {}
        if marc.get("BESKZ") != "F":
            continue           # the planner buys; in-house parts are production's job
        weekly = res["weekly_demand"]
        daily_dem = weekly / 7 if weekly else 0

        # inventory policy: safety stock if maintained AND believable, else
        # days-of-cover. An inflated safety setting must not drive purchases.
        eisbe = marc.get("EISBE") or 0
        stale = weekly > 0 and eisbe > 2.5 * weekly
        policy = "abs_level" if eisbe > 0 and not stale else "doc_dem"
        target = eisbe if policy == "abs_level" else round(DOC_DEM_DAYS * daily_dem, 1)
        stale_note = ((f" The safety-stock setting ({eisbe:,.0f} ≈ "
                       f"{eisbe / max(weekly, 1):.1f} weeks of use) looks inflated, "
                       f"so I'm planning to a {DOC_DEM_DAYS}-day cover instead — "
                       f"the inventory agent flags the setting itself.")
                      if stale else "")

        walk = _phys_walk(res) or [(db.dats(today), res["stock"])]
        min_bal = min(b for _, b in walk)
        breach = next(((d, b) for d, b in walk if b < target or b < 0), None)
        price = agent.price_of(conn, matnr, PLANT)
        mat_recs: list[dict] = []

        # ---- shortage: transfer if our own network can cover it, else buy ----
        if breach:
            shortfall = max(target - min_bal, -min_bal)
            qty = math.ceil(shortfall / LOT_ROUND) * LOT_ROUND
            need_by = breach[0]
            depth = -min_bal        # how deep the stockout goes (may be negative)
            other = db.one(conn, """SELECT WERKS, SUM(LABST) AS L FROM MARD
                WHERE MATNR=? AND WERKS != ? GROUP BY WERKS
                HAVING SUM(LABST) > 0 ORDER BY SUM(LABST) DESC""", (matnr, PLANT))
            can_transfer = other and (other["L"] >= qty or
                                      (depth > 0 and other["L"] >= depth))
            if can_transfer:
                qty_t = min(qty, float(other["L"]))
                bar = max(0.0, min(target, min_bal + qty_t))
                partial = (f" Chakan holds only {other['L']:,.0f}, which covers the "
                           f"stockout but restores the buffer partially."
                           if qty_t < qty else "")
                n_transfer += 1
                mat_recs.append({
                    "RTYPE": "transfer", "LIFNR": "", "FROM_WERKS": other["WERKS"],
                    "QTY": qty_t, "NEED_BY": need_by,
                    "ORDER_BY": db.dats(max(today, db.from_dats(need_by)
                                            - timedelta(days=TRANSFER_DAYS))),
                    "LEADTIME_DAYS": TRANSFER_DAYS, "LEADTIME_NOTE": "",
                    "TARGET_QTY": bar, "VALUE_INR": round(qty_t * price, 2),
                    "RATIONALE": (
                        f"Projected stock falls to {min_bal:,.0f} (target "
                        f"{target:,.0f}) by {db.pretty(need_by)}. "
                        f"{agent.PLANT_NAME.get(other['WERKS'], other['WERKS'])} "
                        f"holds {other['L']:,.0f} — a {TRANSFER_DAYS}-day transfer "
                        f"beats any vendor lead time.{partial}{stale_note}"),
                    "OPS": [{"bapi": "BAPI_PO_CREATE1", "op": "create_sto",
                             "matnr": matnr, "qty": float(qty_t),
                             "from_werks": other["WERKS"], "to_werks": PLANT,
                             "eindt": db.dats(max(today + timedelta(days=TRANSFER_DAYS),
                                                  db.from_dats(need_by)))}]})
            else:
                lifnr, lt, lt_note = choose_vendor(conn, matnr,
                                                   marc.get("PLIFZ") or 0)
                # supplier minimum order quantity and lot rounding (BSTMI/BSTRF)
                moq_note = ""
                bstmi = marc.get("BSTMI") or 0
                bstrf = marc.get("BSTRF") or 1
                if bstmi and qty < bstmi:
                    moq_note = (f" The supplier's minimum order is "
                                f"{bstmi:,.0f}, so the order is topped up from "
                                f"the {qty:,.0f} actually needed.")
                    qty = float(bstmi)
                if bstrf > 1 and qty % bstrf:
                    qty = math.ceil(qty / bstrf) * bstrf
                eindt = db.dats(max(today + timedelta(days=int(lt)),
                                    db.from_dats(need_by)))
                late_note = ""
                if db.from_dats(need_by) - timedelta(days=int(lt)) < today:
                    late_note = (" Ordering is already inside the lead time — the "
                                 "delivery lands after the need date, so place it "
                                 "today.")
                n_buy += 1
                mat_recs.append({
                    "RTYPE": "buy", "LIFNR": lifnr, "FROM_WERKS": "",
                    "QTY": qty, "NEED_BY": need_by,
                    "ORDER_BY": db.dats(max(today, db.from_dats(need_by)
                                            - timedelta(days=int(lt)))),
                    "LEADTIME_DAYS": lt, "LEADTIME_NOTE": lt_note,
                    "TARGET_QTY": target, "VALUE_INR": round(qty * price, 2),
                    "RATIONALE": (
                        f"Projected stock falls to {min_bal:,.0f} (target "
                        f"{target:,.0f}, "
                        f"{'safety stock' if policy == 'abs_level' else str(DOC_DEM_DAYS) + '-day cover'}) "
                        f"by {db.pretty(need_by)}. Buying {qty:,.0f} from "
                        f"{agent.vendor_name(conn, lifnr) if lifnr else 'the usual supplier'} "
                        f"restores the buffer.{moq_note}{late_note}{stale_note}"),
                    "OPS": ([{"bapi": "BAPI_PO_CREATE1", "op": "create_po",
                              "matnr": matnr, "qty": float(qty), "lifnr": lifnr,
                              "werks": PLANT, "netpr": price, "plifz": lt,
                              "eindt": eindt}] if lifnr else
                            [{"bapi": "BAPI_PLANNEDORDER_CONVERT", "op": "convert",
                              "plnum": "", "matnr": matnr, "qty": float(qty),
                              "lfdat": eindt, "flief": ""}])})

        # ---- surplus: cancel supply nobody needs (checked independently — a
        # timing dip early in the horizon can coexist with surplus arriving
        # later). Never make the worst point worse, never go below target.
        floor = min(target, max(min_bal, 0.0))
        surplus = agent._safe_cancellations(res, floor)
        ops = []
        for s in surplus:
            if s["delkz"] in ("BE", "U1"):
                ops.append({"bapi": "BAPI_PO_CHANGE", "op": "delete_schedule_line",
                            "ebeln": s["delnr"], "ebelp": s["delps"],
                            "etenr": s.get("delet", "")})
            elif s["delkz"] == "PA":
                ops.append({"bapi": "BAPI_PLANNEDORDER_DELETE",
                            "op": "delete_plaf", "plnum": s["delnr"]})
        if ops:
            value = round(sum(s["qty"] for s in surplus) * price, 2)
            n_reduce += 1
            mat_recs.append({
                "RTYPE": "reduce", "LIFNR": "", "FROM_WERKS": "",
                "QTY": round(sum(s["qty"] for s in surplus), 1),
                "NEED_BY": "", "ORDER_BY": "", "LEADTIME_DAYS": 0,
                "LEADTIME_NOTE": "", "TARGET_QTY": floor, "VALUE_INR": value,
                "RATIONALE": (
                    f"{len(surplus)} incoming supply document(s) aren't needed: "
                    f"even without them, projected stock never drops below "
                    f"{floor:,.0f} across the 60-day plan. Cancelling frees "
                    f"₹{value:,.0f} of committed spend.{stale_note}"),
                "OPS": ops})

        for rec in mat_recs:
            rec_id = f"SP{next_no:03d}"
            next_no += 1
            db.insert(conn, "ZSPLAN", {
                "REC_ID": rec_id, "RTYPE": rec["RTYPE"], "MATNR": matnr,
                "MEINS": db.one(conn, "SELECT MEINS FROM MARA WHERE MATNR=?",
                                (matnr,))["MEINS"],
                "POLICY": policy, "TARGET_QTY": rec["TARGET_QTY"],
                "LIFNR": rec["LIFNR"], "FROM_WERKS": rec["FROM_WERKS"],
                "QTY": rec["QTY"], "NEED_BY": rec["NEED_BY"],
                "ORDER_BY": rec["ORDER_BY"], "LEADTIME_DAYS": rec["LEADTIME_DAYS"],
                "LEADTIME_NOTE": rec["LEADTIME_NOTE"], "VALUE_INR": rec["VALUE_INR"],
                "RATIONALE": rec["RATIONALE"], "OPS": json.dumps(rec["OPS"]),
                "STATUS": "open", "DOC": "", "BEFORE_IMAGE": "", "VERIFIED": "",
                "VERIFY_NOTE": "", "REJECT_REASON": "", "ACTOR": "",
                "CREATED_AT": agent.now_ts(), "UPDATED_AT": agent.now_ts()})
    agent.log(conn, "supply-planner", "plan",
              detail=f"{n_buy} buy, {n_transfer} transfer, {n_reduce} reduce "
                     f"recommendation(s)")
    conn.commit()
    return {"buy": n_buy, "transfer": n_transfer, "reduce": n_reduce}


# ==========================================================================
# release / decline / undo
# ==========================================================================

def release_rec(conn, rec_id: str, actor: str, qty: float | None = None,
                eindt: str | None = None) -> dict:
    rec = db.one(conn, "SELECT * FROM ZSPLAN WHERE REC_ID=?", (rec_id,))
    if not rec:
        raise ValueError(f"unknown recommendation {rec_id}")
    if rec["STATUS"] != "open":
        raise ValueError(f"recommendation {rec_id} is {rec['STATUS']}")
    ops = json.loads(rec["OPS"])
    if qty is not None and qty > 0:
        for op in ops:
            if "qty" in op:
                op["qty"] = float(qty)
    if eindt:
        for op in ops:
            if "eindt" in op:
                op["eindt"] = eindt
    today = date.today()
    snaps, docs = [], []
    for op in ops:
        snaps += agent.apply_op(conn, op, today)
        if op.get("ebeln"):
            docs.append(f"PO {op['ebeln']}")
        elif op.get("banfn"):
            docs.append(f"PR {op['banfn']}")
    # verify: re-run the plan for this material and check the target holds
    res = mrp_engine.run_mrp(conn, materials=[(rec["MATNR"], PLANT)],
                             today=today)[(rec["MATNR"], PLANT)]
    min_bal = min((b for _, b in _phys_walk(res)), default=res["stock"])
    target = rec["TARGET_QTY"] or 0
    ok = min_bal >= target - 1e-6 if target else min_bal >= -1e-6
    if rec["RTYPE"] == "reduce":
        note = (f"surplus cancelled; stock still bottoms out at {min_bal:,.0f}, "
                f"above the target of {target:,.0f}" if ok else
                f"stock would bottom out at {min_bal:,.0f}, below the target of "
                f"{target:,.0f}")
    else:
        note = (f"projected stock now bottoms out at {min_bal:,.0f} against a "
                f"target of {target:,.0f}")
    conn.execute("""UPDATE ZSPLAN SET STATUS='released', OPS=?, DOC=?,
                    BEFORE_IMAGE=?, VERIFIED=?, VERIFY_NOTE=?, ACTOR=?,
                    QTY=?, UPDATED_AT=? WHERE REC_ID=?""",
                 (json.dumps(ops), ", ".join(docs), db.snap_dumps(snaps),
                  "VERIFIED" if ok else "PARTIAL", note, actor,
                  qty if qty else rec["QTY"], agent.now_ts(), rec_id))
    agent.log(conn, actor, "release", rec_id, "",
              f"{rec['RTYPE']} {rec['MATNR']}: {', '.join(docs) or 'ops applied'}")
    conn.commit()
    return {"ok": True, "docs": docs, "verified": ok, "note": note}


def decline_rec(conn, rec_id: str, actor: str, reason: str) -> None:
    if not reason or not reason.strip():
        raise ValueError("a reason is required to decline")
    rec = db.one(conn, "SELECT * FROM ZSPLAN WHERE REC_ID=?", (rec_id,))
    if not rec or rec["STATUS"] != "open":
        raise ValueError(f"recommendation {rec_id} is not open")
    conn.execute("UPDATE ZSPLAN SET STATUS='declined', REJECT_REASON=?, ACTOR=?, "
                 "UPDATED_AT=? WHERE REC_ID=?",
                 (reason.strip(), actor, agent.now_ts(), rec_id))
    agent.log(conn, actor, "decline", rec_id, "", reason.strip())
    conn.commit()


def undo_rec(conn, rec_id: str, actor: str) -> None:
    rec = db.one(conn, "SELECT * FROM ZSPLAN WHERE REC_ID=?", (rec_id,))
    if not rec or rec["STATUS"] != "released":
        raise ValueError("only released recommendations can be undone")
    for snap in reversed(db.snap_loads(rec["BEFORE_IMAGE"] or "[]")):
        db.restore(conn, snap)
    conn.execute("UPDATE ZSPLAN SET STATUS='undone', VERIFIED='', VERIFY_NOTE='', "
                 "UPDATED_AT=? WHERE REC_ID=?", (agent.now_ts(), rec_id))
    mrp_engine.run_mrp(conn, materials=[(rec["MATNR"], PLANT)])
    agent.log(conn, actor, "undo", rec_id, "", f"release of {rec_id} undone")
    conn.commit()


# ==========================================================================
# AI purchase-order draft (material workbench)
# ==========================================================================

def draft_po(conn, matnr: str) -> dict:
    """AI-drafted purchase order for one material: reliability-picked vendor,
    lead time from receipt history, and a quantity that restores the plan
    target. If the planner already holds an open buy recommendation the draft
    reuses it (releasing then keeps one audit trail)."""
    ensure_table(conn)
    name = agent.maktx(conn, matnr)
    marc = db.one(conn, "SELECT * FROM MARC WHERE MATNR=? AND WERKS=?",
                  (matnr, PLANT))
    if not marc:
        raise ValueError(f"{matnr} is not planned at plant {PLANT}")
    if marc.get("BESKZ") != "F":
        raise ValueError(f"{name} is produced in-house — a purchase order "
                         "cannot cover it; use a production or transfer action")
    existing = db.one(conn, "SELECT * FROM ZSPLAN WHERE MATNR=? AND RTYPE='buy' "
                            "AND STATUS='open'", (matnr,))
    today = date.today()
    if existing:
        rec = public_rec(existing)
        return {
            "matnr": matnr, "mat_name": name, "meins": rec["meins"],
            "rec_id": rec["rec_id"], "lifnr": rec["lifnr"],
            "lifnr_name": agent.vendor_name(conn, rec["lifnr"]) if rec["lifnr"] else "",
            "qty": rec["qty"], "target_qty": rec["target_qty"],
            "leadtime_days": rec["leadtime_days"], "leadtime_note": rec["leadtime_note"],
            "need_by": rec["need_by"],
            "eindt": next((op.get("eindt") for op in rec["ops"] if op.get("eindt")),
                          db.dats(today + timedelta(days=int(rec["leadtime_days"] or 0)))),
            "unit_price": agent.price_of(conn, matnr, PLANT),
            "value_inr": rec["value_inr"], "rationale": rec["rationale"],
            "source": "supply_planner",
        }
    # ad-hoc draft: same policy logic as the planner, computed on demand
    res = mrp_engine.run_mrp(conn, materials=[(matnr, PLANT)], today=today,
                             persist=False)[(matnr, PLANT)]
    weekly = res["weekly_demand"]
    daily_dem = weekly / 7 if weekly else 0
    eisbe = marc.get("EISBE") or 0
    stale = weekly > 0 and eisbe > 2.5 * weekly
    target = eisbe if eisbe > 0 and not stale else round(DOC_DEM_DAYS * daily_dem, 1)
    walk = _phys_walk(res) or [(db.dats(today), res["stock"])]
    min_bal = min(b for _, b in walk)
    breach = next(((d, b) for d, b in walk if b < target or b < 0), None)
    shortfall = max(target - min_bal, -min_bal, 0.0)
    qty = math.ceil(max(shortfall, LOT_ROUND) / LOT_ROUND) * LOT_ROUND
    moq_note = ""
    bstmi, bstrf = marc.get("BSTMI") or 0, marc.get("BSTRF") or 1
    if bstmi and qty < bstmi:
        moq_note = f" Supplier minimum order is {bstmi:,.0f}, so the draft is topped up."
        qty = float(bstmi)
    if bstrf > 1 and qty % bstrf:
        qty = math.ceil(qty / bstrf) * bstrf
    lifnr, lt, lt_note = choose_vendor(conn, matnr, marc.get("PLIFZ") or 0)
    need_by = breach[0] if breach else db.dats(today + timedelta(days=int(lt)))
    eindt = db.dats(max(today + timedelta(days=int(lt)), db.from_dats(need_by)))
    price = agent.price_of(conn, matnr, PLANT)
    rationale = ((f"Projected stock falls to {min_bal:,.0f} against a target of "
                  f"{target:,.0f} by {db.pretty(need_by)}. Buying {qty:,.0f} from "
                  f"{agent.vendor_name(conn, lifnr) if lifnr else 'the usual supplier'} "
                  f"restores the buffer.{moq_note}")
                 if breach else
                 (f"No shortage inside the 60-day plan (stock bottoms out at "
                  f"{min_bal:,.0f} vs target {target:,.0f}). This draft adds "
                  f"{qty:,.0f} of forward cover — adjust the quantity before "
                  f"releasing.{moq_note}"))
    return {
        "matnr": matnr, "mat_name": name, "meins": res.get("meins") or
        (db.one(conn, "SELECT MEINS FROM MARA WHERE MATNR=?", (matnr,)) or {}).get("MEINS", ""),
        "rec_id": "", "lifnr": lifnr,
        "lifnr_name": agent.vendor_name(conn, lifnr) if lifnr else "",
        "qty": qty, "target_qty": target, "leadtime_days": lt,
        "leadtime_note": lt_note, "need_by": need_by, "eindt": eindt,
        "unit_price": price, "value_inr": round(qty * price, 2),
        "rationale": rationale, "source": "ai_draft",
    }


def create_po_from_draft(conn, matnr: str, actor: str, qty: float,
                         eindt: str | None = None) -> dict:
    """Create the drafted PO through the governed path: materialise a ZSPLAN
    buy recommendation (audit trail, undo, hub visibility) and release it."""
    if not qty or qty <= 0:
        raise ValueError("quantity must be positive")
    draft = draft_po(conn, matnr)
    eindt = eindt or draft["eindt"]
    if draft["rec_id"]:
        return {"rec_id": draft["rec_id"],
                **release_rec(conn, draft["rec_id"], actor, qty, eindt)}
    r = db.one(conn, "SELECT MAX(CAST(SUBSTR(REC_ID, 3) AS INTEGER)) AS M FROM ZSPLAN")
    rec_id = f"SP{(r['M'] or 0) + 1:03d}"
    ops = [{"bapi": "BAPI_PO_CREATE1", "op": "create_po", "matnr": matnr,
            "qty": float(qty), "lifnr": draft["lifnr"], "werks": PLANT,
            "netpr": draft["unit_price"], "plifz": draft["leadtime_days"],
            "eindt": eindt}]
    db.insert(conn, "ZSPLAN", {
        "REC_ID": rec_id, "RTYPE": "buy", "MATNR": matnr, "MEINS": draft["meins"],
        "POLICY": "manual_draft", "TARGET_QTY": draft["target_qty"],
        "LIFNR": draft["lifnr"], "FROM_WERKS": "", "QTY": float(qty),
        "NEED_BY": draft["need_by"], "ORDER_BY": db.dats(date.today()),
        "LEADTIME_DAYS": draft["leadtime_days"],
        "LEADTIME_NOTE": draft["leadtime_note"],
        "VALUE_INR": round(qty * draft["unit_price"], 2),
        "RATIONALE": f"AI-drafted from the material workbench. {draft['rationale']}",
        "OPS": json.dumps(ops), "STATUS": "open", "DOC": "", "BEFORE_IMAGE": "",
        "VERIFIED": "", "VERIFY_NOTE": "", "REJECT_REASON": "", "ACTOR": "",
        "CREATED_AT": agent.now_ts(), "UPDATED_AT": agent.now_ts()})
    conn.commit()
    return {"rec_id": rec_id, **release_rec(conn, rec_id, actor, qty, eindt)}


# ==========================================================================
# state readers
# ==========================================================================

def public_rec(rec) -> dict:
    rec = dict(rec)
    days_to_need = ((db.from_dats(rec["NEED_BY"]) - date.today()).days
                    if rec.get("NEED_BY") else None)
    if rec["RTYPE"] == "reduce":
        queue, priority, approver = "release_cash", "P3", "Operational buyer"
    else:
        queue = "protect_production"
        priority = "P1" if days_to_need is not None and days_to_need <= 7 else \
            "P2" if days_to_need is not None and days_to_need <= 21 else "P3"
        approver = "Material planner" if rec["RTYPE"] == "transfer" else "Operational buyer"
    return {
        "rec_id": rec["REC_ID"], "rtype": rec["RTYPE"], "matnr": rec["MATNR"],
        "meins": rec["MEINS"], "policy": rec["POLICY"],
        "target_qty": rec["TARGET_QTY"], "lifnr": rec["LIFNR"],
        "from_werks": rec["FROM_WERKS"], "qty": rec["QTY"],
        "need_by": rec["NEED_BY"], "order_by": rec["ORDER_BY"],
        "leadtime_days": rec["LEADTIME_DAYS"], "leadtime_note": rec["LEADTIME_NOTE"],
        "value_inr": rec["VALUE_INR"], "rationale": rec["RATIONALE"],
        "ops": json.loads(rec["OPS"] or "[]"), "status": rec["STATUS"],
        "doc": rec["DOC"], "verified": rec["VERIFIED"],
        "verify_note": rec["VERIFY_NOTE"], "reject_reason": rec["REJECT_REASON"],
        "actor": rec["ACTOR"], "updated_at": rec["UPDATED_AT"],
        "decision_queue": queue, "priority": priority,
        "days_to_risk": max(0, days_to_need) if days_to_need is not None else None,
        "approver": approver, "confidence": "HIGH",
        "approval_required": rec["STATUS"] == "open",
    }


def state(conn) -> dict:
    ensure_table(conn)
    recs = [public_rec(r) for r in db.rows(
        conn, "SELECT * FROM ZSPLAN ORDER BY STATUS='open' DESC, VALUE_INR DESC")]
    for r in recs:
        r["mat_name"] = agent.maktx(conn, r["matnr"])
        r["lifnr_name"] = agent.vendor_name(conn, r["lifnr"]) if r["lifnr"] else ""
    open_recs = [r for r in recs if r["status"] == "open"]
    return {
        "recs": recs,
        "kpis": {
            "to_order": sum(1 for r in open_recs if r["rtype"] in ("buy", "transfer")),
            "spend_pending": round(sum(r["value_inr"] for r in open_recs
                                       if r["rtype"] in ("buy", "transfer")), 2),
            "excess_value": round(sum(r["value_inr"] for r in open_recs
                                      if r["rtype"] == "reduce"), 2),
            "released": sum(1 for r in recs if r["status"] == "released"),
        },
    }
