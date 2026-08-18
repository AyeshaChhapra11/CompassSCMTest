"""Agent 05 · Commitment Monitor — promises watched, breaches predicted.

Two families of promises are tracked as first-class objects:

- supplier promises: open EKET schedule lines — the vendor's confirmed date
- production promises: open AFPO order lines — the shop floor's finish date

Each open promise is scored against the promiser's own delivery record
(EKBE receipts vs EKET confirmations; AFPO actual vs basic finish), which
yields a predicted landing date BEFORE the due date arrives. A promise whose
predicted date lands after the material's projected shortfall is a breach in
the making. Hand-off drafts a pre-emptive delivery-recovery case in the
Outreach Desk under the same governance as every other outbound document.
"""
from __future__ import annotations

import json
import statistics
from datetime import date, timedelta

from . import agent, db, supplier_desk

PLANT = agent.PLANT
PLANT_NAMES = {"1000": "Chakan vehicle plant", "1100": "Nashik plant depot"}
KEPT_WINDOW_DAYS = 60     # look-back for the "promises kept" headline rate
MIN_HISTORY = 3           # receipts below this => prediction is low confidence
STATUS_ORDER = ["broken", "at_risk", "drifting", "on_track"]


def _confidence(n: int) -> str:
    return "high" if n >= 8 else "medium" if n >= MIN_HISTORY else "low"


def _trend(prior: list[int], recent: list[int]) -> str:
    """Kept-rate direction, first half of history vs second half."""
    if not prior or not recent:
        return "steady"
    rp = sum(1 for s in prior if s <= 0) / len(prior)
    rr = sum(1 for s in recent if s <= 0) / len(recent)
    return "improving" if rr > rp + 0.1 else "slipping" if rr < rp - 0.1 else "steady"


