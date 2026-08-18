"""AI intelligence layer for the Inventory Management agent.

Three locally-computed, deterministic capabilities that surface as "Compass
AI" in the control tower:

  * stockout_risk        - Monte Carlo over each material's 60-day plan:
                           receipt dates jitter by the supplier's actual
                           lead-time deviations (EKBE history), demand events
                           jitter by their observed size variability. Output
                           is a per-material probability of a line stop with
                           P10/P50/P90 run-out dates and named drivers.
  * safety_recommendations - service-level safety stock (z by ABC class)
                           against the maintained EISBE, valued in rupees.
                           queue_safety_action() turns one recommendation
                           into a governed ZCAUSE + ZACTION that flows
                           through the normal approval / undo machinery.
  * what_if              - scenario engine: perturb supplier dates, demand,
                           or safety stock inside an open transaction, re-run
                           MRP in memory, summarize, then roll back.

Everything is seeded from the dataset's MRP date, so the same dataset always
produces the same numbers - reproducible, explainable, no external calls.
"""
from __future__ import annotations

import json
import math
import random
import sqlite3
import statistics
from datetime import date, timedelta

from . import agent, db, mrp_engine, supply_planner

PLANT = agent.PLANT
N_SIMS = 250
HORIZON = mrp_engine.HORIZON_DAYS

# service level targets by ABC class: (label, z)
SERVICE_BY_ABC = {"A": ("99%", 2.33), "B": ("95%", 1.65), "C": ("90%", 1.28)}

# fallback lead-time deviations (days) when a supplier has no receipt history
DEFAULT_DEVIATIONS = (-2, -1, 0, 0, 0, 1, 2, 3, 5)


def _as_of(conn) -> date:
    r = db.one(conn, "SELECT MAX(DSDAT) AS D FROM MDKP WHERE PLWRK=?", (PLANT,))
    return db.from_dats(r["D"]) if r and r["D"] else date.today()


def _lag_deviations(conn, matnr: str) -> tuple[list[int], int]:
    """Empirical lead-time deviations, each receipt centred on its own
    vendor's median so multi-sourced materials aren't inflated by the gap
    between two suppliers' typical lead times."""
    stats = supply_planner.vendor_stats(conn, matnr)
    devs: list[int] = []
    n = 0
    for s in stats.values():
        med = statistics.median(s["lags"])
        devs += [int(round(lag - med)) for lag in s["lags"]]
        n += s["n"]
    if len(devs) < 3:
        return list(DEFAULT_DEVIATIONS), n
    return devs, n


def _demand_cv(demands: list[dict]) -> float:
    sizes = [d["qty"] for d in demands if (d["qty"] or 0) > 0]
    if len(sizes) < 3:
        return 0.15
    mean = statistics.mean(sizes)
    if mean <= 0:
        return 0.15
    return min(0.3, max(0.05, statistics.stdev(sizes) / mean))


def _simulate(res: dict, deviations: list[int], cv: float,
              rng: random.Random, anchor: date, n: int = N_SIMS) -> dict:
    """Monte Carlo walk of one material's plan. Returns stockout stats."""
    receipts = [(db.from_dats(r["date"]), r["qty"], bool(r.get("lifnr")))
                for r in res["receipts"]]
    demands = [(db.from_dats(d["date"]), d["qty"]) for d in res["demands"]]
    stock = res["stock"]
    # materiality: a dip only counts as a line stop when it is deeper than
    # half a day of production - transient unit-level dips recover on the
    # next receipt and would drown the board in noise
    threshold = -max(1.0, 0.1 * (res.get("weekly_demand") or 0))
    stockout_days: list[int] = []
    min_balances: list[float] = []
    for _ in range(n):
        events: list[tuple[date, float]] = []
        for day, qty, purchased in receipts:
            slip = rng.choice(deviations) if purchased else rng.choice((-1, 0, 0, 1, 2))
            events.append((day + timedelta(days=int(slip)), qty))
        for day, qty in demands:
            events.append((day, -qty * max(0.0, 1 + rng.gauss(0, cv))))
        # receipts land before demands issue on the same day
        events.sort(key=lambda e: (e[0], e[1] < 0))
        bal, first, low = stock, None, stock
        for day, qty in events:
            bal += qty
            low = min(low, bal)
            if bal < threshold and first is None:
                first = max(0, (day - anchor).days)
        if first is not None:
            stockout_days.append(first)
        min_balances.append(low)
    stockout_days.sort()
    return {"p_stockout": 100 * len(stockout_days) / n,
            "days": stockout_days,
            "expected_min": statistics.mean(min_balances) if min_balances else stock}


def _percentile(sorted_vals: list[int], p: float) -> int | None:
    if not sorted_vals:
        return None
    idx = min(len(sorted_vals) - 1, max(0, int(round(p * (len(sorted_vals) - 1)))))
    return sorted_vals[idx]


def _risk_band(p: float) -> str:
    return "severe" if p >= 70 else "high" if p >= 40 else \
           "watch" if p >= 10 else "resilient"


def _drivers(deviations: list[int], cv: float, res: dict) -> list[str]:
    out = []
    spread = statistics.pstdev(deviations) if len(deviations) > 1 else 0
    if spread >= 3:
        out.append("Volatile supplier lead times")
    elif spread >= 1.5:
        out.append("Some lead-time drift")
    if cv >= 0.25:
        out.append("Demand swings")
    if res["eisbe"] and res["stock"] < res["eisbe"]:
        out.append("Buffer already breached")
    elif res["eisbe"] and res["stock"] < 1.5 * res["eisbe"]:
        out.append("Thin buffer today")
    if not out:
        out.append("Plan timing is tight")
    return out


