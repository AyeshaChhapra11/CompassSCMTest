"""Simplified net-requirements MRP over the synthetic SAP tables.

Per material/plant it builds the MD04-style stock/requirements list, pegs
receipts to demands greedily (FIFO by date) and derives MD06 exception
messages from the pegging result:

  05/06  planned order opening/start date in the past
  07     PO / production order finish date in the past
  10     receipt pegged to an earlier demand -> reschedule in (DAT01 = needed-by)
  15     receipt needed much later than scheduled (> RESCHED_OUT_TOL days)
  20     receipt not needed at all within the horizon -> cancel
  40     demand that cannot be covered by stock + receipts in the horizon
  96     demand satisfied only by dipping below safety stock (projected
         physical balance < EISBE while >= 0)

Simplifications (documented): the run does not create supply proposals, does
not re-explode BOMs (dependent demand comes from RESB seeded by the dataset /
mutated by agent actions), and MDTB carries the exception number in an
explicit AUSNR column.
"""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from . import db
from .sap_schema import DELKZ_TEXT

HORIZON_DAYS = 60
RESCHED_IN_TOL = 2     # receipt later than need-by by >= this many days -> 10
RESCHED_OUT_TOL = 28   # receipt earlier than need-by by > this many days -> 15


# --------------------------------------------------------------------------
# element collection
# --------------------------------------------------------------------------

def _receipts(conn: sqlite3.Connection, matnr: str, werks: str) -> list[dict]:
    out: list[dict] = []
    # purchase order schedule lines (incl. STOs) -> BE
    for r in db.rows(conn, """
        SELECT k.EBELN, p.EBELP, e.ETENR, e.EINDT, e.MENGE, e.WEMNG,
               k.LIFNR, k.BSART, k.RESWK, k.BEDAT
        FROM EKET e
        JOIN EKPO p ON p.EBELN = e.EBELN AND p.EBELP = e.EBELP
        JOIN EKKO k ON k.EBELN = e.EBELN
        WHERE p.MATNR = ? AND p.WERKS = ? AND IFNULL(p.LOEKZ,'') = ''
          AND IFNULL(p.ELIKZ,'') = ''""", (matnr, werks)):
        open_qty = (r["MENGE"] or 0) - (r["WEMNG"] or 0)
        if open_qty > 0:
            out.append({"delkz": "U1" if r["BSART"] == "UB" else "BE",
                        "delnr": r["EBELN"], "delps": r["EBELP"], "delet": r["ETENR"],
                        "date": r["EINDT"], "qty": open_qty, "lifnr": r["LIFNR"] or "",
                        "bedat": r["BEDAT"]})
    # purchase requisitions -> BA
    for r in db.rows(conn, """
        SELECT BANFN, BNFPO, MENGE, LFDAT FROM EBAN
        WHERE MATNR = ? AND WERKS = ? AND IFNULL(LOEKZ,'') = ''""", (matnr, werks)):
        out.append({"delkz": "BA", "delnr": r["BANFN"], "delps": r["BNFPO"], "delet": "",
                    "date": r["LFDAT"], "qty": r["MENGE"] or 0, "lifnr": ""})
    # planned orders -> PA
    for r in db.rows(conn, """
        SELECT PLNUM, GSMNG, PSTTR, PEDTR, PERTR FROM PLAF
        WHERE MATNR = ? AND PLWRK = ?""", (matnr, werks)):
        out.append({"delkz": "PA", "delnr": r["PLNUM"], "delps": "", "delet": "",
                    "date": r["PEDTR"], "qty": r["GSMNG"] or 0, "lifnr": "",
                    "psttr": r["PSTTR"], "pertr": r["PERTR"]})
    # production orders -> FE
    for r in db.rows(conn, """
        SELECT a.AUFNR, a.PSMNG, a.WEMNG, a.DGLTP, k.GSTRP
        FROM AFPO a JOIN AFKO k ON k.AUFNR = a.AUFNR
        WHERE a.MATNR = ? AND a.PWERK = ? AND IFNULL(a.ELIKZ,'') = ''""", (matnr, werks)):
        open_qty = (r["PSMNG"] or 0) - (r["WEMNG"] or 0)
        if open_qty > 0:
            out.append({"delkz": "FE", "delnr": r["AUFNR"], "delps": "", "delet": "",
                        "date": r["DGLTP"], "qty": open_qty, "lifnr": "",
                        "gstrp": r["GSTRP"]})
    return out


