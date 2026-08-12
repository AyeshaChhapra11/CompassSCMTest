"""Deterministic synthetic SAP MRP/PP dataset for a vehicle OEM.

Sahyadri Motors (fictional, Mahindra-like): the Chakan plant (1000) assembles
SUVs, pickups, LCVs, tractors and EVs from in-house aggregates (engines,
gearboxes, axles, battery packs) plus Tier-1 bought-in components; Nashik
(1100) is the sister plant / parts depot. Demand is the company's own weekly
build program: head office commits weekly production targets per model,
dispatched to the company's regional vehicle yards (stored as SD orders).

Scenario tags on purchased materials:
  normal        JIT PO schedule lines, no exceptions
  late_po       vendor V003 POs arrive ~2 weeks after the requirement -> exc 10
  leadtime      PLIFZ says 7 days, EKBE receipt history says ~24 -> overdue PO, exc 07
  stale_safety  legacy EISBE ~5x weekly demand -> phantom shortages, exc 96
  overstock     inflated EISBE drove a surplus PO nobody needs -> exc 20 (+96)
  sto           shortage at 1000 while 1100 holds stock -> exc 10, line-down risk
  overdue_plaf  planned order start date slipped into the past -> exc 05/06
  quality_hold  shortage while a blocked GR lot sits at the plant -> releasable
  moq           gap below the supplier minimum order quantity (BSTMI/BSTRF)
  dual_source   two vendors in history: recent one unreliable, alternate punctual
  demand_drop   surplus PO bought for a since-cancelled customer order -> exc 20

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

# Fixed generation date: every run of the generator produces byte-identical
# data, so demo state survives restarts and regenerations. Shift this (or pass
# `today`) when the dataset should move forward in time.
ANCHOR_TODAY = date(2026, 8, 12)

# The company's own regional vehicle yards — where finished vehicles are
# dispatched each week to meet the build program (no external dealers).
CUSTOMERS = [
    ("C001", "West Region Vehicle Yard", "Pune"),
    ("C002", "South Region Vehicle Yard", "Chennai"),
    ("C003", "EV Program Yard", "Bengaluru"),
    ("C004", "Central Region Vehicle Yard", "Indore"),
    ("C005", "Agri Division Yard", "Hosur"),
]
VENDORS = [
    ("V001", "Deccan Castings & Forge", "Kolhapur"),
    ("V002", "Sunrise Powertrain Systems", "Coimbatore"),
    ("V003", "Asha Auto Trim & Glass", "Rajkot"),
    ("V004", "Orion Mobility Electronics", "Noida"),
    ("V005", "Shakti Forge & Fasteners", "Ludhiana"),
    ("V006", "Falcon Radials", "Gurugram"),
    ("V007", "Vega Tyre & Rubber Co", "Aurangabad"),
]

# matnr: (description, kunnr, weekly qty, net price INR, MTO?)
FGS = {
    "VH-SUV-TRX":  ("Trekker TRX 4x4 SUV", "C001", 200, 1150000, False),
    "VH-PIK-D12":  ("Dakar Pickup 1.2T", "C002", 180, 890000, False),
    "VH-EV-VOLTZ": ("Volt-Z Electric SUV", "C003", 60, 1850000, True),
    "VH-LCV-C7":   ("CityLoad 7 LCV", "C004", 170, 780000, False),
    "VH-TRC-A57":  ("AgriRaj 575 DI Tractor", "C005", 160, 640000, False),
    "VH-SUV-TRXL": ("Trekker TRX-L 7-seat SUV", "C001", 150, 1320000, False),
    "VH-TRC-A42":  ("AgriRaj 425 Tractor", "C005", 220, 520000, False),
    "VH-PIK-D9":   ("Dakar Pickup 0.9T", "C002", 140, 810000, False),
    "VH-EV-ZIPP":  ("Zipp-E City EV", "C003", 90, 950000, True),
    "VH-SUV-RGE":  ("Ridge 4x2 Urban SUV", "C001", 120, 1240000, False),
    "VH-EV-VOLTX": ("Volt-X Long Range EV", "C003", 110, 1980000, False),
    "VH-LCV-C4":   ("CityLoad 4 LCV", "C004", 100, 690000, False),
}

# matnr: (description, in-house production days)
HALBS = {
    "AG-ENG-D20":   ("2.0L Diesel Engine Assembly", 4),
    "AG-ENG-D15":   ("1.5L Diesel Engine Assembly", 4),
    "AG-TRANS-MT5": ("5-Speed Manual Gearbox", 4),
    "AG-COCKPIT":   ("Cockpit / IP Module", 3),
    "AG-AXLE-FR":   ("Front Axle & Suspension", 2),
    "AG-BRAKE-SYS": ("Brake System Kit", 3),
    "AG-SUSP-RR":   ("Rear Suspension Kit", 3),
    "AG-BODY-SHL":  ("Body-in-White Shell", 2),
    "AG-LIGHT-KIT": ("Lighting & Signal Kit", 3),
    "AG-CHASSIS-L": ("Ladder Chassis Frame", 4),
    "AG-ELEC-PWR":  ("Vehicle Electrical Kit", 3),
    "AG-PTRAIN-EV": ("EV Powertrain Module", 3),
    "AG-BATT-PK35": ("35 kWh Battery Pack", 3),
    "AG-MOTOR-EV":  ("EV Traction Motor Assembly", 3),
}

# matnr: (description, vendor, price INR, PLIFZ days, unit, scenario)
ROHS = {
    "RM-CAST-BLK":  ("Engine Block Casting", "V001", 8200, 7, "ST", "leadtime"),
    "RM-CAST-HEAD": ("Cylinder Head Casting", "V001", 5400, 7, "ST", "leadtime"),
    "RM-FORG-CRANK":("Crankshaft Forging", "V005", 6100, 7, "ST", "leadtime"),
    "RM-SENS-O2":   ("O2 / Lambda Sensor", "V004", 1450, 7, "ST", "leadtime"),
    "RM-PISTON-D":  ("Piston & Ring Kit", "V001", 2100, 10, "ST", "normal"),
    "RM-ECU-ENG":   ("Engine Management ECU", "V002", 9800, 21, "ST", "sto"),
    "RM-FASTNR-M10":("Chassis Fastener Kit M10", "V005", 260, 9, "ST", "stale_safety"),
    "RM-FILTER-OIL":("Oil Filter Element", "V002", 340, 8, "ST", "overstock"),
    "RM-DASH-MOLD": ("Dashboard Moulding Set", "V003", 3900, 10, "ST", "late_po"),
    "RM-TRIM-DOOR": ("Door Trim Panel Set", "V003", 2600, 10, "ST", "late_po"),
    "RM-BUMPER-FR": ("Bumper Fascia Set", "V003", 3100, 10, "ST", "late_po"),
    "RM-CLAMP-HOSE":("Coolant Hose Clamp Set", "V003", 18, 8, "ST", "overdue_plaf"),
    "RM-BELT-DRV":  ("Accessory Drive Belt", "V003", 55, 8, "ST", "overdue_plaf"),
    "RM-SEAT-FAB":  ("Seat Set, Fabric 5-seat", "V007", 11800, 12, "ST", "quality_hold"),
    "RM-CELL-LFP":  ("LFP Cell Module Set 35kWh", "V004", 46000, 21, "ST", "moq"),
    "RM-TYRE-R16":  ("Radial Tyre 215/75 R16", "V007", 5200, 9, "ST", "dual_source"),
    "RM-CNG-KIT":   ("CNG Retrofit Kit", "V002", 21500, 14, "ST", "demand_drop"),
    "RM-BOLT-M8":   ("Std Bolt Kit M8", "V005", 95, 7, "ST", "normal"),
    "RM-ALTNR-12V": ("Alternator 12V 90A", "V004", 4300, 12, "ST", "normal"),
    "RM-INFO-DISP": ("Infotainment Display 9in", "V004", 7600, 14, "ST", "slip"),
    "RM-ECU-BODY":  ("Body Control ECU", "V004", 3900, 14, "ST", "normal"),
    "RM-LAMP-LED":  ("LED Headlamp Unit", "V004", 2900, 12, "ST", "slip"),
    "RM-BRG-WHL":   ("Wheel Hub Bearing", "V005", 1350, 9, "ST", "slip"),
    "RM-BADGE-CHR": ("Chrome Badge & Decal Set", "V003", 450, 10, "ST", "normal"),
    "RM-CHRGR-OBC": ("On-board Charger 7.2kW", "V004", 18500, 14, "ST", "normal"),
    "RM-INV-DCDC":  ("DC-DC Converter 3kW", "V004", 9200, 14, "ST", "normal"),
    "RM-COOL-EVPK": ("Battery Coolant Loop Kit", "V004", 2400, 10, "ST", "normal"),
    "RM-WSHIELD":   ("Windshield, Laminated", "V003", 2800, 9, "ST", "normal"),
}

# Inactive SKUs left over from discontinued variants: stocked, priced, but in
# no current BOM — zero planned movement. matnr: (description, vendor,
# price INR, unit, stock on hand, last goods-receipt offset in days)
DEAD_STOCK = {
    "RM-HALOGEN-H4": ("Halogen Headlamp 12V H4", "V004", 380, "ST", 4200, -228),
    "RM-CD-HEAD":    ("CD/Radio Head Unit 1-DIN", "V004", 5200, "ST", 640, -197),
    "RM-CLUTCH-CBL": ("Clutch Cable, BS4 LCV", "V003", 310, "ST", 900, -152),
    "RM-CHROME-GRL": ("Chrome Grille, Facelift-1", "V003", 1450, "ST", 380, -34),
}

BOMS: dict[str, list[tuple[str, float]]] = {
    # ---- vehicles <- aggregates + direct-fit components ----
    "VH-SUV-TRX":  [("AG-ENG-D20", 1), ("AG-TRANS-MT5", 1), ("AG-BODY-SHL", 1),
                    ("RM-TYRE-R16", 5), ("RM-SEAT-FAB", 1)],
    "VH-SUV-TRXL": [("AG-ENG-D20", 1), ("AG-TRANS-MT5", 1), ("AG-SUSP-RR", 1),
                    ("RM-TYRE-R16", 5), ("RM-SEAT-FAB", 1.4)],
    "VH-SUV-RGE":  [("AG-ENG-D15", 1), ("AG-BODY-SHL", 1), ("AG-AXLE-FR", 1),
                    ("RM-TYRE-R16", 5), ("RM-SEAT-FAB", 1)],
    "VH-PIK-D12":  [("AG-ENG-D15", 1), ("AG-CHASSIS-L", 1), ("RM-TYRE-R16", 5),
                    ("RM-TRIM-DOOR", 1), ("RM-WSHIELD", 1)],
    "VH-PIK-D9":   [("AG-ENG-D15", 1), ("AG-CHASSIS-L", 1), ("AG-LIGHT-KIT", 1),
                    ("RM-TYRE-R16", 5)],
    "VH-LCV-C7":   [("AG-ENG-D20", 1), ("AG-CHASSIS-L", 1), ("AG-BRAKE-SYS", 1),
                    ("RM-TYRE-R16", 7), ("RM-CNG-KIT", 0.3)],
    "VH-LCV-C4":   [("AG-ENG-D15", 1), ("AG-CHASSIS-L", 1), ("AG-BRAKE-SYS", 1),
                    ("RM-TYRE-R16", 5), ("RM-CNG-KIT", 0.4)],
    "VH-TRC-A57":  [("AG-ENG-D20", 1), ("AG-AXLE-FR", 1), ("AG-BRAKE-SYS", 1),
                    ("RM-TYRE-R16", 4), ("RM-SEAT-FAB", 0.5)],
    "VH-TRC-A42":  [("AG-ENG-D15", 1), ("AG-AXLE-FR", 1), ("AG-ELEC-PWR", 1),
                    ("RM-BRG-WHL", 4)],
    "VH-EV-VOLTZ": [("AG-PTRAIN-EV", 1), ("AG-BATT-PK35", 1), ("AG-COCKPIT", 1),
                    ("RM-BOLT-M8", 40)],
    "VH-EV-VOLTX": [("AG-PTRAIN-EV", 1), ("AG-BATT-PK35", 1.5), ("AG-COCKPIT", 1),
                    ("RM-TYRE-R16", 5), ("RM-CHRGR-OBC", 1)],
    "VH-EV-ZIPP":  [("AG-MOTOR-EV", 1), ("AG-BATT-PK35", 0.6), ("AG-LIGHT-KIT", 1),
                    ("RM-CHRGR-OBC", 1)],
    # ---- aggregates <- bought-in components ----
    "AG-ENG-D20":   [("RM-CAST-BLK", 1), ("RM-CAST-HEAD", 1), ("RM-FORG-CRANK", 1),
                     ("RM-PISTON-D", 4), ("RM-ECU-ENG", 1), ("RM-FILTER-OIL", 1)],
    "AG-ENG-D15":   [("RM-CAST-BLK", 1), ("RM-CAST-HEAD", 1), ("RM-FORG-CRANK", 1),
                     ("RM-PISTON-D", 3), ("RM-ECU-ENG", 1), ("RM-FILTER-OIL", 1)],
    "AG-TRANS-MT5": [("RM-CAST-BLK", 0.6), ("RM-BRG-WHL", 4), ("RM-BOLT-M8", 20)],
    "AG-COCKPIT":   [("RM-DASH-MOLD", 1), ("RM-INFO-DISP", 1), ("RM-ECU-BODY", 1),
                     ("RM-BADGE-CHR", 1)],
    "AG-AXLE-FR":   [("RM-BRG-WHL", 2), ("RM-FASTNR-M10", 1), ("RM-BOLT-M8", 12)],
    "AG-BRAKE-SYS": [("RM-FASTNR-M10", 1), ("RM-BOLT-M8", 16)],
    "AG-SUSP-RR":   [("RM-FASTNR-M10", 1), ("RM-BRG-WHL", 2), ("RM-CLAMP-HOSE", 2)],
    "AG-BODY-SHL":  [("RM-BUMPER-FR", 1), ("RM-WSHIELD", 1), ("RM-TRIM-DOOR", 1),
                     ("RM-BADGE-CHR", 1)],
    "AG-LIGHT-KIT": [("RM-LAMP-LED", 2), ("RM-BADGE-CHR", 1), ("RM-BOLT-M8", 8)],
    "AG-CHASSIS-L": [("RM-FASTNR-M10", 2), ("RM-BOLT-M8", 20)],
    "AG-ELEC-PWR":  [("RM-ALTNR-12V", 1), ("RM-ECU-BODY", 1), ("RM-SENS-O2", 1),
                     ("RM-BELT-DRV", 1)],
    "AG-PTRAIN-EV": [("RM-INV-DCDC", 1), ("RM-ECU-BODY", 1), ("RM-COOL-EVPK", 1)],
    "AG-BATT-PK35": [("RM-CELL-LFP", 1), ("RM-COOL-EVPK", 1), ("RM-BOLT-M8", 24)],
    "AG-MOTOR-EV":  [("RM-INV-DCDC", 1), ("RM-BRG-WHL", 2), ("RM-BOLT-M8", 12)],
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
    today = today or ANCHOR_TODAY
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
    # seeded surplus planned order on AG-BRAKE-SYS (chasing a stale safety stock)
    halb_orders["AG-BRAKE-SYS"].append({"kind": "PA", "start": 38, "finish": 42,
                                        "qty": 4 * halb_weekly["AG-BRAKE-SYS"],
                                        "surplus": True})
    # rush D20 engine lot already on the line (low opening engine stock) — its
    # reservations create the near-term ECU demand that makes the Chakan ECU
    # shortage line-critical
    halb_orders["AG-ENG-D20"].insert(0, {"kind": "FE", "start": 0, "finish": 4,
                                         "qty": round(1.4 * halb_weekly["AG-ENG-D20"])})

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
        eisbe = round(6 * w) if matnr == "AG-BRAKE-SYS" else 0
        marc(matnr, PLANT, BESKZ="E", DZEIT=dzeit, DISPO="002", EISBE=eisbe)
        stock = {"AG-BRAKE-SYS": round(4 * w),
                 "AG-ENG-D20": round(0.9 * w)}.get(matnr, round(2.4 * w))
        mard(matnr, PLANT, stock)
        mbew(matnr, PLANT, round(sum(
            (ROHS[c][2] if c in ROHS else 100) * q for c, q in BOMS[matnr]) * 1.25, 2),
            stock)

    # slow movers: far more cover on hand than the plan needs (> 60 days)
    SLOW_STOCK = {"RM-BADGE-CHR": 10.5, "RM-WSHIELD": 10.0}
    # sister-depot stock so shortages at Chakan can resolve as network
    # transfers instead of new purchases (feeds the Rebalance Agent)
    DEPOT_EXTRA = {"RM-LAMP-LED", "RM-BRG-WHL"}
    roh_stock: dict[str, float] = {}
    for matnr, (desc, lifnr, price, plifz, meins, scen) in ROHS.items():
        mara(matnr, "ROH", desc, meins)
        w = roh_weekly[matnr]
        eisbe = {"stale_safety": round(5 * w), "overstock": round(12 * w),
                 "normal": round(0.3 * w), "slip": round(0.3 * w),
                 "moq": round(0.4 * w),
                 "dual_source": round(0.3 * w)}.get(scen, 0)
        stock = SLOW_STOCK.get(matnr) or {
                 "late_po": 2.6, "leadtime": 2.4, "stale_safety": 2.6,
                 "overstock": 3.0, "sto": 0.4, "overdue_plaf": 3.4,
                 "quality_hold": 0.6, "moq": 2.2, "dual_source": 2.2,
                 "demand_drop": 3.0, "normal": 3.2, "slip": 3.2}[scen]
        stock = round(stock * w)
        roh_stock[matnr] = stock
        marc(matnr, PLANT, BESKZ="F", PLIFZ=plifz, DISPO="M01", EISBE=eisbe,
             BSTMI=500 if scen == "moq" else 0,
             BSTRF=100 if scen == "moq" else 1,
             KZKRI="X" if matnr in ("RM-ECU-ENG", "RM-ECU-BODY",
                                    "RM-SEAT-FAB", "RM-CELL-LFP") else "")
        if scen == "sto":
            mard(matnr, PLANT, stock, speme=1200)
            marc(matnr, PLANT2, BESKZ="F", PLIFZ=plifz, DISMM="ND", DISPO="M01")
            mard(matnr, PLANT2, round(6 * w))
            mbew(matnr, PLANT2, price, round(6 * w))
        elif matnr in DEPOT_EXTRA:
            mard(matnr, PLANT, stock)
            marc(matnr, PLANT2, BESKZ="F", PLIFZ=plifz, DISMM="ND", DISPO="M01")
            mard(matnr, PLANT2, round(6 * w))
            mbew(matnr, PLANT2, price, round(6 * w))
        elif scen == "quality_hold":
            # a GR lot failed incoming inspection and sits in blocked stock —
            # large enough to bridge the gap until the late PO lands
            mard(matnr, PLANT, stock, speme=round(4.6 * w))
        else:
            mard(matnr, PLANT, stock)
        mbew(matnr, PLANT, price, stock)

    # ---------------- dead / inactive SKUs ----------------
    # stocked but unused by any live BOM; one closed historical PO each so the
    # aging clock and the return-to-supplier path have a paper trail
    for matnr, (desc, lifnr, price, meins, stock, budat_off) in DEAD_STOCK.items():
        mara(matnr, "ROH", desc, meins)
        marc(matnr, PLANT, BESKZ="F", PLIFZ=14, DISPO="M01", EISBE=0)
        mard(matnr, PLANT, stock)
        mbew(matnr, PLANT, price, stock)
        ebeln = ids.next("ebeln_hist", 10)
        bedat_off = budat_off - 14
        db.insert(conn, "EKKO", {"EBELN": ebeln, "BUKRS": "1000", "BSTYP": "F",
                                 "BSART": "NB", "LIFNR": lifnr, "RESWK": "",
                                 "EKORG": "1000", "EKGRP": "001", "WAERS": "INR",
                                 "BEDAT": d(bedat_off), "AEDAT": d(bedat_off),
                                 "ERNAM": "MRP", "ZTERM": "N030", "STATU": "",
                                 "FRGKE": "R"})
        db.insert(conn, "EKPO", {"EBELN": ebeln, "EBELP": "00010",
                                 "MATNR": matnr, "WERKS": PLANT, "LGORT": LGORT,
                                 "MENGE": stock, "MEINS": meins, "NETPR": price,
                                 "PEINH": 1, "NETWR": round(stock * price, 2),
                                 "ELIKZ": "X", "LOEKZ": "", "PSTYP": "0",
                                 "KNTTP": "", "MATKL": "RO", "PLIFZ": 14})
        db.insert(conn, "EKET", {"EBELN": ebeln, "EBELP": "00010",
                                 "ETENR": "0001", "EINDT": d(budat_off),
                                 "SLFDT": d(budat_off), "MENGE": stock,
                                 "WEMNG": stock, "BANFN": "", "BNFPO": ""})
        db.insert(conn, "EKBE", {"EBELN": ebeln, "EBELP": "00010", "ZEKKN": "00",
                                 "VGABE": "1", "GJAHR": str(today.year),
                                 "BELNR": f"50000{ebeln[-4:]}", "BUZEI": "0001",
                                 "BEWTP": "E", "BWART": "101",
                                 "BUDAT": d(budat_off), "MENGE": stock,
                                 "DMBTR": round(stock * price, 2), "SHKZG": "S",
                                 "MATNR": matnr, "WERKS": PLANT})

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
                                 "BSTNK": f"PRG-2026-{vbeln[-4:]}", "AUDAT": d(-20),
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

    # a scrapped program increase (rejection reason 52) — the surplus CNG-kit
    # PO in the demand_drop scenario was bought for this planned CNG build
    # bump before head office cancelled it
    vbeln = ids.next("vbeln", 10)
    c_qty = FGS["VH-LCV-C4"][2] * 3
    c_netpr = FGS["VH-LCV-C4"][3]
    db.insert(conn, "VBAK", {"VBELN": vbeln, "ERDAT": d(-16), "AUART": "OR",
                             "VKORG": "1000", "VTWEG": "10", "SPART": "10",
                             "KUNNR": "C004", "NETWR": round(c_qty * c_netpr, 2),
                             "WAERK": "INR", "VDATU": d(34),
                             "BSTNK": f"PRG-CNG-{vbeln[-4:]}", "AUDAT": d(-16),
                             "ERNAM": "EDI"})
    db.insert(conn, "VBAP", {"VBELN": vbeln, "POSNR": "000010",
                             "MATNR": "VH-LCV-C4", "WERKS": PLANT,
                             "KWMENG": c_qty, "VRKME": "ST",
                             "NETWR": round(c_qty * c_netpr, 2), "WAERK": "INR",
                             "NETPR": c_netpr, "PSTYV": "TAN", "LGORT": LGORT,
                             "ABGRU": "52", "ARKTX": FGS["VH-LCV-C4"][0]})
    db.insert(conn, "VBEP", {"VBELN": vbeln, "POSNR": "000010", "ETENR": "0001",
                             "EDATU": d(34), "WMENG": c_qty, "BMENG": 0,
                             "MBDAT": d(32), "ETTYP": "CP", "LIFSP": "",
                             "WADAT": d(33)})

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
        elif scen == "slip":
            # vendor confirmed the JIT plan but the first delivery slipped a
            # few days, AND the vendor could not confirm the tail of the plan —
            # a near-term dip plus an uncovered quantity gap late in the
            # horizon. The gap is what starves build lines (line-impact story).
            SLIP_DAYS = {"RM-LAMP-LED": 5, "RM-BRG-WHL": 3, "RM-INFO-DISP": 7}
            lines = jit_lines(matnr, min_keep=round(0.3 * w) + 0.2 * w,
                              lot=round(2.5 * w))
            if lines:
                off0, q0 = lines[0]
                lines[0] = (off0 + SLIP_DAYS.get(matnr, 5), q0)
                drop = 2 if len(lines) > 3 else 1
                lines = lines[:-drop]
                make_po(matnr, lines, bedat_off=off0 - plifz)
                seeded[matnr] = {"scen": scen, "delay": SLIP_DAYS.get(matnr, 5),
                                 "unconfirmed_lines": drop}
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
        elif scen == "quality_hold":
            # replenishment PO lands far too late; the blocked lot could cover
            qty = math.ceil(total - roh_stock[matnr] + 0.5 * w)
            ebeln = make_po(matnr, [(32, qty)], bedat_off=32 - plifz)
            seeded[matnr] = {"scen": scen, "ebeln": ebeln, "need_off": depl,
                             "blocked": round(4.6 * w)}
        elif scen == "moq":
            # supply covers most of the horizon; the small remaining gap is
            # below the supplier's minimum order quantity (BSTMI/BSTRF)
            qty = math.ceil(0.85 * (total - roh_stock[matnr]))
            ebeln = make_po(matnr, [(max(3, (depl or 10) - 1), qty)],
                            bedat_off=max(3, (depl or 10) - 1) - plifz)
            seeded[matnr] = {"scen": scen, "ebeln": ebeln}
        elif scen == "dual_source":
            # same shape: mid-horizon gap the planner must fill — sourcing
            # history shows the primary vendor is unreliable, the alternate not
            qty = math.ceil(0.5 * (total - roh_stock[matnr]))
            ebeln = make_po(matnr, [(max(3, (depl or 10) - 1), qty)],
                            bedat_off=max(3, (depl or 10) - 1) - plifz)
            seeded[matnr] = {"scen": scen, "ebeln": ebeln,
                             "primary": lifnr, "alternate": "V006"}
        elif scen == "demand_drop":
            # normal JIT plan, plus a PO bought for an order the OEM cancelled
            lines = jit_lines(matnr, min_keep=0.5 * w, lot=round(w))
            make_po(matnr, lines, bedat_off=lines[0][0] - plifz if lines else 0)
            ebeln = make_po(matnr, [(34, math.ceil(3 * w))], bedat_off=20)
            seeded[matnr] = {"scen": scen, "surplus_ebeln": ebeln}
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

    # every purchased part keeps a next-cycle PO on the books, due just beyond
    # the 60-day MRP horizon — a visible supply pipeline for parts whose
    # near-term demand is already covered, without disturbing the plan
    for matnr, (desc, lifnr, price, plifz, meins, scen) in ROHS.items():
        has_open = db.one(conn, """SELECT 1 AS X FROM EKPO p
            JOIN EKET e ON e.EBELN=p.EBELN AND e.EBELP=p.EBELP
            WHERE p.MATNR=? AND IFNULL(p.ELIKZ,'')='' AND IFNULL(p.LOEKZ,'')=''
              AND (e.MENGE - IFNULL(e.WEMNG,0)) > 0""", (matnr,))
        if has_open:
            continue
        w = roh_weekly[matnr] or 10
        due = 63 + sum(ord(c) for c in matnr) % 12
        make_po(matnr, [(due, math.ceil(2.5 * w))], bedat_off=due - plifz)

    # ---------------- closed PO history + EKBE receipts ----------------
    # roughly monthly receipts over the past ~7 months; the dual_source
    # material alternates between an unreliable primary and a punctual alternate
    HIST_OFFSETS = (-215, -188, -161, -134, -107, -80, -52, -27)
    for matnr, (desc, lifnr, price, plifz, meins, scen) in ROHS.items():
        w = roh_weekly[matnr]
        for j, bedat_off in enumerate(HIST_OFFSETS):
            hist_lifnr = lifnr
            if scen == "leadtime":
                actual_lt = rng.randint(22, 26)
            elif scen == "dual_source":
                if j % 2 == 0:      # primary (V007): chronically late
                    actual_lt = plifz + rng.randint(8, 12)
                else:               # alternate (V006): on time
                    hist_lifnr = "V006"
                    actual_lt = plifz + rng.randint(-1, 1)
            else:
                actual_lt = plifz + rng.randint(-2, 2)
            qty = round(2.5 * w) or 10
            ebeln = ids.next("ebeln_hist", 10)
            budat_off = bedat_off + actual_lt
            db.insert(conn, "EKKO", {"EBELN": ebeln, "BUKRS": "1000", "BSTYP": "F",
                                     "BSART": "NB", "LIFNR": hist_lifnr, "RESWK": "",
                                     "EKORG": "1000", "EKGRP": "001", "WAERS": "INR",
                                     "BEDAT": d(bedat_off), "AEDAT": d(bedat_off),
                                     "ERNAM": "MRP", "ZTERM": "N030" if j % 2 else "N045",
                                     "STATU": "", "FRGKE": "R"})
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
            if scen == "quality_hold" and j >= len(HIST_OFFSETS) - 2:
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

    # ---------------- closed production-order history (plan adherence) ------
    # Five completed orders per in-house material over the past ~4 months.
    # Most lines finish on schedule; the body shop (AG-BODY-SHL) and the EV
    # battery line (AG-BATT-PK35) run chronically late — that gap is the
    # planned-vs-actual story for in-house supply.
    LATE_LINES = {"AG-BODY-SHL": (2, 4), "AG-BATT-PK35": (1, 3)}
    hist_orders = [(m, 3, FGS[m][2]) for m in FGS] + \
                  [(m, HALBS[m][1], halb_weekly[m]) for m in HALBS]
    for matnr, dzeit, weekly in hist_orders:
        for off in (-118, -90, -62, -34, -13):
            qty = round(weekly) or 10
            lo, hi = LATE_LINES.get(matnr, (-1, 1))
            slip = rng.randint(lo, hi)
            done = round(qty * (0.96 if rng.random() < 0.15 else 1.0))
            aufnr = ids.next("aufnr", 12)
            db.insert(conn, "AFKO", {"AUFNR": aufnr, "RSNUM": "",
                                     "GLTRP": d(off), "GSTRP": d(off - dzeit),
                                     "GLTRS": d(off), "GSTRS": d(off - dzeit),
                                     "GAMNG": qty, "GMEIN": "ST",
                                     "PLNBEZ": matnr, "DISPO": "001",
                                     "FEVOR": "001", "STLBEZ": matnr,
                                     "AUFPL": ""})
            db.insert(conn, "AFPO", {"AUFNR": aufnr, "POSNR": "0001",
                                     "MATNR": matnr, "PWERK": PLANT,
                                     "DWERK": PLANT, "PSMNG": qty,
                                     "WEMNG": done, "PSAMG": 0,
                                     "KDAUF": "", "KDPOS": "",
                                     "DGLTP": d(off), "LTRMI": d(off + slip),
                                     "DAUAT": "PP01", "ELIKZ": "X"})

    # ---------------- demo showcase: AG-BATT-PK35 ----------------
    # The battery pack exercises every workbench facet at once: EV vehicles
    # above it and cell modules below it in the BOM, built in-house on the
    # (chronically late) battery line, AND co-packed by Orion Mobility (V004)
    # under a capacity contract — with eight receipts of co-pack history, an
    # open PO mid-delivery, and shipments on the road. PLIFZ carries the
    # co-pack lead time so planned-vs-actual has a planning value to beat.
    DEMO = "AG-BATT-PK35"
    demo_price = 62000
    demo_plifz = 14
    demo_lifnr = "V004"
    conn.execute("UPDATE MARC SET PLIFZ=? WHERE MATNR=? AND WERKS=?",
                 (demo_plifz, DEMO, PLANT))
    dw = halb_weekly[DEMO]

    def demo_ekko(ebeln, bedat_off):
        db.insert(conn, "EKKO", {"EBELN": ebeln, "BUKRS": "1000", "BSTYP": "F",
                                 "BSART": "NB", "LIFNR": demo_lifnr, "RESWK": "",
                                 "EKORG": "1000", "EKGRP": "001", "WAERS": "INR",
                                 "BEDAT": d(bedat_off), "AEDAT": d(bedat_off),
                                 "ERNAM": "MRP", "ZTERM": "N030", "STATU": "",
                                 "FRGKE": "R"})

    def demo_ekpo(ebeln, qty, elikz):
        db.insert(conn, "EKPO", {"EBELN": ebeln, "EBELP": "00010", "MATNR": DEMO,
                                 "WERKS": PLANT, "LGORT": LGORT, "MENGE": qty,
                                 "MEINS": "ST", "NETPR": demo_price, "PEINH": 1,
                                 "NETWR": round(qty * demo_price, 2),
                                 "ELIKZ": elikz, "LOEKZ": "", "PSTYP": "0",
                                 "KNTTP": "", "MATKL": "HA", "PLIFZ": demo_plifz})

    # co-pack receipt history: on time in even months, slipping in odd ones
    for j, bedat_off in enumerate(HIST_OFFSETS):
        qty = round(0.8 * dw)
        actual_lt = demo_plifz + (1 + j % 4 if j % 2 else -1)
        ebeln = ids.next("ebeln_hist", 10)
        demo_ekko(ebeln, bedat_off)
        demo_ekpo(ebeln, qty, "X")
        db.insert(conn, "EKET", {"EBELN": ebeln, "EBELP": "00010", "ETENR": "0001",
                                 "EINDT": d(bedat_off + demo_plifz),
                                 "SLFDT": d(bedat_off + demo_plifz),
                                 "MENGE": qty, "WEMNG": qty, "BANFN": "", "BNFPO": ""})
        db.insert(conn, "EKBE", {"EBELN": ebeln, "EBELP": "00010", "ZEKKN": "00",
                                 "VGABE": "1", "GJAHR": str(today.year),
                                 "BELNR": f"51000{ebeln[-4:]}", "BUZEI": "0001",
                                 "BEWTP": "E", "BWART": "101",
                                 "BUDAT": d(bedat_off + actual_lt), "MENGE": qty,
                                 "DMBTR": round(qty * demo_price, 2), "SHKZG": "S",
                                 "MATNR": DEMO, "WERKS": PLANT})

    # open co-pack PO: first schedule line landed, one on the road, one booked
    demo_q = round(0.5 * dw)
    ebeln = ids.next("ebeln_open", 10)
    demo_ekko(ebeln, -16)
    demo_ekpo(ebeln, 3 * demo_q, "")
    for k, (off, wemng) in enumerate(((-2, demo_q), (9, 0), (26, 0)), start=1):
        db.insert(conn, "EKET", {"EBELN": ebeln, "EBELP": "00010",
                                 "ETENR": f"{k:04d}", "EINDT": d(off),
                                 "SLFDT": d(off), "MENGE": demo_q,
                                 "WEMNG": wemng, "BANFN": "", "BNFPO": ""})

    conn.execute("INSERT OR REPLACE INTO ZCONFIG VALUES ('seeded_scenarios', ?)",
                 (json.dumps(seeded),))
    conn.commit()

    # ---------------- initial MRP run -> MDKP/MDTB ----------------
    mrp_engine.run_mrp(conn, today=today)
    conn.commit()

    # ---------------- initial supply plan -> ZSPLAN ----------------
    # pre-generate the planner's recommendations so the Rebalance Agent has
    # transfers, liquidations and buy proposals on first load (imported here
    # to keep module load order simple)
    from . import supply_planner
    supply_planner.generate_plan(conn, today=today)
    conn.commit()

    # ---------------- initial risk-agent scan -> ZCAUSE/ZACTION ----------------
    # drain the scan generator so diagnosed causes, pegged revenue exposure and
    # proposed actions are on the board before anyone clicks "Run AI review"
    from . import agent as agent_mod
    for _ in agent_mod.scan(conn, today=today):
        pass
    conn.commit()

    # ---------------- initial supplier-desk scan -> ZSDCASE ----------------
    # PO drafts, delivery escalations, quality claims and vendor scorecards
    # detected up front so the Supplier Desk radar is populated on first load
    from . import supplier_desk
    supplier_desk.scan(conn, today=today)
    conn.commit()
    conn.close()


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
    print("dataset generated")