def stockout_risk(conn: sqlite3.Connection, inv_rows: list[dict] | None = None) -> dict:
    """Per-material probability of a line stop inside the 60-day horizon."""
    anchor = _as_of(conn)
    as_of = db.dats(anchor)
    results = mrp_engine.run_mrp(conn, today=anchor, persist=False)
    info = {r["matnr"]: r for r in (inv_rows or [])}
    rows = []
    for (matnr, werks), res in sorted(results.items()):
        if werks != PLANT or not res["demands"]:
            continue
        marc = db.one(conn, "SELECT BESKZ FROM MARC WHERE MATNR=? AND WERKS=?",
                      (matnr, werks)) or {}
        if marc.get("BESKZ") != "F":
            continue    # in-house parts: schedule jitter is the Commitment
            # Monitor's story; this board scores supplier-fed materials
        deviations, n_receipts = _lag_deviations(conn, matnr)
        cv = _demand_cv(res["demands"])
        rng = random.Random(f"{matnr}:{as_of}")
        sim = _simulate(res, deviations, cv, rng, anchor)
        p = round(sim["p_stockout"], 1)
        extra = info.get(matnr, {})
        revenue = extra.get("revenue_blocked") or 0
        value_at_stake = revenue or extra.get("consumption_value") or 0
        p50 = _percentile(sim["days"], 0.5)
        rows.append({
            "matnr": matnr, "name": agent.maktx(conn, matnr),
            "supplier": extra.get("supplier", ""), "abc": extra.get("abc", ""),
            "status": extra.get("status", ""),
            "p_stockout": p, "band": _risk_band(p),
            "runout_p10": _day_date(anchor, _percentile(sim["days"], 0.1)),
            "runout_p50": _day_date(anchor, p50),
            "runout_p90": _day_date(anchor, _percentile(sim["days"], 0.9)),
            "runout_p50_days": p50,
            "expected_min": round(sim["expected_min"], 1),
            "drivers": _drivers(deviations, cv, res),
            "confidence": ("HIGH" if n_receipts >= 8 else
                           "MEDIUM" if n_receipts >= 3 else "LOW"),
            "receipts": n_receipts,
            "revenue_blocked": revenue,
            "risk_score": round(p / 100 * value_at_stake, 2),
            "asn_covered": bool(extra.get("asn_covered")),
        })
    rows.sort(key=lambda r: (-r["p_stockout"], -r["risk_score"], r["name"]))
    at_risk = [r for r in rows if r["p_stockout"] >= 40]
    watch = [r for r in rows if 10 <= r["p_stockout"] < 40]
    return {"as_of": as_of, "sims": N_SIMS, "rows": rows,
            "summary": {
                "materials": len(rows),
                "high_risk": len(at_risk), "watch": len(watch),
                "expected_stockouts": round(sum(r["p_stockout"] for r in rows) / 100, 1),
                "revenue_at_stake": round(sum(r["p_stockout"] / 100 * r["revenue_blocked"]
                                              for r in rows), 2),
            }}


def _day_date(anchor: date, day: int | None) -> str:
    return db.dats(anchor + timedelta(days=day)) if day is not None else ""


def single_material_risk(conn: sqlite3.Connection, matnr: str) -> dict | None:
    """One material's Monte Carlo, for the copilot's focused answers."""
    anchor = _as_of(conn)
    res = mrp_engine.run_material(conn, matnr, PLANT, today=anchor)
    if not res["demands"]:
        return None
    deviations, n_receipts = _lag_deviations(conn, matnr)
    cv = _demand_cv(res["demands"])
    rng = random.Random(f"{matnr}:{db.dats(anchor)}")
    sim = _simulate(res, deviations, cv, rng, anchor)
    p = round(sim["p_stockout"], 1)
    return {"sims": N_SIMS, "p": p, "band": _risk_band(p),
            "p10": _day_date(anchor, _percentile(sim["days"], 0.1)),
            "p50": _day_date(anchor, _percentile(sim["days"], 0.5)),
            "p90": _day_date(anchor, _percentile(sim["days"], 0.9)),
            "drivers": _drivers(deviations, cv, res),
            "confidence": ("HIGH" if n_receipts >= 8 else
                           "MEDIUM" if n_receipts >= 3 else "LOW")}


# ==========================================================================
# safety-stock optimizer
# ==========================================================================

def _daily_sigma(conn, matnr: str) -> tuple[float, float]:
    """Mean daily demand and its stdev over the persisted 60-day MRP list.

    Sigma comes from weekly buckets scaled back to daily (sigma_w / sqrt(7)):
    consumption is booked in lumps on delivery days, and raw daily variance
    would read that lumpiness as volatility and size absurd buffers."""
    kp = db.one(conn, "SELECT DTNUM, DSDAT FROM MDKP WHERE MATNR=? AND PLWRK=?",
                (matnr, PLANT))
    if not kp:
        return 0.0, 0.0
    per_day: dict[str, float] = {}
    for r in db.rows(conn, "SELECT DAT00, MNG01 FROM MDTB WHERE DTNUM=? "
                           "AND DELKZ IN ('VC','SB')", (kp["DTNUM"],)):
        per_day[r["DAT00"]] = per_day.get(r["DAT00"], 0.0) - (r["MNG01"] or 0)
    anchor = db.from_dats(kp["DSDAT"])
    daily = [per_day.get(db.dats(anchor + timedelta(days=k)), 0.0)
             for k in range(HORIZON)]
    weeks = [sum(daily[k:k + 7]) for k in range(0, 56, 7)]
    return statistics.mean(daily), statistics.pstdev(weeks) / math.sqrt(7)


def _leadtime_stats(conn, matnr: str, plifz: float) -> tuple[float, float, int]:
    """Lead-time mean/stdev for the current vendor (falls back to the pooled,
    per-vendor-centred history when the current vendor is thin on receipts)."""
    stats = supply_planner.vendor_stats(conn, matnr)
    current = supply_planner.last_vendor(conn, matnr)
    s = stats.get(current)
    if s and s["n"] >= 3:
        return statistics.mean(s["lags"]), statistics.pstdev(s["lags"]), s["n"]
    devs, n = _lag_deviations(conn, matnr)
    lags = [lag for v in stats.values() for lag in v["lags"]]
    if len(lags) < 3:
        return max(plifz, 1.0), 2.0, n
    return statistics.mean(lags), statistics.pstdev(devs), n