def vendor_reliability(conn) -> dict[str, dict]:
    """Per-vendor promise record: every goods receipt against the schedule-line
    date the vendor confirmed. slip <= 0 means the promise was kept."""
    rows = db.rows(conn, """
        SELECT k.LIFNR, b.BUDAT, e.EINDT FROM EKBE b
        JOIN EKKO k ON k.EBELN = b.EBELN
        JOIN EKET e ON e.EBELN = b.EBELN AND e.EBELP = b.EBELP
        WHERE b.BEWTP = 'E' AND k.LIFNR != '' AND e.EINDT != ''""")
    hist: dict[str, list[tuple[str, int]]] = {}
    for r in rows:
        slip = (db.from_dats(r["BUDAT"]) - db.from_dats(r["EINDT"])).days
        hist.setdefault(r["LIFNR"], []).append((r["BUDAT"], slip))
    out: dict[str, dict] = {}
    for lifnr, recs in hist.items():
        recs.sort()
        slips = [s for _, s in recs]
        late = [s for s in slips if s > 0]
        n = len(slips)
        kept_rate = sum(1 for s in slips if s <= 0) / n
        # expected slip on the next promise: chance of being late x typical
        # lateness when late — 0 for vendors who simply keep their word
        predicted = round((1 - kept_rate) * (statistics.median(late) if late else 0))
        out[lifnr] = {
            "lifnr": lifnr, "name": agent.vendor_name(conn, lifnr),
            "n": n, "kept_rate": round(kept_rate, 3),
            "median_slip": statistics.median(slips),
            "late_median": statistics.median(late) if late else 0,
            "predicted_slip": max(0, predicted),
            "trend": _trend(slips[: n // 2], slips[n // 2:]),
            "confidence": _confidence(n),
        }
    return out


def production_reliability(conn) -> dict[str, dict]:
    """Per-plant shop-floor promise record: actual completion (LTRMI) against
    the basic finish date (DGLTP) on closed production-order lines."""
    rows = db.rows(conn, """
        SELECT PWERK, DGLTP, LTRMI FROM AFPO
        WHERE LTRMI != '' AND DGLTP != ''""")
    hist: dict[str, list[int]] = {}
    for r in rows:
        slip = (db.from_dats(r["LTRMI"]) - db.from_dats(r["DGLTP"])).days
        hist.setdefault(r["PWERK"], []).append(slip)
    out: dict[str, dict] = {}
    for werk, slips in hist.items():
        late = [s for s in slips if s > 0]
        n = len(slips)
        kept_rate = sum(1 for s in slips if s <= 0) / n
        predicted = round((1 - kept_rate) * (statistics.median(late) if late else 0))
        out[werk] = {
            "n": n, "kept_rate": round(kept_rate, 3),
            "late_median": statistics.median(late) if late else 0,
            "predicted_slip": max(0, predicted),
            "confidence": _confidence(n),
        }
    return out


def _first_shortfalls(conn) -> dict[str, str]:
    """First projected-negative-balance date per material from the persisted
    MRP list — the day the promise is actually needed by."""
    out: dict[str, str] = {}
    for kp in db.rows(conn, "SELECT MATNR, DTNUM FROM MDKP WHERE PLWRK=?",
                      (PLANT,)):
        bal = 0.0
        for r in db.rows(conn, """SELECT DELKZ, MNG01, DAT00 FROM MDTB
                                  WHERE DTNUM=? ORDER BY DTPOS""",
                         (kp["DTNUM"],)):
            if r["DELKZ"] == "SH":
                continue
            if r["DELKZ"] == "WB":
                bal = r["MNG01"] or 0
            else:
                bal += r["MNG01"] or 0
            if bal < 0:
                out[kp["MATNR"]] = r["DAT00"]
                break
    return out


def _status(promised: date, predicted: date, needed: date | None,
            today: date) -> str:
    if promised < today:
        return "broken"
    if predicted <= promised:
        return "on_track"
    if needed is not None and predicted > needed:
        return "at_risk"
    return "drifting"


def state(conn, today: date | None = None) -> dict:
    """The full commitment board: ledger, breach radar and scoreboard."""
    today = today or date.today()
    vendors = vendor_reliability(conn)
    plants = production_reliability(conn)
    needed_by = _first_shortfalls(conn)

    ledger: list[dict] = []

    # -- supplier promises: open schedule lines ----------------------------
    for r in db.rows(conn, """
            SELECT k.LIFNR, e.EBELN, e.EBELP, e.EINDT, e.MENGE, e.WEMNG,
                   p.MATNR, p.NETPR, p.PEINH, p.WERKS
            FROM EKET e
            JOIN EKPO p ON p.EBELN = e.EBELN AND p.EBELP = e.EBELP
            JOIN EKKO k ON k.EBELN = e.EBELN
            WHERE e.WEMNG < e.MENGE AND e.EINDT != ''
                  AND p.LOEKZ = '' AND p.ELIKZ = '' AND k.LIFNR != ''"""):
        vs = vendors.get(r["LIFNR"]) or {}
        promised = db.from_dats(r["EINDT"])
        slip = vs.get("predicted_slip", 0)
        predicted = promised + timedelta(days=slip)
        need = needed_by.get(r["MATNR"])
        need_d = db.from_dats(need) if need else None
        open_qty = (r["MENGE"] or 0) - (r["WEMNG"] or 0)
        status = _status(promised, predicted, need_d, today)
        ledger.append({
            "id": f"PO {r['EBELN']}/{r['EBELP']}", "kind": "supplier",
            "ebeln": r["EBELN"], "ebelp": r["EBELP"],
            "matnr": r["MATNR"], "mat_name": agent.maktx(conn, r["MATNR"]),
            "party": vs.get("name") or agent.vendor_name(conn, r["LIFNR"]),
            "lifnr": r["LIFNR"],
            "open_qty": round(open_qty, 1),
            "value_inr": round(open_qty * ((r["NETPR"] or 0)
                                           / (r["PEINH"] or 1)), 2),
            "promised": r["EINDT"], "predicted": db.dats(predicted),
            "predicted_slip": slip if status != "broken"
            else (today - promised).days,
            "confidence": vs.get("confidence", "low"),
            "kept_rate": vs.get("kept_rate"),
            "needed_by": need or "",
            "buffer_days": (need_d - predicted).days if need_d else None,
            "status": status,
        })

    # -- production promises: open order lines -----------------------------
    for r in db.rows(conn, """
            SELECT a.AUFNR, a.POSNR, a.MATNR, a.PWERK, a.PSMNG, a.WEMNG,
                   a.DGLTP
            FROM AFPO a
            WHERE a.ELIKZ = '' AND a.WEMNG < a.PSMNG AND a.DGLTP != ''"""):
        ps = plants.get(r["PWERK"]) or {}
        promised = db.from_dats(r["DGLTP"])
        slip = ps.get("predicted_slip", 0)
        predicted = promised + timedelta(days=slip)
        need = needed_by.get(r["MATNR"])
        need_d = db.from_dats(need) if need else None
        open_qty = (r["PSMNG"] or 0) - (r["WEMNG"] or 0)
        status = _status(promised, predicted, need_d, today)
        ledger.append({
            "id": f"PrdOrd {r['AUFNR']}", "kind": "production",
            "aufnr": r["AUFNR"],
            "matnr": r["MATNR"], "mat_name": agent.maktx(conn, r["MATNR"]),
            "party": PLANT_NAMES.get(r["PWERK"], r["PWERK"]),
            "open_qty": round(open_qty, 1),
            "value_inr": round(open_qty
                               * agent.price_of(conn, r["MATNR"], PLANT), 2),
            "promised": r["DGLTP"], "predicted": db.dats(predicted),
            "predicted_slip": slip if status != "broken"
            else (today - promised).days,
            "confidence": ps.get("confidence", "low"),
            "kept_rate": ps.get("kept_rate"),
            "needed_by": need or "",
            "buffer_days": (need_d - predicted).days if need_d else None,
            "status": status,
        })

    ledger.sort(key=lambda c: (STATUS_ORDER.index(c["status"]),
                               -(c["value_inr"] or 0)))

    # -- headline rate: promises settled in the recent window --------------
    window = db.dats(today - timedelta(days=KEPT_WINDOW_DAYS))
    recent = db.rows(conn, """
        SELECT b.BUDAT, e.EINDT FROM EKBE b
        JOIN EKET e ON e.EBELN = b.EBELN AND e.EBELP = b.EBELP
        WHERE b.BEWTP = 'E' AND b.BUDAT >= ? AND e.EINDT != ''""", (window,))
    kept_recent = sum(1 for r in recent if r["BUDAT"] <= r["EINDT"])

    by_status = {s: [c for c in ledger if c["status"] == s]
                 for s in STATUS_ORDER}
    scoreboard = sorted(vendors.values(),
                        key=lambda v: (v["kept_rate"], -v["n"]))
    exposure = {v["lifnr"]: 0.0 for v in scoreboard}
    for c in ledger:
        if c["kind"] == "supplier":
            exposure[c["lifnr"]] = (exposure.get(c["lifnr"], 0.0)
                                    + c["value_inr"])
    for v in scoreboard:
        v["open_exposure"] = round(exposure.get(v["lifnr"], 0.0), 2)

    return {
        "as_of": db.dats(today),
        "kpis": {
            "open": len(ledger),
            "open_value": round(sum(c["value_inr"] for c in ledger), 2),
            "broken": len(by_status["broken"]),
            "broken_value": round(sum(c["value_inr"]
                                      for c in by_status["broken"]), 2),
            "at_risk": len(by_status["at_risk"]),
            "at_risk_value": round(sum(c["value_inr"]
                                       for c in by_status["at_risk"]), 2),
            "drifting": len(by_status["drifting"]),
            "kept_rate_window": (round(kept_recent / len(recent), 3)
                                 if recent else None),
            "kept_window_days": KEPT_WINDOW_DAYS,
            "settled_window": len(recent),
        },
        "ledger": ledger,
        "scoreboard": scoreboard,
    }


def summary(conn, today: date | None = None) -> dict:
    """Light counts for the sidebar badge without shipping the whole board."""
    s = state(conn, today)
    return {"attention": s["kpis"]["broken"] + s["kpis"]["at_risk"],
            "open": s["kpis"]["open"],
            "at_risk_value": s["kpis"]["at_risk_value"]}


def draft_breach_case(conn, ebeln: str, ebelp: str,
                      today: date | None = None) -> str:
    """One-click hand-off: turn a predicted breach on one schedule line into a
    pre-emptive delivery-recovery case in the Outreach Desk. Shaped exactly
    like the desk's own escalation cases so the studio renders it natively."""
    today = today or date.today()
    supplier_desk.ensure_table(conn)
    key = f"{ebeln}/{ebelp}"
    # reuse an open commitment case for this line instead of stacking copies
    for r in db.rows(conn, """SELECT CASE_ID, EVIDENCE FROM ZSDCASE
                              WHERE CTYPE='escalation' AND STATUS='detected'"""):
        if json.loads(r["EVIDENCE"] or "{}").get("commitment") == key:
            return r["CASE_ID"]
    row = db.one(conn, """
        SELECT k.LIFNR, e.EINDT, e.MENGE, e.WEMNG, p.MATNR, p.NETPR, p.PEINH
        FROM EKET e
        JOIN EKPO p ON p.EBELN = e.EBELN AND p.EBELP = e.EBELP
        JOIN EKKO k ON k.EBELN = e.EBELN
        WHERE e.EBELN=? AND e.EBELP=? AND e.WEMNG < e.MENGE""", (ebeln, ebelp))
    if not row:
        raise ValueError(f"no open schedule line {key}")
    vs = vendor_reliability(conn).get(row["LIFNR"]) or {}
    name = vs.get("name") or agent.vendor_name(conn, row["LIFNR"])
    promised = db.from_dats(row["EINDT"])
    slip = max(1, vs.get("predicted_slip", 0),
               (today - promised).days if promised < today else 0)
    open_qty = (row["MENGE"] or 0) - (row["WEMNG"] or 0)
    value = round(open_qty * ((row["NETPR"] or 0) / (row["PEINH"] or 1)), 2)
    need = _first_shortfalls(conn).get(row["MATNR"], "")
    # ask for the earlier of the original promise and the day production
    # actually needs the parts — never later than the promise itself
    requested = min([d for d in (promised, db.from_dats(need) if need else None)
                     if d is not None])
    already_late = promised < today
    line = {"ebeln": ebeln, "ebelp": ebelp, "matnr": row["MATNR"],
            "mat_name": agent.maktx(conn, row["MATNR"]),
            "eindt": row["EINDT"], "days_late": slip,
            "open_qty": round(open_qty, 1), "value_inr": value}
    case_id = supplier_desk._next_case_id(conn)
    db.insert(conn, "ZSDCASE", {
        "CASE_ID": case_id, "CTYPE": "escalation", "LIFNR": row["LIFNR"],
        "MATERIALS": json.dumps([row["MATNR"]]),
        "TITLE": (f"{'Delivery recovery' if already_late else 'Pre-emptive delivery confirmation'}"
                  f" · PO {key} · {name}"),
        "SEVERITY": "P1" if value > 1e6 or (need and db.from_dats(need)
                                            <= today + timedelta(days=7))
        else "P2",
        "EVIDENCE": json.dumps({
            "commitment": key, "past_due": [line], "drift": [],
            "total_value": value, "raised_by": "Commitment Monitor",
            "prediction": {"kept_rate": vs.get("kept_rate"),
                           "late_median": vs.get("late_median"),
                           "n": vs.get("n"), "needed_by": need}}),
        "DRAFT": json.dumps({
            "to": supplier_desk.field(f"{name} — supply program office"),
            "subject": supplier_desk.field(
                f"{'Recovery' if already_late else 'Delivery confirmation'} "
                f"required: PO {key}, predicted {slip} day(s) late, "
                f"₹{value:,.0f} open value"),
            "message": supplier_desk.field(
                (f"This line is {slip} day(s) past the confirmed date. "
                 if already_late else
                 f"Compass projects this delivery to land ~{slip} day(s) "
                 f"after the confirmed date, based on your last "
                 f"{vs.get('n', 0)} receipts "
                 f"({(vs.get('kept_rate') or 0) * 100:.0f}% kept on time). ")
                + ("Production consumes this material from "
                   f"{db.pretty(need)} — " if need else "")
                + "please confirm the delivery date below within 48 hours "
                  "or propose a recovery plan."),
            "requested_dates": [{
                "ebeln": ebeln, "ebelp": ebelp, "matnr": row["MATNR"],
                "new_date": supplier_desk.field(
                    db.dats(max(requested, today + timedelta(days=1))),
                    "review",
                    "Requested confirmation date is the buyer's call — "
                    "Compass proposes the day production needs the parts."),
            }]}),
        "STATUS": "detected", "DOC": "", "BEFORE_IMAGE": "",
        "VERIFIED": "", "VERIFY_NOTE": "", "REJECT_REASON": "",
        "ACTOR": "", "CREATED_AT": agent.now_ts(),
        "UPDATED_AT": agent.now_ts()})
    agent.log(conn, "commitment-monitor", "draft_breach_case",
              detail=f"{case_id} drafted for PO {key} ({name})")
    conn.commit()
    return case_id