def _demands(conn: sqlite3.Connection, matnr: str, werks: str) -> list[dict]:
    out: list[dict] = []
    # sales order schedule lines -> VC
    for r in db.rows(conn, """
        SELECT e.VBELN, e.POSNR, e.ETENR, e.EDATU, e.BMENG, a.KUNNR
        FROM VBEP e
        JOIN VBAP p ON p.VBELN = e.VBELN AND p.POSNR = e.POSNR
        JOIN VBAK a ON a.VBELN = e.VBELN
        WHERE p.MATNR = ? AND p.WERKS = ? AND IFNULL(p.ABGRU,'') = ''""",
                      (matnr, werks)):
        if (r["BMENG"] or 0) > 0:
            out.append({"delkz": "VC", "delnr": r["VBELN"], "delps": r["POSNR"],
                        "delet": r["ETENR"], "date": r["EDATU"], "qty": r["BMENG"],
                        "kunnr": r["KUNNR"]})
    # dependent reservations -> SB
    for r in db.rows(conn, """
        SELECT RSNUM, RSPOS, BDMNG, ENMNG, BDTER, AUFNR, PLNUM, BAUGR FROM RESB
        WHERE MATNR = ? AND WERKS = ? AND IFNULL(XLOEK,'') = ''
          AND IFNULL(KZEAR,'') = ''""", (matnr, werks)):
        open_qty = (r["BDMNG"] or 0) - (r["ENMNG"] or 0)
        if open_qty > 0:
            out.append({"delkz": "SB", "delnr": r["RSNUM"], "delps": r["RSPOS"],
                        "delet": "", "date": r["BDTER"], "qty": open_qty,
                        "aufnr": r["AUFNR"] or "", "plnum": r["PLNUM"] or "",
                        "baugr": r["BAUGR"] or ""})
    return out


def element_key(el: dict) -> str:
    return f"{el['delkz']}:{el['delnr']}:{el.get('delps','')}:{el.get('delet','')}"


# --------------------------------------------------------------------------
# the MRP run for one material/plant
# --------------------------------------------------------------------------