def safety_recommendations(conn: sqlite3.Connection, inv_rows: list[dict]) -> dict:
    """Service-level safety stock vs the maintained setting, valued in INR."""
    as_of = db.dats(_as_of(conn))
    rows = []
    for r in inv_rows:
        if (r.get("demand") or 0) <= 0:
            continue
        marc = db.one(conn, "SELECT BESKZ, PLIFZ, EISBE FROM MARC "
                            "WHERE MATNR=? AND WERKS=?", (r["matnr"], PLANT)) or {}
        if marc.get("BESKZ") != "F":
            continue        # in-house parts: buffers belong to production
        d_mean, d_sigma = _daily_sigma(conn, r["matnr"])
        lt_mean, lt_sigma, n_receipts = _leadtime_stats(conn, r["matnr"],
                                                        float(marc.get("PLIFZ") or 0))
        service, z = SERVICE_BY_ABC.get(r.get("abc") or "C", SERVICE_BY_ABC["C"])
        # king's formula, capped at two weeks of cover - a buffer beyond that
        # is a planning problem, not a safety problem
        recommended = min(round(z * math.sqrt(lt_mean * d_sigma ** 2
                                              + d_mean ** 2 * lt_sigma ** 2)),
                          round(14 * d_mean))
        current = round(marc.get("EISBE") or 0)
        delta = recommended - current
        price = agent.price_of(conn, r["matnr"], PLANT)
        tolerance = max(5, 0.15 * max(current, recommended))
        if current == 0 and recommended > tolerance:
            verdict = "no_buffer"      # material runs with no safety net at all
        elif abs(delta) <= tolerance:
            verdict = "well_set"
        elif delta < 0:
            verdict = "release_cash"
        else:
            verdict = "close_gap"
        rows.append({
            "matnr": r["matnr"], "name": r["name"], "abc": r.get("abc", ""),
            "meins": r.get("meins", ""), "status": r.get("status", ""),
            "service_level": service, "z": z,
            "current": current, "recommended": recommended, "delta": delta,
            "cash_impact": round(-delta * price, 2),   # +ve = cash released
            "unit_price": round(price, 2),
            "daily_demand": round(d_mean, 1), "demand_sigma": round(d_sigma, 1),
            "leadtime_days": round(lt_mean, 1), "leadtime_sigma": round(lt_sigma, 1),
            "confidence": ("HIGH" if n_receipts >= 8 else
                           "MEDIUM" if n_receipts >= 3 else "LOW"),
            "verdict": verdict,
            "why": (f"{service} service needs z={z} against σ(demand)={d_sigma:.1f}/day "
                    f"over a {lt_mean:.0f}±{lt_sigma:.1f}-day lead time."),
        })
    rows.sort(key=lambda x: -abs(x["cash_impact"]))
    return {"as_of": as_of, "rows": rows,
            "summary": {
                "materials": len(rows),
                "cash_releasable": round(sum(x["cash_impact"] for x in rows
                                             if x["verdict"] == "release_cash"), 2),
                "gaps": sum(1 for x in rows if x["verdict"] == "close_gap"),
                "gap_investment": round(sum(-x["cash_impact"] for x in rows
                                            if x["verdict"] == "close_gap"), 2),
                "no_buffer": sum(1 for x in rows if x["verdict"] == "no_buffer"),
                "well_set": sum(1 for x in rows if x["verdict"] == "well_set"),
            }}


def queue_safety_action(conn: sqlite3.Connection, matnr: str, new_eisbe: float,
                        rationale: str = "") -> dict:
    """Create a governed safety-stock update: ZCAUSE + pending ZACTION that the
    named approver executes (or rejects) through the normal queue - with
    before-image undo, exactly like agent-raised actions."""
    marc = db.one(conn, "SELECT EISBE FROM MARC WHERE MATNR=? AND WERKS=?",
                  (matnr, PLANT))
    if not marc:
        raise ValueError(f"Unknown material {matnr}")
    current = marc.get("EISBE") or 0
    name = agent.maktx(conn, matnr)
    price = agent.price_of(conn, matnr, PLANT)
    value = abs(new_eisbe - current) * price

    r = db.one(conn, "SELECT VALUE FROM ZCONFIG WHERE PARAM='next_cause_no'")
    cause_no = int(r["VALUE"]) if r else 1
    conn.execute("INSERT OR REPLACE INTO ZCONFIG VALUES ('next_cause_no', ?)",
                 (str(cause_no + 1),))
    cause_id = f"RC{cause_no:02d}"
    r = db.one(conn, "SELECT MAX(CAST(SUBSTR(ACTION_ID, 2) AS INTEGER)) AS M FROM ZACTION")
    action_id = f"A{(r['M'] or 0) + 1:03d}"

    reasoning = rationale or (
        f"The AI safety-stock optimizer sizes the buffer for {name} at "
        f"{new_eisbe:,.0f} against the maintained {current:,.0f}, from demand "
        f"variability and the supplier's actual lead-time spread.")
    db.insert(conn, "ZCAUSE", {
        "CAUSE_ID": cause_id, "CAUSE_TYPE": "stale_safety_stock",
        "CAUSE_KEY": f"ai_safety|{matnr}",
        "TITLE": f"AI buffer recommendation: {name} ({current:,.0f} → {new_eisbe:,.0f})",
        "DIAGNOSIS": f"Safety stock re-sized by the optimizer for {name}",
        "REASONING": reasoning,
        "MATERIALS": json.dumps([matnr]), "EXCEPTIONS": json.dumps([]),
        "PEGGING": json.dumps({"hops": [], "sales": [], "orders_hit": []}),
        "REVENUE_AT_RISK": 0, "ORDERS_AFFECTED": json.dumps([]),
        "OEMS_AFFECTED": json.dumps([]), "STOPPAGE_RISK": "LOW", "DAYS_LATE": 0,
        "IMPACT_SCORE": value, "STATUS": "awaiting_approval",
        "CREATED_AT": agent.now_ts(), "UPDATED_AT": agent.now_ts()})
    bapi, risk = agent.ACTION_META["fix_safety_stock"]
    db.insert(conn, "ZACTION", {
        "ACTION_ID": action_id, "CAUSE_ID": cause_id,
        "ACTION_TYPE": "fix_safety_stock", "BAPI": bapi,
        "TITLE": f"Set safety stock for {name} to {new_eisbe:,.0f}",
        "TRADEOFFS": ("+ Buffer sized to measured variability, not habit. "
                      "- Master data changes ripple into the next MRP run; "
                      "the named owner approves before anything is written."),
        "PARAMS": json.dumps([{"bapi": "BAPI_MATERIAL_SAVEDATA", "op": "set_param",
                               "matnr": matnr, "werks": PLANT,
                               "changes": {"EISBE": new_eisbe},
                               "old": {"EISBE": current}}]),
        "VALUE_INR": value, "RISK": risk, "AUTO_ELIGIBLE": "",
        "STATUS": "pending_approval", "REJECT_REASON": "", "EDITED": "",
        "BEFORE_IMAGE": "", "VERIFIED": "", "VERIFY_NOTE": "", "ACTOR": "",
        "CREATED_AT": agent.now_ts(), "EXECUTED_AT": "", "UPDATED_AT": agent.now_ts()})
    conn.commit()
    agent.log(conn, "ai_optimizer", "queue", action_id, cause_id,
              f"Safety stock {current:,.0f} → {new_eisbe:,.0f} for {matnr} "
              f"queued for approval")
    return {"cause_id": cause_id, "action_id": action_id,
            "action": agent.public_action(
                db.one(conn, "SELECT * FROM ZACTION WHERE ACTION_ID=?", (action_id,)))}


