"""Deterministic synthetic SAP MRP/PP dataset with seeded root causes.

Scenario tags on purchased materials:
  normal        JIT PO schedule lines, no exceptions
  late_po       vendor V003 POs arrive ~2 weeks after the requirement -> exc 10
  leadtime      PLIFZ says 7 days, EKBE receipt history says ~24 -> overdue PO, exc 07
  stale_safety  legacy EISBE ~5x weekly demand -> phantom shortages, exc 96
  overstock     inflated EISBE drove a surplus PO nobody needs -> exc 20 (+96)
  sto           shortage at 1000 while 1100 holds stock (and SPEME blocked) -> exc 10, line-down risk
  overdue_plaf  planned order start date slipped into the past -> exc 05/06, convertible to PR

Run:  python -m backend.generate_dataset  [db_path]
"""
from __future__ import annotations

import json
import math
import random
import sys
from datetime import date, timedelta

from . import db, mrp_engine
from .sap_schema import create_all

SEED = 42

CUSTOMERS = [
    ("C001", "Ashva Motors Ltd", "Pune"),
    ("C002", "Bharat AutoWorks", "Chennai"),
    ("C003", "Meridian EV Pvt Ltd", "Bengaluru"),
]
VENDORS = [
    ("V001", "Deccan Wires & Cables", "Hyderabad"),
    ("V002", "Sunrise Connectors", "Coimbatore"),
    ("V003", "Kripa Polymers", "Rajkot"),
    ("V004", "Orion Electronics", "Noida"),
    ("V005", "Shakti Metal Works", "Ludhiana"),
]

# matnr: (description, kunnr, weekly qty, net price INR, MTO?)
FGS = {
    "FG-HARN-A1": ("Main Wiring Harness - Ashva T1x", "C001", 200, 4200, False),
    "FG-HARN-B2": ("Cabin Harness - Bharat LCV", "C002", 180, 3100, False),
    "FG-ECU-M1":  ("Engine ECU Assembly - Meridian EV", "C003", 60, 8900, True),
    "FG-BCM-A2":  ("Body Control Module - Ashva SUV", "C001", 170, 5600, False),
    "FG-SENS-B1": ("Sensor Cluster - Bharat HCV", "C002", 160, 2700, False),
    "FG-INST-M2": ("Instrument Panel Harness - Meridian", "C003", 150, 3800, False),
    "FG-CONN-A3": ("Connector Box Assembly - Ashva", "C001", 220, 1900, False),
    "FG-LAMP-B3": ("Lamp Wiring Assembly - Bharat", "C002", 140, 1450, False),
}

# matnr: (description, in-house production days)
HALBS = {
    "SA-LOOM-01": ("Wire Loom, Front", 4), "SA-LOOM-02": ("Wire Loom, Rear", 4),
    "SA-LOOM-03": ("Cabin Loom", 4), "SA-PCB-01": ("Controller PCB Assembly", 3),
    "SA-CONN-01": ("Connector Subassembly 12P", 2), "SA-RELAY-01": ("Relay Module", 3),
    "SA-SENS-01": ("Sensor Harness", 3), "SA-SHELL-01": ("Moulded Shell", 2),
    "SA-LAMP-01": ("Lamp Cluster Subassembly", 3), "SA-DASH-01": ("Dash Loom", 4),
    "SA-PWR-01": ("Power Distribution Assembly", 3), "SA-ECU-CORE": ("ECU Core Module", 3),
}