def run_material(conn: sqlite3.Connection, matnr: str, werks: str,
                 today: date | None = None) -> dict:
    today = today or date.today()
    today_s = db.dats(today)
    horizon_end = db.dats(today + timedelta(days=HORIZON_DAYS))

    marc = db.one(conn, "SELECT * FROM MARC WHERE MATNR=? AND WERKS=?", (matnr, werks)) or {}
    eisbe = marc.get("EISBE") or 0.0
    stock = sum((r["LABST"] or 0) for r in
                db.rows(conn, "SELECT LABST FROM MARD WHERE MATNR=? AND WERKS=?",
                        (matnr, werks)))

    receipts = sorted([r for r in _receipts(conn, matnr, werks) if r["date"] <= horizon_end],
                      key=lambda r: r["date"])
    demands = sorted([d for d in _demands(conn, matnr, werks) if d["date"] <= horizon_end],
                     key=lambda d: d["date"])

    # ---- greedy FIFO pegging: stock first, then receipts in date order ----
    pegs: dict[str, list[dict]] = {}      # receipt key -> [{demand, qty}]
    stock_left = stock
    rec_pool = [dict(r, left=r["qty"]) for r in receipts]
    for d in demands:
        need = d["qty"]
        take = min(stock_left, need)
        stock_left -= take
        need -= take
        d["from_stock"] = take
        d["covered_by"] = []
        for r in rec_pool:
            if need <= 0:
                break
            if r["left"] <= 0:
                continue
            take = min(r["left"], need)
            r["left"] -= take
            need -= take
            d["covered_by"].append({"receipt": element_key(r), "qty": take,
                                    "receipt_date": r["date"]})
            pegs.setdefault(element_key(r), []).append(
                {"demand": element_key(d), "qty": take, "demand_date": d["date"],
                 "delkz": d["delkz"], "delnr": d["delnr"],
                 "delps": d.get("delps", "")})
        d["shortfall"] = need

    # ---- exceptions ----
    exceptions: list[dict] = []

    def add_exc(el: dict, ausnr: str, dat01: str = "", note: str = "") -> None:
        el.setdefault("excs", []).append(ausnr)
        el["dat01"] = dat01 or el.get("dat01", "")
        exceptions.append({"MATNR": matnr, "WERKS": werks, "AUSNR": ausnr,
                           "DELKZ": el["delkz"], "DELNR": el["delnr"],
                           "DELPS": el.get("delps", ""), "DAT00": el["date"],
                           "DAT01": dat01, "MNG01": el["qty"], "NOTE": note})

    for r in rec_pool:
        pegged = pegs.get(element_key(r), [])
        earliest_need = min((p["demand_date"] for p in pegged), default=None)
        if r["delkz"] == "PA":
            if r.get("psttr") and r["psttr"] < today_s:
                add_exc(r, "06", note="planned order start date in the past")
            elif r.get("pertr") and r["pertr"] < today_s:
                add_exc(r, "05", note="planned order opening date in the past")
        if r["date"] < today_s and r["delkz"] in ("BE", "U1", "FE", "BA"):
            add_exc(r, "07", note="receipt finish date in the past")
        elif earliest_need and _days_between(earliest_need, r["date"]) >= RESCHED_IN_TOL:
            add_exc(r, "10", dat01=earliest_need,
                    note=f"needed {_days_between(earliest_need, r['date'])} days earlier")
        elif r["left"] >= r["qty"] - 1e-9 and pegged == []:
            add_exc(r, "20", note="receipt not required within the horizon")
        elif earliest_need and _days_between(r["date"], earliest_need) > RESCHED_OUT_TOL:
            add_exc(r, "15", dat01=earliest_need, note="receipt far earlier than needed")

    # projected physical balance to detect safety-stock dips
    timeline = sorted(
        [dict(r, kind="R") for r in rec_pool] + [dict(d, kind="D") for d in demands],
        key=lambda e: (e["date"], 0 if e["kind"] == "R" else 1))
    phys = stock
    min_phys = stock
    for el in timeline:
        phys += el["qty"] if el["kind"] == "R" else -el["qty"]
        el["phys_after"] = phys
        min_phys = min(min_phys, phys)
        if el["kind"] == "D":
            if el["shortfall"] > 1e-9:
                add_exc(el, "40", note="no coverage within the planning horizon")
            elif 0 <= phys < eisbe:
                add_exc(el, "96", note="projected stock below safety stock")

    # ---- MD04 element list (WB, SH, then timeline) with running available ----
    elements: list[dict] = []
    avail = stock
    elements.append({"delkz": "WB", "delnr": "", "delps": "", "date": today_s,
                     "qty": stock, "avail": avail, "excs": [], "dat01": "",
                     "text": DELKZ_TEXT["WB"]})
    if eisbe:
        avail -= eisbe
        elements.append({"delkz": "SH", "delnr": "", "delps": "", "date": today_s,
                         "qty": -eisbe, "avail": avail, "excs": [], "dat01": "",
                         "text": DELKZ_TEXT["SH"]})
    for el in timeline:
        avail += el["qty"] if el["kind"] == "R" else -el["qty"]
        elements.append({"delkz": el["delkz"], "delnr": el["delnr"],
                         "delps": el.get("delps", ""), "date": el["date"],
                         "qty": el["qty"] if el["kind"] == "R" else -el["qty"],
                         "avail": avail, "excs": el.get("excs", []),
                         "dat01": el.get("dat01", ""),
                         "lifnr": el.get("lifnr", ""), "kunnr": el.get("kunnr", ""),
                         "text": DELKZ_TEXT.get(el["delkz"], el["delkz"])})

    total_demand = sum(d["qty"] for d in demands)
    weekly = total_demand / (HORIZON_DAYS / 7) if total_demand else 0.0
    return {"matnr": matnr, "werks": werks, "stock": stock, "eisbe": eisbe,
            "elements": elements, "exceptions": exceptions, "pegs": pegs,
            "demands": demands, "receipts": rec_pool,
            "min_physical": min_phys, "weekly_demand": weekly}