# ==========================================================================
# per-row AI read: one-line diagnosis + the evidence behind it
# ==========================================================================

def row_insight(row: dict) -> dict:
    """Compose the AI's one-line read of a material row plus the evidence
    chips behind it. Pure function over the assembled inventory row - every
    number cited comes straight from the board."""
    lt = row.get("lead_time") or {}
    daily = (row.get("demand") or 0) / HORIZON
    sup = lt.get("supplier") or row.get("supplier") or "the supplier"
    days = row.get("risk_shortfall_days")
    buf_days = row.get("risk_buffer_days")
    lead = lt.get("actual_days")
    on_time = lt.get("on_time_rate")

    why: list[dict] = []

    def fact(label: str, value: str) -> None:
        why.append({"label": label, "value": value})

    fact("On hand", f"{row.get('stock', 0):,.0f} {row.get('meins', '')}".strip())
    if daily:
        fact("Daily burn", f"{daily:,.1f}")
    if row.get("cover_days") is not None:
        fact("Cover", f"{row['cover_days']} days")
    if row.get("safety") or row.get("safety_target"):
        fact("Safety have / target",
             f"{row.get('safety', 0):,.0f} / {row.get('safety_target', 0):,.0f}")
    if lead is not None:
        fact(f"Lead time · {sup}",
             f"{lead:.0f}d actual vs {lt.get('master_days', 0):.0f}d in SAP")
    if on_time is not None:
        fact("On-time record", f"{on_time:.0f}% over {lt.get('receipts', 0)} receipts")
    if (row.get("min_projected") or 0) < 0:
        fact("Deepest projected dip", f"{row['min_projected']:,.0f}")
    if row.get("line_stop_days") is not None:
        fact("First line stop", f"in {row['line_stop_days']} day(s)")
    if row.get("revenue_blocked"):
        fact("Revenue blocked", f"₹{row['revenue_blocked']:,.0f}")
    if row.get("excs"):
        fact("MRP exceptions", ", ".join(row["excs"]))

    status = row.get("status")
    if status == "critical" and row.get("asn_covered"):
        cov = row.get("asn_cover") or {}
        read = (f"The projected dip is already covered - {cov.get('qty', 0):,.0f} units on "
                f"{cov.get('asn_id', 'an inbound shipment')} land before it bites. "
                f"Track the truck; expediting or reordering now would double up.")
    elif status == "critical":
        head = (f"Stock runs dry in {days} day(s)" if days is not None
                else "The 60-day plan holds an uncovered requirement")
        if lead is not None and days is not None and lead > days:
            read = (f"{head}, and {sup}'s real {lead:.0f}-day lead time means a fresh PO "
                    f"lands too late - expedite the open order or pull a transfer instead "
                    f"of reordering.")
        elif row.get("revenue_blocked"):
            read = (f"{head} with ₹{row['revenue_blocked']:,.0f} of committed sales behind "
                    f"it - this is the row to clear first.")
        else:
            read = f"{head}; the drafted fix restores cover before the first build line feels it."
    elif status == "below_safety":
        read = (f"The buffer is breached{f' in {buf_days} day(s)' if buf_days is not None else ''} "
                f"but stock stays positive - confirm the next receipt lands on time and the "
                f"safety net rebuilds on its own.")
    elif status == "supply_late":
        if on_time is not None and on_time < 90:
            read = (f"An inbound receipt is late against its need date, and {sup}'s "
                    f"{on_time:.0f}% on-time record says this is a pattern, not an accident - "
                    f"reschedule the line and put the recovery date in writing.")
        else:
            read = ("An inbound receipt sits later than the plan needs it - a reschedule "
                    "fixes this on paper before it becomes a shortage in the warehouse.")
    elif status == "excess":
        parked = row.get("value") or 0
        read = (f"Supply exceeds what the build plan needs - roughly ₹{parked:,.0f} sits in "
                f"stock while open orders keep landing. Defer or trim before more cash parks here.")
    elif lt.get("status") == "at_risk":
        read = (f"The plan is clean today, but {sup} runs "
                f"{f'{on_time:.0f}% on-time' if on_time is not None else 'off its promised lead time'} - "
                f"one slipped receipt turns this row amber. Worth a watch, not a panic.")
    else:
        cover = row.get("cover_days")
        read = (f"Clean 60-day runway{f' with {cover} days of cover' if cover is not None else ''} - "
                f"supply, demand and buffer line up; nothing to do here.")
    if row.get("safety_stale"):
        read += " (The maintained safety setting looks inflated - the optimizer has a leaner target.)"
    return {"ai_read": read, "ai_why": why}


# ==========================================================================
# whole-board AI verdict
# ==========================================================================

GRADES = ((80, "Resilient"), (60, "Stable"), (40, "Strained"), (0, "Under pressure"))