# matnr: (description, vendor, price INR, PLIFZ days, unit, scenario)
ROHS = {
    "RM-WIRE-15":   ("Auto Cable 1.5mm FLRY", "V001", 18, 7, "M", "leadtime"),
    "RM-WIRE-25":   ("Auto Cable 2.5mm FLRY", "V001", 26, 7, "M", "leadtime"),
    "RM-CONN-12P":  ("Connector 12-pin", "V002", 22, 10, "ST", "normal"),
    "RM-CONN-24P":  ("Connector 24-pin Sealed", "V002", 48, 21, "ST", "sto"),
    "RM-TERM-BR":   ("Brass Terminal 2.8mm", "V005", 1.2, 9, "ST", "stale_safety"),
    "RM-FUSE-10A":  ("Blade Fuse 10A", "V004", 3.5, 8, "ST", "overstock"),
    "RM-RELAY-12V": ("Relay 12V 30A", "V004", 85, 12, "ST", "normal"),
    "RM-PCB-4L":    ("PCB 4-layer Blank", "V004", 220, 14, "ST", "normal"),
    "RM-MCU-32B":   ("MCU 32-bit Automotive", "V004", 310, 14, "ST", "normal"),
    "RM-RESIN-PA66":("PA66 Resin Granules", "V003", 210, 10, "KG", "late_po"),
    "RM-TAPE-PVC":  ("PVC Harness Tape", "V003", 95, 10, "ST", "late_po"),
    "RM-GROMMET":   ("Rubber Grommet 22mm", "V003", 4.5, 10, "ST", "late_po"),
    "RM-CLIP-NYL":  ("Nylon Cable Clip", "V003", 1.8, 8, "ST", "overdue_plaf"),
    "RM-SLEEVE-6":  ("Braided Sleeve 6mm", "V003", 25, 8, "M", "overdue_plaf"),
    "RM-LED-W":     ("LED White 1W", "V004", 12, 12, "ST", "normal"),
    "RM-SENS-TEMP": ("Temperature Sensor Element", "V004", 190, 7, "ST", "leadtime"),
    "RM-CRIMP-T2":  ("Crimp Terminal T2", "V005", 0.9, 9, "ST", "normal"),
    "RM-BRKT-STL":  ("Steel Bracket Pressed", "V005", 35, 7, "ST", "leadtime"),
    "RM-SCR-M4":    ("Screw M4x12 Zn", "V005", 0.6, 7, "ST", "normal"),
    "RM-LABEL-PET": ("PET Label Roll", "V001", 150, 10, "ST", "normal"),
}

BOMS: dict[str, list[tuple[str, float]]] = {
    "FG-HARN-A1": [("SA-LOOM-01", 1), ("SA-LOOM-02", 1), ("SA-CONN-01", 2),
                   ("RM-TAPE-PVC", 0.5), ("RM-GROMMET", 6)],
    "FG-HARN-B2": [("SA-LOOM-02", 1), ("SA-LOOM-03", 1), ("RM-CONN-24P", 2),
                   ("RM-TAPE-PVC", 0.4), ("RM-CLIP-NYL", 12)],
    "FG-ECU-M1":  [("SA-ECU-CORE", 1), ("SA-PCB-01", 1), ("RM-CONN-24P", 1),
                   ("RM-SCR-M4", 8)],
    "FG-BCM-A2":  [("SA-PCB-01", 1), ("SA-RELAY-01", 1), ("SA-PWR-01", 1),
                   ("RM-SCR-M4", 6)],
    "FG-SENS-B1": [("SA-SENS-01", 1), ("RM-SENS-TEMP", 3), ("RM-CONN-12P", 2)],
    "FG-INST-M2": [("SA-DASH-01", 1), ("SA-LOOM-01", 1), ("RM-CONN-12P", 3),
                   ("RM-SLEEVE-6", 1.2)],
    "FG-CONN-A3": [("SA-CONN-01", 4), ("SA-SHELL-01", 1), ("RM-LABEL-PET", 0.1)],
    "FG-LAMP-B3": [("SA-LAMP-01", 1), ("SA-RELAY-01", 1), ("RM-LED-W", 6),
                   ("RM-CLIP-NYL", 8)],
    "SA-LOOM-01": [("RM-WIRE-15", 12), ("RM-TERM-BR", 24), ("RM-TAPE-PVC", 0.3)],
    "SA-LOOM-02": [("RM-WIRE-25", 8), ("RM-TERM-BR", 16), ("RM-SLEEVE-6", 0.8)],
    "SA-LOOM-03": [("RM-WIRE-15", 10), ("RM-TERM-BR", 20), ("RM-CLIP-NYL", 6)],
    "SA-PCB-01":  [("RM-PCB-4L", 1), ("RM-MCU-32B", 1), ("RM-RESIN-PA66", 0.05)],
    "SA-CONN-01": [("RM-CONN-12P", 1), ("RM-RESIN-PA66", 0.02), ("RM-CRIMP-T2", 12)],
    "SA-RELAY-01":[("RM-RELAY-12V", 2), ("RM-CONN-12P", 1)],
    "SA-SENS-01": [("RM-SENS-TEMP", 2), ("RM-WIRE-15", 3), ("RM-TERM-BR", 6)],
    "SA-SHELL-01":[("RM-RESIN-PA66", 0.15)],
    "SA-LAMP-01": [("RM-LED-W", 4), ("RM-WIRE-15", 2)],
    "SA-DASH-01": [("RM-WIRE-25", 6), ("RM-TERM-BR", 12), ("RM-GROMMET", 4)],
    "SA-PWR-01":  [("RM-FUSE-10A", 8), ("RM-RELAY-12V", 1), ("RM-BRKT-STL", 1)],
    "SA-ECU-CORE":[("RM-MCU-32B", 1), ("RM-PCB-4L", 1), ("RM-BRKT-STL", 1)],
}