def _days_between(a: str, b: str) -> int:
    """b - a in days for DATS strings."""
    return (db.from_dats(b) - db.from_dats(a)).days


# --------------------------------------------------------------------------
# full run + MDKP/MDTB persistence
# --------------------------------------------------------------------------

def planned_materials(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    return [(r["MATNR"], r["WERKS"]) for r in
            db.rows(conn, "SELECT MATNR, WERKS FROM MARC WHERE DISMM != 'ND' "
                          "ORDER BY MATNR, WERKS")]


def run_mrp(conn: sqlite3.Connection, materials: list[tuple[str, str]] | None = None,
            today: date | None = None, persist: bool = True) -> dict:
    """Run MRP for the given (or all) materials; returns {(matnr, werks): result}."""
    mats = materials or planned_materials(conn)
    results: dict = {}
    for matnr, werks in mats:
        results[(matnr, werks)] = run_material(conn, matnr, werks, today=today)
    if persist:
        _persist(conn, results, today or date.today())
    return results


def _persist(conn: sqlite3.Connection, results: dict, today: date) -> None:
    aussl_of = {r["AUSNR"]: r["AUSSL"] for r in db.rows(conn, "SELECT * FROM T458A")}
    for (matnr, werks), res in results.items():
        dtnum = f"{matnr}#{werks}"
        conn.execute("DELETE FROM MDTB WHERE DTNUM=?", (dtnum,))
        conn.execute("DELETE FROM MDKP WHERE DTNUM=?", (dtnum,))
        marc = db.one(conn, "SELECT * FROM MARC WHERE MATNR=? AND WERKS=?",
                      (matnr, werks)) or {}
        mara = db.one(conn, "SELECT MEINS FROM MARA WHERE MATNR=?", (matnr,)) or {}
        db.insert(conn, "MDKP", {
            "DTART": "MD", "MATNR": matnr, "PLWRK": werks, "DTNUM": dtnum,
            "DSDAT": db.dats(today), "DISPO": marc.get("DISPO", ""),
            "DISMM": marc.get("DISMM", ""), "BESKZ": marc.get("BESKZ", ""),
            "MEINS": mara.get("MEINS", ""), "EISBE": marc.get("EISBE") or 0,
            "MDANZ": len(res["elements"]),
            "BERW1": round(res["min_physical"], 1), "BERW2": 0})
        for i, el in enumerate(res["elements"], start=1):
            exc = el["excs"][0] if el["excs"] else ""
            db.insert(conn, "MDTB", {
                "DTNUM": dtnum, "DTPOS": f"{i:04d}",
                "DAT00": el["date"], "DAT01": el.get("dat01", ""),
                "DELKZ": el["delkz"], "DELNR": el["delnr"],
                "DELPS": el.get("delps", ""), "DELET": "",
                "MNG01": round(el["qty"], 3), "MNG02": round(el["avail"], 3),
                "PLUMI": "+" if el["qty"] >= 0 else "-",
                "AUSKZ": "X" if exc else "", "AUSSL": aussl_of.get(exc, ""),
                "AUSNR": exc, "LIFNR": el.get("lifnr", ""),
                "KUNNR": el.get("kunnr", ""), "UMSKZ": "", "PLAAB": ""})
    conn.commit()


def all_exceptions(results: dict) -> list[dict]:
    out = []
    for res in results.values():
        out.extend(res["exceptions"])
    return out