def network_verdict(conn: sqlite3.Connection, inv: dict, risk: dict,
                    safety: dict) -> dict:
    """Score the whole board 0-100 across four legs and write the agent's
    verdict - every figure composed from the three live analyses."""
    rows = inv["rows"]
    lt = inv["lead_times"]
    tracked = max(1, lt["tracked"])
    counts = lt["counts"]
    reliability = max(0, min(100, round(
        100 - 100 * (counts.get("at_risk", 0) + 0.4 * counts.get("watch", 0)) / tracked)))

    s = safety["summary"]
    m = max(1, s["materials"])
    healthy_buffers = s["well_set"] + sum(1 for r in safety["rows"]
                                          if r["verdict"] == "release_cash")
    discipline = max(0, min(100, round(
        100 * healthy_buffers / m - 10 * min(3, s["no_buffer"] / 4))))

    total_value = inv.get("total_value") or 1
    parked = sum(r.get("value") or 0 for r in rows if r["status"] == "excess")
    capital = max(0, min(100, round(100 * (1 - min(1.0, 3 * parked / total_value)))))

    rs = risk["summary"]
    li = inv.get("line_impact") or {}
    exposure = max(0, min(100, round(
        100 - 140 * rs["high_risk"] / max(1, rs["materials"])
        - (15 if li.get("revenue_blocked") else 0))))

    score = round(0.3 * reliability + 0.25 * exposure + 0.25 * discipline + 0.2 * capital)
    grade = next(g for cut, g in GRADES if score >= cut)

    subscores = [
        {"key": "reliability", "label": "Supply reliability", "score": reliability,
         "note": f"{counts.get('at_risk', 0)} supplier(s) at risk, {counts.get('watch', 0)} on watch of {tracked} tracked"},
        {"key": "exposure", "label": "Revenue exposure", "score": exposure,
         "note": f"{rs['high_risk']} material(s) above 40% line-stop odds; ₹{rs['revenue_at_stake']:,.0f} at stake"},
        {"key": "discipline", "label": "Buffer discipline", "score": discipline,
         "note": f"{s['gaps']} gap(s), {s['no_buffer']} with no buffer, {s['well_set']} well set of {m}"},
        {"key": "capital", "label": "Capital efficiency", "score": capital,
         "note": f"₹{parked:,.0f} parked in overstock of ₹{total_value:,.0f} on hand"},
    ]
    weakest = min(subscores, key=lambda x: x["score"])
    strongest = max(subscores, key=lambda x: x["score"])

    # ---- top three do-today actions ----
    actions: list[dict] = []
    worst = next((r for r in risk["rows"] if not r["asn_covered"]
                  and r["band"] in ("severe", "high")), None)
    if worst:
        actions.append({
            "title": f"Cover {worst['name']}",
            "detail": (f"{worst['p_stockout']:.0f}% line-stop odds, runs out around "
                       f"{db.pretty(worst['runout_p50']) or 'inside the horizon'}"
                       + (f" with ₹{worst['revenue_blocked']:,.0f} behind it" if worst["revenue_blocked"] else "")),
            "route": "material", "matnr": worst["matnr"]})
    gap = next((r for r in safety["rows"] if r["verdict"] in ("no_buffer", "close_gap")), None)
    if gap:
        actions.append({
            "title": f"Set the buffer for {gap['name']}",
            "detail": (f"{gap['service_level']} service needs {gap['recommended']:,.0f}, "
                       f"maintained is {gap['current']:,.0f} - one governed update closes it"),
            "route": "ailab-safety", "matnr": gap["matnr"]})
    fat = max((r for r in rows if r["status"] == "excess"), key=lambda r: r.get("value") or 0,
              default=None)
    if fat:
        actions.append({
            "title": f"Release the cash in {fat['name']}",
            "detail": f"₹{fat.get('value', 0):,.0f} sits above the plan target - hand it to the Rebalance Agent",
            "route": "rebalance", "matnr": fat["matnr"]})
    while len(actions) < 3 and risk["rows"]:
        nxt = next((r for r in risk["rows"] if r["matnr"] not in
                    {a.get("matnr") for a in actions}), None)
        if not nxt:
            break
        actions.append({"title": f"Review {nxt['name']}",
                        "detail": f"{nxt['p_stockout']:.0f}% line-stop odds - next on the board",
                        "route": "material", "matnr": nxt["matnr"]})

    t = inv.get("today") or {}
    narrative = (
        f"The network scores {score}/100 - {grade.lower()}. "
        f"{strongest['label']} is the strong leg at {strongest['score']}, "
        f"{weakest['label'].lower()} is the weak one at {weakest['score']}. "
        f"Of {t.get('total_parts', len(rows))} materials, {t.get('critical_parts', 0)} can run short and "
        f"the simulation expects {rs['expected_stockouts']} stock-out(s) over 60 days"
        + (f", with the first build line stopping in {li['days_to_line_stop']} day(s) and "
           f"₹{li.get('revenue_blocked', 0):,.0f} of committed sales behind the shortages. "
           if li.get("days_to_line_stop") is not None else ". ")
        + (f"₹{s['cash_releasable']:,.0f} is releasable from over-set buffers while "
           f"{s['no_buffer']} material(s) run with none at all - both fixable through the governed queue. "
           if s["materials"] else "")
        + f"My advice: open the 7-day plan and work it top down - it is sequenced to move exactly these numbers.")

    return {"as_of": inv.get("as_of", ""), "score": score, "grade": grade,
            "subscores": subscores, "narrative": narrative, "actions": actions[:3]}


# ==========================================================================
# the 7-day work plan: everything that needs attention, sequenced
# ==========================================================================

MAX_TASKS_PER_DAY = 6