PLANT = "1000"
PLANT2 = "1100"
LGORT = "0001"


class Ids:
    def __init__(self):
        self.vbeln = 9000000
        self.aufnr = 1000100
        self.plnum = 6000000
        self.rsnum = 500000
        self.ebeln_open = 4500000100
        self.ebeln_hist = 4500000900
        self.stlnr = 0

    def next(self, attr, width=10):
        setattr(self, attr, getattr(self, attr) + 1)
        return str(getattr(self, attr)).zfill(width)


def main(db_path: str | None = None, today: date | None = None) -> None:
    rng = random.Random(SEED)
    today = today or date.today()
    ids = Ids()
    conn = db.get_conn(db_path)
    create_all(conn)
    d = lambda off: db.shift(today, off)   # noqa: E731

    for kunnr, name, city in CUSTOMERS:
        db.insert(conn, "KNA1", {"KUNNR": kunnr, "NAME1": name, "ORT01": city,
                                 "LAND1": "IN", "KTOKD": "0001"})
    for lifnr, name, city in VENDORS:
        db.insert(conn, "LFA1", {"LIFNR": lifnr, "NAME1": name, "ORT01": city,
                                 "LAND1": "IN", "KTOKK": "0001"})

    # ---------------- master data ----------------
    def mara(matnr, mtart, desc, meins, spart="10"):
        db.insert(conn, "MARA", {"MATNR": matnr, "MTART": mtart, "MATKL": mtart[:2],
                                 "MBRSH": "A", "MEINS": meins, "BRGEW": 0.5,
                                 "NTGEW": 0.45, "GEWEI": "KG", "ERSDA": d(-700),
                                 "LAEDA": d(-30), "MSTAE": "", "PRDHA": "", "SPART": spart})
        db.insert(conn, "MAKT", {"MATNR": matnr, "SPRAS": "E", "MAKTX": desc})

    def marc(matnr, werks, **kw):
        base = {"MATNR": matnr, "WERKS": werks, "DISMM": "PD", "DISPO": "001",
                "DISLS": "EX", "BSTMI": 0, "BSTMA": 0, "BSTFE": 0, "BSTRF": 1,
                "EISBE": 0, "MINBE": 0, "PLIFZ": 0, "WEBAZ": 1, "DZEIT": 0,
                "BESKZ": "E", "SOBSL": "", "STRGR": "", "MTVFP": "02",
                "FHORI": "000", "LGRAD": 95, "SBDKZ": "2", "KZKRI": "",
                "MMSTA": "", "EKGRP": "001", "LGPRO": LGORT, "LGFSB": LGORT}
        base.update(kw)
        db.insert(conn, "MARC", base)

    def mard(matnr, werks, labst, speme=0, insme=0):
        db.insert(conn, "MARD", {"MATNR": matnr, "WERKS": werks, "LGORT": LGORT,
                                 "LABST": labst, "INSME": insme, "SPEME": speme,
                                 "UMLME": 0, "EINME": 0, "RETME": 0,
                                 "LFGJA": str(today.year), "LFMON": f"{today.month:02d}"})

    def mbew(matnr, werks, price, stock):
        db.insert(conn, "MBEW", {"MATNR": matnr, "BWKEY": werks, "VPRSV": "S",
                                 "VERPR": round(price * 0.98, 2), "STPRS": price,
                                 "PEINH": 1, "BKLAS": "3000", "LBKUM": stock,
                                 "SALK3": round(stock * price, 2), "WAERS": "INR"})

    # ---------------- demand & supply computation ----------------
    # FG deliveries: weekly, first one in 8 days
    delivery_offsets = [8 + 7 * k for k in range(6)]

    # FG orders: production order covers weeks 0-1, planned orders weeks 2-5
    fg_orders: dict[str, list[dict]] = {}   # matnr -> [{kind,start,finish,qty,...}]
    for matnr, (_desc, _kun, weekly, _pr, _mto) in FGS.items():
        orders = [{"kind": "FE", "start": delivery_offsets[0] - 3,
                   "finish": delivery_offsets[0] - 1, "qty": 2 * weekly}]
        for k in range(2, 6):
            orders.append({"kind": "PA", "start": delivery_offsets[k] - 3,
                           "finish": delivery_offsets[k] - 1, "qty": weekly})
        fg_orders[matnr] = orders

    # HALB demand events = component draws at FG order starts
    halb_events: dict[str, dict[int, float]] = {m: {} for m in HALBS}
    roh_events: dict[str, dict[int, float]] = {m: {} for m in ROHS}
    for matnr, orders in fg_orders.items():
        for o in orders:
            for comp, per in BOMS[matnr]:
                tgt = halb_events if comp in HALBS else roh_events
                tgt[comp][o["start"]] = tgt[comp].get(o["start"], 0) + per * o["qty"]

    # HALB orders: stock covers the first draw; orders cover events from day ~19 on
    halb_orders: dict[str, list[dict]] = {m: [] for m in HALBS}
    halb_weekly: dict[str, float] = {}
    for matnr, events in halb_events.items():
        total = sum(events.values())
        halb_weekly[matnr] = total / 6.0
        dzeit = HALBS[matnr][1]
        first_draw = min(events.keys(), default=0)
        for off in sorted(events):
            if off == first_draw:
                continue  # covered by stock
            kind = "FE" if off <= 21 else "PA"
            halb_orders[matnr].append({"kind": kind, "start": off - dzeit,
                                       "finish": off - 1, "qty": events[off]})
    # seeded surplus planned order on SA-RELAY-01 (chasing a stale safety stock)
    halb_orders["SA-RELAY-01"].append({"kind": "PA", "start": 38, "finish": 42,
                                       "qty": 4 * halb_weekly["SA-RELAY-01"],
                                       "surplus": True})

    # ROH events from HALB order component draws
    for matnr, orders in halb_orders.items():
        for o in orders:
            for comp, per in BOMS[matnr]:
                roh_events[comp][o["start"]] = roh_events[comp].get(o["start"], 0) \
                    + per * o["qty"]

    roh_weekly = {m: sum(ev.values()) / 6.0 for m, ev in roh_events.items()}

    # ---------------- write material master ----------------
    for matnr, (desc, _kun, weekly, price, mto) in FGS.items():
        mara(matnr, "FERT", desc, "ST")
        marc(matnr, PLANT, BESKZ="E", DZEIT=3, STRGR="20" if mto else "40",
             SBDKZ="1" if mto else "2", DISPO="001")
        stock = round(0.3 * weekly)
        mard(matnr, PLANT, stock)
        mbew(matnr, PLANT, round(price * 0.62, 2), stock)

    for matnr, (desc, dzeit) in HALBS.items():
        mara(matnr, "HALB", desc, "ST")
        w = halb_weekly[matnr]
        eisbe = round(6 * w) if matnr == "SA-RELAY-01" else 0
        marc(matnr, PLANT, BESKZ="E", DZEIT=dzeit, DISPO="002", EISBE=eisbe)
        stock = round(4 * w) if matnr == "SA-RELAY-01" else round(2.4 * w)
        mard(matnr, PLANT, stock)
        mbew(matnr, PLANT, round(sum(
            (ROHS[c][2] if c in ROHS else 100) * q for c, q in BOMS[matnr]) * 1.25, 2),
            stock)

    roh_stock: dict[str, float] = {}
    for matnr, (desc, lifnr, price, plifz, meins, scen) in ROHS.items():
        mara(matnr, "ROH", desc, meins)
        w = roh_weekly[matnr]
        eisbe = {"stale_safety": round(5 * w), "overstock": round(12 * w),
                 "normal": round(0.3 * w)}.get(scen, 0)
        stock = {"late_po": 2.6, "leadtime": 2.4, "stale_safety": 2.6,
                 "overstock": 3.0, "sto": 0.4, "overdue_plaf": 3.4,
                 "normal": 3.2}[scen] * w
        stock = round(stock)
        roh_stock[matnr] = stock
        marc(matnr, PLANT, BESKZ="F", PLIFZ=plifz, DISPO="M01", EISBE=eisbe,
             KZKRI="X" if matnr in ("RM-CONN-24P", "RM-MCU-32B") else "")
        if scen == "sto":
            mard(matnr, PLANT, stock, speme=1200)
            marc(matnr, PLANT2, BESKZ="F", PLIFZ=plifz, DISMM="ND", DISPO="M01")
            mard(matnr, PLANT2, round(4 * w))
            mbew(matnr, PLANT2, price, round(4 * w))
        else:
            mard(matnr, PLANT, stock)
        mbew(matnr, PLANT, price, stock)

    # ---------------- BOMs (MAST/STKO/STPO) ----------------
    for parent, comps in BOMS.items():
        stlnr = ids.next("stlnr", 8)
        db.insert(conn, "MAST", {"MATNR": parent, "WERKS": PLANT, "STLAN": "1",
                                 "STLNR": stlnr, "STLAL": "01"})
        db.insert(conn, "STKO", {"STLTY": "M", "STLNR": stlnr, "STLAL": "01",
                                 "BMENG": 1, "BMEIN": "ST", "STLST": "01",
                                 "DATUV": d(-700), "ANDAT": d(-700)})
        for i, (comp, qty) in enumerate(comps, start=1):
            db.insert(conn, "STPO", {"STLTY": "M", "STLNR": stlnr,
                                     "STLKN": f"{i:08d}", "POSNR": f"{i*10:04d}",
                                     "IDNRK": comp, "MENGE": qty,
                                     "MEINS": ROHS[comp][4] if comp in ROHS else "ST",
                                     "POSTP": "L", "AUSCH": 0, "DATUV": d(-700)})

    # ---------------- sales orders ----------------
    fg_sales: dict[str, dict] = {}
    for matnr, (desc, kunnr, weekly, netpr, mto) in FGS.items():
        vbeln = ids.next("vbeln", 10)
        kwmeng = weekly * 6
        netwr = round(kwmeng * netpr, 2)
        db.insert(conn, "VBAK", {"VBELN": vbeln, "ERDAT": d(-20), "AUART": "OR",
                                 "VKORG": "1000", "VTWEG": "10", "SPART": "10",
                                 "KUNNR": kunnr, "NETWR": netwr, "WAERK": "INR",
                                 "VDATU": d(delivery_offsets[0]),
                                 "BSTNK": f"OEM-PO-{vbeln[-4:]}", "AUDAT": d(-20),
                                 "ERNAM": "EDI"})
        db.insert(conn, "VBAP", {"VBELN": vbeln, "POSNR": "000010", "MATNR": matnr,
                                 "WERKS": PLANT, "KWMENG": kwmeng, "VRKME": "ST",
                                 "NETWR": netwr, "WAERK": "INR", "NETPR": netpr,
                                 "PSTYV": "TAN", "LGORT": LGORT, "ABGRU": "",
                                 "ARKTX": desc})
        for k, off in enumerate(delivery_offsets, start=1):
            db.insert(conn, "VBEP", {"VBELN": vbeln, "POSNR": "000010",
                                     "ETENR": f"{k:04d}", "EDATU": d(off),
                                     "WMENG": weekly, "BMENG": weekly,
                                     "MBDAT": d(off - 2), "ETTYP": "CP",
                                     "LIFSP": "", "WADAT": d(off - 1)})
        fg_sales[matnr] = {"vbeln": vbeln, "posnr": "000010"}

    # ---------------- production & planned orders with RESB ----------------
    def make_order(matnr, o, kdauf="", kdpos=""):
        rsnum = ids.next("rsnum", 10)
        if o["kind"] == "FE":
            aufnr = ids.next("aufnr", 12)
            db.insert(conn, "AFKO", {"AUFNR": aufnr, "RSNUM": rsnum,
                                     "GLTRP": d(o["finish"]), "GSTRP": d(o["start"]),
                                     "GLTRS": d(o["finish"]), "GSTRS": d(o["start"]),
                                     "GAMNG": o["qty"], "GMEIN": "ST",
                                     "PLNBEZ": matnr, "DISPO": "001", "FEVOR": "001",
                                     "STLBEZ": matnr, "AUFPL": rsnum})
            db.insert(conn, "AFPO", {"AUFNR": aufnr, "POSNR": "0001", "MATNR": matnr,
                                     "PWERK": PLANT, "DWERK": PLANT,
                                     "PSMNG": o["qty"], "WEMNG": 0, "PSAMG": 0,
                                     "KDAUF": kdauf, "KDPOS": kdpos,
                                     "DGLTP": d(o["finish"]), "LTRMI": "",
                                     "DAUAT": "PP01", "ELIKZ": ""})
            ref = {"AUFNR": aufnr, "PLNUM": ""}
        else:
            plnum = ids.next("plnum", 10)
            db.insert(conn, "PLAF", {"PLNUM": plnum, "MATNR": matnr, "PLWRK": PLANT,
                                     "PWWRK": PLANT, "GSMNG": o["qty"], "TLMNG": 0,
                                     "MEINS": "ST", "PSTTR": d(o["start"]),
                                     "PEDTR": d(o["finish"]),
                                     "PERTR": d(o["start"] - 3), "PAART": "LA",
                                     "BESKZ": "E", "SOBES": "", "DISPO": "001",
                                     "KDAUF": kdauf, "KDPOS": kdpos, "FLIEF": "",
                                     "RSNUM": rsnum, "STLFX": "X", "KNTTP": ""})
            ref = {"AUFNR": "", "PLNUM": plnum}
        for i, (comp, per) in enumerate(BOMS[matnr], start=1):
            db.insert(conn, "RESB", {"RSNUM": rsnum, "RSPOS": f"{i:04d}",
                                     "MATNR": comp, "WERKS": PLANT, "LGORT": LGORT,
                                     "BDMNG": round(per * o["qty"], 3), "ENMNG": 0,
                                     "BDTER": d(o["start"]),
                                     "MEINS": ROHS[comp][4] if comp in ROHS else "ST",
                                     "SHKZG": "H", "AUFNR": ref["AUFNR"],
                                     "PLNUM": ref["PLNUM"], "BAUGR": matnr,
                                     "XLOEK": "", "KZEAR": "", "POSNR": "",
                                     "DUMPS": ""})

    for matnr, orders in fg_orders.items():
        mto = FGS[matnr][4]
        so = fg_sales[matnr]
        for o in orders:
            make_order(matnr, o, kdauf=so["vbeln"] if mto else "",
                       kdpos=so["posnr"] if mto else "")
    for matnr, orders in halb_orders.items():
        for o in orders:
            make_order(matnr, o)

    # ---------------- purchase orders per scenario ----------------
    def make_po(matnr, lines, bedat_off, lifnr=None, bsart="NB", reswk=""):
        """lines: [(eindt_off, qty)] -> one PO with EKET schedule lines."""
        info = ROHS[matnr]
        ebeln = ids.next("ebeln_open", 10)
        db.insert(conn, "EKKO", {"EBELN": ebeln, "BUKRS": "1000", "BSTYP": "F",
                                 "BSART": bsart, "LIFNR": lifnr or info[1],
                                 "RESWK": reswk, "EKORG": "1000", "EKGRP": "001",
                                 "WAERS": "INR", "BEDAT": d(bedat_off),
                                 "AEDAT": d(bedat_off), "ERNAM": "MRP",
                                 "ZTERM": "N030", "STATU": "", "FRGKE": "R"})
        total = sum(q for _o, q in lines)
        db.insert(conn, "EKPO", {"EBELN": ebeln, "EBELP": "00010", "MATNR": matnr,
                                 "WERKS": PLANT, "LGORT": LGORT, "MENGE": total,
                                 "MEINS": info[4], "NETPR": info[2], "PEINH": 1,
                                 "NETWR": round(total * info[2], 2), "ELIKZ": "",
                                 "LOEKZ": "", "PSTYP": "0", "KNTTP": "",
                                 "MATKL": "RO", "PLIFZ": info[3]})
        for k, (off, qty) in enumerate(lines, start=1):
            db.insert(conn, "EKET", {"EBELN": ebeln, "EBELP": "00010",
                                     "ETENR": f"{k:04d}", "EINDT": d(off),
                                     "SLFDT": d(off), "MENGE": qty, "WEMNG": 0,
                                     "BANFN": "", "BNFPO": ""})
        return ebeln

    def depletion_offset(matnr):
        cum = 0.0
        for off in sorted(roh_events[matnr]):
            cum += roh_events[matnr][off]
            if cum > roh_stock[matnr]:
                return off
        return None

    def jit_lines(matnr, min_keep, lot):
        """Schedule-line plan keeping projected stock >= min_keep."""
        bal = roh_stock[matnr]
        lines = []
        for off in sorted(roh_events[matnr]):
            qty = roh_events[matnr][off]
            while bal - qty < min_keep:
                add = math.ceil(max(lot, min_keep + qty - bal))
                lines.append((off - 1, add))
                bal += add
            bal -= qty
        return lines

    seeded: dict[str, dict] = {}   # matnr -> scenario facts (for tests/agent docs)
    for matnr, (desc, lifnr, price, plifz, meins, scen) in ROHS.items():
        w = roh_weekly[matnr]
        total = sum(roh_events[matnr].values())
        depl = depletion_offset(matnr)
        if scen == "normal":
            lines = jit_lines(matnr, min_keep=round(0.3 * w) + 0.2 * w,
                              lot=round(2.5 * w))
            if lines:
                make_po(matnr, lines, bedat_off=lines[0][0] - plifz)
        elif scen == "late_po":
            qty = math.ceil(total - roh_stock[matnr] + w)
            ebeln = make_po(matnr, [(depl + 14, qty)], bedat_off=depl + 14 - plifz)
            seeded[matnr] = {"scen": scen, "ebeln": ebeln, "need_off": depl,
                             "eindt_off": depl + 14}
        elif scen == "leadtime":
            qty = math.ceil(total - roh_stock[matnr] + w)
            ebeln = make_po(matnr, [(-3, qty)], bedat_off=-10)
            seeded[matnr] = {"scen": scen, "ebeln": ebeln, "need_off": depl}
        elif scen == "stale_safety":
            lines = jit_lines(matnr, min_keep=0.5 * w, lot=round(w))
            make_po(matnr, lines, bedat_off=lines[0][0] - plifz if lines else 0)
            seeded[matnr] = {"scen": scen}
        elif scen == "overstock":
            lines = jit_lines(matnr, min_keep=0.5 * w, lot=round(w))
            make_po(matnr, lines, bedat_off=lines[0][0] - plifz if lines else 0)
            ebeln = make_po(matnr, [(38, math.ceil(4 * w))], bedat_off=24)
            seeded[matnr] = {"scen": scen, "surplus_ebeln": ebeln}
        elif scen == "sto":
            qty = math.ceil(total - roh_stock[matnr] + 0.5 * w)
            ebeln = make_po(matnr, [(30, qty)], bedat_off=30 - plifz)
            seeded[matnr] = {"scen": scen, "ebeln": ebeln, "need_off": depl}
        elif scen == "overdue_plaf":
            qty = math.ceil(total - roh_stock[matnr] + 0.5 * w)
            plnum = ids.next("plnum", 10)
            db.insert(conn, "PLAF", {"PLNUM": plnum, "MATNR": matnr, "PLWRK": PLANT,
                                     "PWWRK": PLANT, "GSMNG": qty, "TLMNG": 0,
                                     "MEINS": meins, "PSTTR": d(-6), "PEDTR": d(4),
                                     "PERTR": d(-9), "PAART": "NB", "BESKZ": "F",
                                     "SOBES": "", "DISPO": "M01", "KDAUF": "",
                                     "KDPOS": "", "FLIEF": lifnr, "RSNUM": "",
                                     "STLFX": "", "KNTTP": ""})
            seeded[matnr] = {"scen": scen, "plnum": plnum, "qty": qty}

    # ---------------- closed PO history + EKBE receipts ----------------
    for matnr, (desc, lifnr, price, plifz, meins, scen) in ROHS.items():
        w = roh_weekly[matnr]
        for j, bedat_off in enumerate((-80, -52, -27)):
            actual_lt = rng.randint(22, 26) if scen == "leadtime" \
                else plifz + rng.randint(-2, 2)
            qty = round(2.5 * w) or 10
            ebeln = ids.next("ebeln_hist", 10)
            budat_off = bedat_off + actual_lt
            db.insert(conn, "EKKO", {"EBELN": ebeln, "BUKRS": "1000", "BSTYP": "F",
                                     "BSART": "NB", "LIFNR": lifnr, "RESWK": "",
                                     "EKORG": "1000", "EKGRP": "001", "WAERS": "INR",
                                     "BEDAT": d(bedat_off), "AEDAT": d(bedat_off),
                                     "ERNAM": "MRP", "ZTERM": "N030", "STATU": "",
                                     "FRGKE": "R"})
            db.insert(conn, "EKPO", {"EBELN": ebeln, "EBELP": "00010",
                                     "MATNR": matnr, "WERKS": PLANT, "LGORT": LGORT,
                                     "MENGE": qty, "MEINS": meins, "NETPR": price,
                                     "PEINH": 1, "NETWR": round(qty * price, 2),
                                     "ELIKZ": "X", "LOEKZ": "", "PSTYP": "0",
                                     "KNTTP": "", "MATKL": "RO", "PLIFZ": plifz})
            db.insert(conn, "EKET", {"EBELN": ebeln, "EBELP": "00010",
                                     "ETENR": "0001", "EINDT": d(bedat_off + plifz),
                                     "SLFDT": d(bedat_off + plifz), "MENGE": qty,
                                     "WEMNG": qty, "BANFN": "", "BNFPO": ""})
            db.insert(conn, "EKBE", {"EBELN": ebeln, "EBELP": "00010", "ZEKKN": "00",
                                     "VGABE": "1", "GJAHR": str(today.year),
                                     "BELNR": f"50000{ebeln[-4:]}", "BUZEI": "0001",
                                     "BEWTP": "E", "BWART": "101",
                                     "BUDAT": d(budat_off), "MENGE": qty,
                                     "DMBTR": round(qty * price, 2), "SHKZG": "S",
                                     "MATNR": matnr, "WERKS": PLANT})

    conn.execute("INSERT OR REPLACE INTO ZCONFIG VALUES ('seeded_scenarios', ?)",
                 (json.dumps(seeded),))
    conn.commit()

    # ---------------- initial MRP run -> MDKP/MDTB ----------------
    mrp_engine.run_mrp(conn, today=today)
    conn.commit()
    conn.close()


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
    print("dataset generated")