def work_plan(conn: sqlite3.Connection, inv: dict, risk: dict, safety: dict,
              verdict: dict) -> dict:
    """Day-by-day execution plan. Every attention item on the board goes into
    one pool with a severity and an act-by date, then the schedule is filled
    strictly worst-first / soonest-first - a day mixes rebalancing, follow-ups
    and approvals if that is what matters next. Each day's headline states
    the outcome if it lands."""
    anchor = db.from_dats(inv["as_of"]) if inv.get("as_of") else date.today()
    rows = inv["rows"]
    risk_by = {r["matnr"]: r for r in risk["rows"]}
    supply_planner.ensure_table(conn)
    open_recs = {r["matnr"]: r for r in supply_planner.state(conn)["recs"]
                 if r["status"] == "open"}
    pool: list[dict] = []

    def task(prio: int, act_by: int, kind: str, title: str, detail: str,
             owner: str, route: str, matnr: str = "", value: float = 0,
             value_label: str = "", why: str = "") -> None:
        pool.append({"prio": prio, "prio_label": f"P{prio}", "act_by": act_by,
                     "kind": kind, "title": title, "detail": detail,
                     "owner": owner, "route": route, "matnr": matnr,
                     "value": round(value, 2), "value_label": value_label,
                     "why": why,
                     "due": db.dats(anchor + timedelta(days=max(0, act_by)))})

    pending = (inv.get("today") or {}).get("open_actions", 0)
    if pending:
        task(1, 1, "approve", f"Approve or reject the {pending} drafted fixes",
             "Every fix the agents drafted waits on its named approver - the "
             "fastest unlock on the board", "Material planner", "resolution",
             value_label="the drafted fixes go live",
             why="Approvals gate every drafted fix - nothing the agents prepared "
                 "can execute until a named person signs it off. Clearing the "
                 "queue is the highest-leverage half hour of the week.")

    for r in (r for r in rows if r["status"] == "critical"):
        rk = risk_by.get(r["matnr"], {})
        revenue = r.get("revenue_blocked") or 0
        if r.get("asn_covered"):
            cov = r.get("asn_cover") or {}
            eta_days = max(1, (db.from_dats(cov["eta"]) - anchor).days) if cov.get("eta") else 1
            task(1, eta_days, "protect", f"Confirm the inbound for {r['name']}",
                 f"{cov.get('qty', 0):,.0f} units on {cov.get('asn_id', 'the ASN')} must land by "
                 f"{db.pretty(cov.get('eta', ''))} - hold the carrier to it, don't double-order",
                 "Buyer", "material", r["matnr"], revenue,
                 f"keeps ₹{revenue:,.0f} unblocked" if revenue else "the dip stays covered",
                 why=f"{r['name']} is critical, but a shipment already on the road covers "
                     "the projected dip - the only remaining risk is the truck slipping. "
                     "So the task is to verify, not to spend: expediting or reordering "
                     "now would double up stock.")
        else:
            days_dry = r.get("risk_shortfall_days")
            lt = r.get("lead_time") or {}
            lead = lt.get("actual_days")
            sup = lt.get("supplier") or "the supplier"
            expedite = lead is not None and days_dry is not None and lead > days_dry
            rec = open_recs.get(r["matnr"])
            odds = f"{rk.get('p_stockout', 100):.0f}% line-stop odds"
            runway = f"dry in {days_dry} day(s)" if days_dry is not None else "requirement uncovered"
            why = (f"The simulation puts {rk.get('p_stockout', 100):.0f}% line-stop "
                   f"odds on {r['name']} with a "
                   f"{days_dry if days_dry is not None else 0}-day runway")
            why += (f" - shorter than {sup}'s real {lead:.0f}-day lead time, which is "
                    "why a fresh order can't save it and the open PO must move instead."
                    if expedite else
                    ". Line-stop risk is the highest severity on the board - it "
                    "outranks every buffer fix and cleanup in the plan.")
            if revenue:
                why += f" ₹{revenue:,.0f} of committed sales sit behind it."
            # the exact action, from the drafted recommendation when one exists
            if rec and rec["rtype"] == "buy":
                title = f"Approve the drafted PO for {r['name']}"
                detail = (f"Buy {rec['qty']:,.0f} {rec.get('meins', '')} worth "
                          f"₹{rec['value_inr']:,.0f} - drafted, waiting on "
                          f"{rec.get('approver', 'the approver')} · {odds}, {runway}")
            elif rec and rec["rtype"] == "transfer":
                title = f"Release the stock transfer for {r['name']}"
                detail = (f"Move {rec['qty']:,.0f} {rec.get('meins', '')} from the depot "
                          f"(3-day internal transit) - drafted, waiting on "
                          f"{rec.get('approver', 'the approver')} · {odds}, {runway}")
            elif expedite and lt.get("next_po"):
                title = f"Expedite PO {lt['next_po']} for {r['name']}"
                detail = (f"Pull the {lt.get('next_delivery_qty', 0):,.0f}-unit line due "
                          f"{db.pretty(lt.get('next_delivery', ''))} in before the runway ends - "
                          f"a fresh order takes {lead:.0f} days, too late · {odds}")
            elif expedite:
                title = f"Expedite the open PO for {r['name']}"
                detail = (f"{odds}, {runway} - a fresh order takes {lead:.0f} days, too "
                          "late; pull the open PO in or transfer stock")
            else:
                title = f"Raise cover for {r['name']}"
                detail = (f"{odds}, {runway} - open the workbench and the PO/transfer "
                          "comes prefilled from the plan gap")
            task(1, max(1, days_dry or 1), "protect", title, detail,
                 "Material planner", "material", r["matnr"], revenue,
                 f"protects ₹{revenue:,.0f}" if revenue else "keeps the build line running",
                 why=why)

    for r in (r for r in rows if r["status"] == "below_safety"):
        task(2, max(1, r.get("risk_buffer_days") or 2), "confirm",
             f"Confirm the next receipt for {r['name']}",
             "Stock dips under the buffer but stays positive - a confirmed date "
             "closes this without spending anything", "Buyer", "material",
             r["matnr"], 0, "the buffer rebuilds on its own",
             why="The projected balance stays above zero, so no money is needed - "
                 "but the safety buffer is breached, and a buffer that's already "
                 "spent can't absorb the next surprise. One confirmed receipt date "
                 "closes the exposure.")

    for r in (r for r in rows if r["status"] == "supply_late"):
        lt = r.get("lead_time") or {}
        title = (f"Reschedule PO {lt['next_po']} for {r['name']}"
                 if lt.get("next_po") else f"Reschedule the late receipt for {r['name']}")
        task(2, 2, "reschedule", title,
             ((f"Move the {lt.get('next_delivery_qty', 0):,.0f}-unit line "
               f"({db.pretty(lt.get('next_delivery', ''))}) to the need date and get the "
               f"recovery in writing - {lt.get('supplier', 'the supplier')} runs "
               f"{lt.get('on_time_rate', 0):.0f}% on-time")
              if lt.get("next_po") and lt.get("on_time_rate") is not None else
              "An inbound element sits later than the plan needs it - fix it on paper "
              "before it becomes a warehouse problem"),
             "Buyer", "material", r["matnr"], 0, "the alert clears on the next MRP run",
             why=(f"A receipt sits later than its need date"
                  + (f", and {lt.get('supplier', 'the supplier')}'s "
                     f"{lt.get('on_time_rate', 0):.0f}% on-time record says this is a "
                     "pattern, not an accident" if lt.get("on_time_rate") is not None
                     else "")
                  + ". Rescheduled on paper now, it never becomes a physical shortage."))

    for x in (x for x in safety["rows"] if x["verdict"] in ("no_buffer", "close_gap")):
        task(2, 2 if x["verdict"] == "no_buffer" else 3, "buffer",
             f"Set the buffer on {x['name']}: {x['current']:,.0f} → {x['recommended']:,.0f}",
             f"{x['service_level']} service demands it - one governed update, "
             "the master-data owner approves, undo stays available",
             "Master-data owner", "ailab-safety", x["matnr"],
             -x["cash_impact"], f"closes a ₹{-x['cash_impact']:,.0f} risk gap",
             why=(f"The optimizer sizes this buffer from measured demand variability "
                  f"and {x['leadtime_days']:.0f}±{x['leadtime_sigma']:.1f}-day lead times: "
                  f"{x['service_level']} service needs {x['recommended']:,.0f}, the system "
                  f"holds {x['current']:,.0f}. "
                  + ("Running with no buffer at all means every supplier slip lands "
                     "straight on the line." if x["verdict"] == "no_buffer" else
                     "The gap is exactly the exposure the plan cannot absorb.")))

    for r in sorted((r for r in rows if r["status"] == "excess"),
                    key=lambda r: -(r.get("value") or 0)):
        val = r.get("value") or 0
        rec = open_recs.get(r["matnr"])
        exact = (f"Cancel {rec['qty']:,.0f} {rec.get('meins', '')} of open supply - "
                 f"releases ₹{rec['value_inr']:,.0f}, drafted and pre-checked against "
                 "every target" if rec and rec["rtype"] == "reduce" else
                 "Open orders keep landing on a position already above target - defer "
                 "or cancel before more cash parks here")
        task(2 if val > 1e6 else 3, 3, "release",
             f"Cancel the surplus supply on {r['name']}", exact,
             "Inventory controller",
             "rebalance", r["matnr"], val, f"frees ₹{val:,.0f} from stock",
             why=f"₹{val:,.0f} already sits above the plan target and open supply keeps "
                 "arriving on top of it. Cancelling supply nobody needs recalls the cash "
                 "without touching any safety target - the Rebalance Agent has each line "
                 "pre-checked.")

    for x in (x for x in safety["rows"] if x["verdict"] == "release_cash"):
        task(3, 4, "release",
             f"Trim the buffer on {x['name']}: {x['current']:,.0f} → {x['recommended']:,.0f}",
             f"The setting is above what {x['service_level']} service needs - "
             "the surplus is parked cash", "Master-data owner", "ailab-safety",
             x["matnr"], x["cash_impact"], f"releases ₹{x['cash_impact']:,.0f}",
             why=f"Measured variability says {x['recommended']:,.0f} covers "
                 f"{x['service_level']} service; everything above it is capital doing "
                 "nothing. Trimming through the governed queue keeps the change "
                 "reversible.")

    seen_sup: set[str] = set()
    for lt_row in inv["lead_times"]["rows"]:
        if lt_row["status"] == "at_risk" and lt_row["lifnr"] not in seen_sup:
            seen_sup.add(lt_row["lifnr"])
            task(2, 4, "supplier", f"Open a recovery plan with {lt_row['supplier']}",
                 (f"{lt_row['on_time_rate']:.0f}% on-time over {lt_row['receipts']} "
                  "receipts - draft the scorecard and recovery letter in the Outreach Desk"
                  if lt_row.get("on_time_rate") is not None else
                  "No usable delivery history - agree a confirmed schedule"),
                 "Operational buyer", "supplier", lt_row["matnr"], 0,
                 "future receipts start landing on time",
                 why=(f"{lt_row['supplier']}'s record"
                      + (f" ({lt_row['on_time_rate']:.0f}% on-time over "
                         f"{lt_row['receipts']} receipts)" if lt_row.get("on_time_rate")
                         is not None else "")
                      + " is a pattern, not an accident - and supplier reliability is "
                      "the board's weakest leg. Recovery starts with the record in "
                      "writing: a scorecard and a recovery letter, evidence attached."))
        elif lt_row.get("issue_type") in ("master_data_gap", "planning_and_delivery"):
            task(3, 4, "masterdata", f"Correct the lead time on {lt_row['material']}",
                 f"SAP plans {lt_row['master_days']:.0f}d but {lt_row['supplier']} delivers "
                 f"in {lt_row['actual_days']:.0f}d - fix PLIFZ so MRP stops planning fiction",
                 "Master-data owner", "material", lt_row["matnr"], 0,
                 "future orders sized to reality",
                 why=f"MRP schedules every future order with the {lt_row['master_days']:.0f}-day "
                     f"master value while reality runs {lt_row['actual_days']:.0f} days - so "
                     "every new PO is born late. Fixing the master data fixes all of them at once.")

    slow = 0
    for r in rows:
        if r["status"] == "healthy" and (r.get("cover_days") or 0) > 45 and slow < 6:
            slow += 1
            task(3, 5, "release", f"Disposition the idle stock in {r['name']}",
                 f"{r['cover_days']:.0f} days of cover against the plan - work it down, "
                 "pause replenishment, or move it where it earns",
                 "Inventory controller", "rebalance", r["matnr"], 0,
                 "cash and warehouse space stop aging",
                 why=f"{r['cover_days']:.0f} days of cover is far beyond anything the plan "
                     "needs - capital aging quietly in a warehouse. Giving it a disposition "
                     "now (work down, pause, move) beats a write-off review later.")

    # the closing verification is reserved - it anchors day 7 no matter how
    # crowded the week gets
    closer = {"prio": 3, "prio_label": "P3", "act_by": 7, "kind": "verify",
              "title": "Re-run the AI review",
              "detail": "One fresh scan verifies every executed fix against a "
                        "new plan and re-scores the board",
              "owner": "Material planner", "route": "review", "matnr": "",
              "value": 0, "value_label": "the week's work, proven on the record",
              "why": "A fix isn't done when it's executed - it's done when a fresh "
                     "plan run proves the alert is gone. The closing review turns "
                     "the week's work into evidence and re-scores the board.",
              "due": db.dats(anchor + timedelta(days=7))}

    # ---- schedule: a pure priority queue. Severity outranks everything -
    # every P1 (line-stop risk) fills the earliest days before any P2 buffer
    # or P3 cleanup, no matter how far out its run-out date sits. Within a
    # severity: soonest impact first, then the money at stake. Days fill in
    # that exact order; what doesn't fit the week stays on the radar.
    pool.sort(key=lambda t: (t["prio"], t["act_by"], -t["value"]))
    buckets: dict[int, list[dict]] = {d: [] for d in range(1, 8)}
    leftover = 0
    day = 1
    for t in pool:
        while day <= 7 and len(buckets[day]) >= MAX_TASKS_PER_DAY:
            day += 1
        if day > 7:
            leftover += 1
            continue
        buckets[day].append(t)
    buckets[7].append(closer)

    days = []
    for d in range(1, 8):
        tasks = buckets[d]
        if not tasks:
            continue
        days.append({"day": d, "date": db.dats(anchor + timedelta(days=d - 1)),
                     "outcome": _day_outcome(tasks), "tasks": tasks,
                     "value": round(sum(t["value"] for t in tasks), 2)})
    return {"as_of": inv.get("as_of", ""), "days": days,
            "total_tasks": len(pool) + 1, "leftover": leftover}


def _day_outcome(tasks: list[dict]) -> str:
    """One sentence for the day header: what lands if the day goes well."""
    protect = sum(t["value"] for t in tasks if t["kind"] in ("protect", "confirm"))
    release = sum(t["value"] for t in tasks if t["kind"] == "release")
    buffers = sum(1 for t in tasks if t["kind"] == "buffer")
    bits = []
    if protect:
        bits.append(f"₹{protect:,.0f} of committed sales protected")
    if release:
        bits.append(f"₹{release:,.0f} released back to cash")
    if buffers:
        bits.append(f"{buffers} buffer(s) set right")
    if any(t["kind"] == "approve" for t in tasks):
        bits.append("the drafted fixes go live")
    if any(t["kind"] == "supplier" for t in tasks):
        bits.append("supplier recovery in writing")
    if any(t["kind"] == "verify" for t in tasks):
        bits.append("the board re-scored on the record")
    return ("Done well → " + ", ".join(bits[:3])) if bits else \
        "Done well → a cleaner, quieter board"


# ==========================================================================
# what-if simulator
# ==========================================================================

def _scenario_metrics(conn: sqlite3.Connection, anchor: date) -> dict:
    """One in-memory MRP pass summarized for the simulator (no persistence)."""
    results = mrp_engine.run_mrp(conn, today=anchor, persist=False)
    mats = []
    sales_seen: dict[str, float] = {}
    first_stop = None
    for (matnr, werks), res in sorted(results.items()):
        if werks != PLANT or not res["demands"]:
            continue
        short = [dict(d, affected_qty=d["shortfall"]) for d in res["demands"]
                 if (d.get("shortfall") or 0) > 1e-9]
        # first day the projected physical balance goes negative
        bal, first_neg = res["stock"], None
        timeline = sorted([(r["date"], r["qty"]) for r in res["receipts"]]
                          + [(d["date"], -d["qty"]) for d in res["demands"]],
                          key=lambda e: (e[0], e[1] < 0))
        for ds, qty in timeline:
            bal += qty
            if bal < 0 and first_neg is None:
                first_neg = max(0, (db.from_dats(ds) - anchor).days)
        status = ("critical" if short or res["min_physical"] < 0 else
                  "below_safety" if res["eisbe"] and res["min_physical"] < res["eisbe"]
                  else "healthy")
        revenue = 0.0
        if short:
            tr = agent.trace_to_sales(conn, results, matnr, PLANT, short, anchor)
            revenue = tr["revenue"]
            for s in tr["sales"]:
                key = f"{s['vbeln']}/{s['posnr']}"
                sales_seen[key] = max(sales_seen.get(key, 0.0), s["value"] or 0.0)
            stop_day = max(0, (db.from_dats(min(d["date"] for d in short)) - anchor).days)
            first_stop = stop_day if first_stop is None else min(first_stop, stop_day)
        mats.append({"matnr": matnr, "name": agent.maktx(conn, matnr),
                     "status": status, "first_neg_day": first_neg,
                     "min_projected": round(res["min_physical"], 1),
                     "revenue_blocked": round(revenue, 2)})
    return {"materials": mats,
            "critical": sum(1 for m in mats if m["status"] == "critical"),
            "below_safety": sum(1 for m in mats if m["status"] == "below_safety"),
            "first_line_stop_days": first_stop,
            "revenue_blocked": round(sum(sales_seen.values()), 2)}


def what_if(conn: sqlite3.Connection, vendor: str = "", slip_days: int = 0,
            demand_pct: float = 0, safety_pct: float = 0) -> dict:
    """Run baseline vs perturbed plan inside a transaction, then roll back."""
    slip_days = max(0, min(21, int(slip_days)))
    demand_pct = max(-50, min(50, float(demand_pct)))
    safety_pct = max(-80, min(100, float(safety_pct)))
    anchor = _as_of(conn)
    baseline = _scenario_metrics(conn, anchor)
    try:
        if slip_days:
            lines = db.rows(conn, """
                SELECT e.EBELN, e.EBELP, e.ETENR, e.EINDT
                FROM EKET e JOIN EKPO p ON p.EBELN=e.EBELN AND p.EBELP=e.EBELP
                JOIN EKKO k ON k.EBELN=e.EBELN
                WHERE p.WERKS=? AND IFNULL(p.LOEKZ,'')='' AND (e.MENGE-e.WEMNG)>0
                  AND (?='' OR k.LIFNR=?)""", (PLANT, vendor, vendor))
            for ln in lines:
                conn.execute(
                    "UPDATE EKET SET EINDT=? WHERE EBELN=? AND EBELP=? AND ETENR=?",
                    (db.dats(db.from_dats(ln["EINDT"]) + timedelta(days=slip_days)),
                     ln["EBELN"], ln["EBELP"], ln["ETENR"]))
        if demand_pct:
            factor = 1 + demand_pct / 100
            conn.execute("""UPDATE VBEP SET BMENG = BMENG * ? WHERE (VBELN, POSNR)
                IN (SELECT VBELN, POSNR FROM VBAP WHERE WERKS=?)""", (factor, PLANT))
            conn.execute("UPDATE RESB SET BDMNG = BDMNG * ? WHERE WERKS=?",
                         (factor, PLANT))
        if safety_pct:
            conn.execute("UPDATE MARC SET EISBE = ROUND(EISBE * ?) WHERE WERKS=?",
                         (1 + safety_pct / 100, PLANT))
        scenario = _scenario_metrics(conn, anchor)
    finally:
        conn.rollback()

    base_by = {m["matnr"]: m for m in baseline["materials"]}
    changes = []
    for m in scenario["materials"]:
        b = base_by.get(m["matnr"])
        if not b:
            continue
        if (b["status"] != m["status"]
                or (b["first_neg_day"] or 99) != (m["first_neg_day"] or 99)):
            changes.append({"matnr": m["matnr"], "name": m["name"],
                            "before": b["status"], "after": m["status"],
                            "before_day": b["first_neg_day"],
                            "after_day": m["first_neg_day"],
                            "revenue_blocked": m["revenue_blocked"]})
    sev = {"critical": 0, "below_safety": 1, "healthy": 2}
    changes.sort(key=lambda c: (sev.get(c["after"], 3),
                                c["after_day"] if c["after_day"] is not None else 99,
                                -c["revenue_blocked"]))
    for scope in (baseline, scenario):
        scope.pop("materials", None)
    return {"as_of": db.dats(anchor),
            "params": {"vendor": vendor, "vendor_name":
                       agent.vendor_name(conn, vendor) if vendor else "",
                       "slip_days": slip_days, "demand_pct": demand_pct,
                       "safety_pct": safety_pct},
            "baseline": baseline, "scenario": scenario, "changes": changes}
