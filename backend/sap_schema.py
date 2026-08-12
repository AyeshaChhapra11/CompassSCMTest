"""DDL for the synthetic SAP MRP/PP tables.

Column sets follow the standard SAP field names for each table (the commonly used
subset — real tables carry hundreds of columns). Keys mirror the SAP primary keys.
Documented deviation: MDTB carries an explicit AUSNR (exception message number)
column; in real SAP the exception is derived via structure MDEZ/T458A.
"""
from __future__ import annotations

import sqlite3

TABLES: dict[str, str] = {
    # ---------------- Material master ----------------
    "MARA": """CREATE TABLE MARA (
        MATNR TEXT PRIMARY KEY,        -- material number
        MTART TEXT, MATKL TEXT, MBRSH TEXT, MEINS TEXT,
        BRGEW REAL, NTGEW REAL, GEWEI TEXT,
        ERSDA TEXT, LAEDA TEXT, MSTAE TEXT, PRDHA TEXT, SPART TEXT
    )""",
    "MAKT": """CREATE TABLE MAKT (
        MATNR TEXT, SPRAS TEXT, MAKTX TEXT,
        PRIMARY KEY (MATNR, SPRAS)
    )""",
    "MARC": """CREATE TABLE MARC (
        MATNR TEXT, WERKS TEXT,
        DISMM TEXT,                    -- MRP type (PD, VB, ND)
        DISPO TEXT,                    -- MRP controller
        DISLS TEXT,                    -- lot sizing procedure (EX, FX, WB)
        BSTMI REAL, BSTMA REAL, BSTFE REAL, BSTRF REAL,
        EISBE REAL,                    -- safety stock
        MINBE REAL,                    -- reorder point
        PLIFZ REAL,                    -- planned delivery time (days)
        WEBAZ REAL,                    -- GR processing time (days)
        DZEIT REAL,                    -- in-house production time (days)
        BESKZ TEXT,                    -- procurement type E/F/X
        SOBSL TEXT,                    -- special procurement key
        STRGR TEXT,                    -- planning strategy group
        MTVFP TEXT,                    -- availability check group
        FHORI TEXT,                    -- scheduling margin key
        LGRAD REAL,                    -- service level
        SBDKZ TEXT,                    -- individual/collective reqs
        KZKRI TEXT,                    -- critical part flag
        MMSTA TEXT, EKGRP TEXT, LGPRO TEXT, LGFSB TEXT,
        PRIMARY KEY (MATNR, WERKS)
    )""",
    "MARD": """CREATE TABLE MARD (
        MATNR TEXT, WERKS TEXT, LGORT TEXT,
        LABST REAL,                    -- unrestricted-use stock
        INSME REAL,                    -- in quality inspection
        SPEME REAL,                    -- blocked stock
        UMLME REAL,                    -- stock in transfer
        EINME REAL, RETME REAL, LFGJA TEXT, LFMON TEXT,
        PRIMARY KEY (MATNR, WERKS, LGORT)
    )""",
    "MBEW": """CREATE TABLE MBEW (
        MATNR TEXT, BWKEY TEXT,
        VPRSV TEXT,                    -- price control S/V
        VERPR REAL,                    -- moving average price
        STPRS REAL,                    -- standard price
        PEINH REAL,                    -- price unit
        BKLAS TEXT, LBKUM REAL, SALK3 REAL, WAERS TEXT,
        PRIMARY KEY (MATNR, BWKEY)
    )""",

    # ---------------- BOM ----------------
    "MAST": """CREATE TABLE MAST (
        MATNR TEXT, WERKS TEXT, STLAN TEXT, STLNR TEXT, STLAL TEXT,
        PRIMARY KEY (MATNR, WERKS, STLAN, STLNR, STLAL)
    )""",
    "STKO": """CREATE TABLE STKO (
        STLTY TEXT, STLNR TEXT, STLAL TEXT,
        BMENG REAL, BMEIN TEXT, STLST TEXT, DATUV TEXT, ANDAT TEXT,
        PRIMARY KEY (STLTY, STLNR, STLAL)
    )""",
    "STPO": """CREATE TABLE STPO (
        STLTY TEXT, STLNR TEXT, STLKN TEXT,
        POSNR TEXT, IDNRK TEXT,        -- component
        MENGE REAL, MEINS TEXT, POSTP TEXT, AUSCH REAL, DATUV TEXT,
        PRIMARY KEY (STLTY, STLNR, STLKN)
    )""",

    # ---------------- Planning / procurement ----------------
    "PLAF": """CREATE TABLE PLAF (
        PLNUM TEXT PRIMARY KEY,
        MATNR TEXT, PLWRK TEXT, PWWRK TEXT,
        GSMNG REAL,                    -- total order quantity
        TLMNG REAL, MEINS TEXT,
        PSTTR TEXT,                    -- order start date
        PEDTR TEXT,                    -- order finish date
        PERTR TEXT,                    -- opening date
        PAART TEXT,                    -- order type (LA, NB, KD)
        BESKZ TEXT, SOBES TEXT, DISPO TEXT,
        KDAUF TEXT, KDPOS TEXT,        -- pegged sales order (MTO)
        FLIEF TEXT, RSNUM TEXT, STLFX TEXT, KNTTP TEXT
    )""",
    "EBAN": """CREATE TABLE EBAN (
        BANFN TEXT, BNFPO TEXT,
        MATNR TEXT, WERKS TEXT, LGORT TEXT,
        MENGE REAL, MEINS TEXT,
        BADAT TEXT,                    -- requisition date
        LFDAT TEXT,                    -- delivery date
        FRGDT TEXT, EKGRP TEXT, FLIEF TEXT, DISPO TEXT,
        BSART TEXT, ESTKZ TEXT, STATU TEXT, LOEKZ TEXT,
        PSTYP TEXT, KNTTP TEXT, AFNAM TEXT, BEDNR TEXT, PREIS REAL,
        PRIMARY KEY (BANFN, BNFPO)
    )""",
    "EKKO": """CREATE TABLE EKKO (
        EBELN TEXT PRIMARY KEY,
        BUKRS TEXT, BSTYP TEXT, BSART TEXT,
        LIFNR TEXT, RESWK TEXT,        -- vendor / supplying plant (STO)
        EKORG TEXT, EKGRP TEXT, WAERS TEXT,
        BEDAT TEXT,                    -- document date
        AEDAT TEXT, ERNAM TEXT, ZTERM TEXT, STATU TEXT, FRGKE TEXT
    )""",
    "EKPO": """CREATE TABLE EKPO (
        EBELN TEXT, EBELP TEXT,
        MATNR TEXT, WERKS TEXT, LGORT TEXT,
        MENGE REAL, MEINS TEXT,
        NETPR REAL, PEINH REAL, NETWR REAL,
        ELIKZ TEXT,                    -- delivery completed
        LOEKZ TEXT, PSTYP TEXT, KNTTP TEXT, MATKL TEXT, PLIFZ REAL,
        PRIMARY KEY (EBELN, EBELP)
    )""",
    "EKET": """CREATE TABLE EKET (
        EBELN TEXT, EBELP TEXT, ETENR TEXT,
        EINDT TEXT,                    -- delivery date
        SLFDT TEXT, MENGE REAL,
        WEMNG REAL,                    -- quantity received
        BANFN TEXT, BNFPO TEXT,
        PRIMARY KEY (EBELN, EBELP, ETENR)
    )""",
    "EKBE": """CREATE TABLE EKBE (
        EBELN TEXT, EBELP TEXT, ZEKKN TEXT, VGABE TEXT,
        GJAHR TEXT, BELNR TEXT, BUZEI TEXT,
        BEWTP TEXT,                    -- E = goods receipt
        BWART TEXT,                    -- movement type (101)
        BUDAT TEXT,                    -- posting date
        MENGE REAL, DMBTR REAL, SHKZG TEXT, MATNR TEXT, WERKS TEXT,
        PRIMARY KEY (EBELN, EBELP, ZEKKN, VGABE, GJAHR, BELNR, BUZEI)
    )""",

    # ---------------- Production ----------------
    "AFKO": """CREATE TABLE AFKO (
        AUFNR TEXT PRIMARY KEY,
        RSNUM TEXT, GLTRP TEXT, GSTRP TEXT, GLTRS TEXT, GSTRS TEXT,
        GAMNG REAL, GMEIN TEXT,
        PLNBEZ TEXT,                   -- material
        DISPO TEXT, FEVOR TEXT, STLBEZ TEXT, AUFPL TEXT
    )""",
    "AFPO": """CREATE TABLE AFPO (
        AUFNR TEXT, POSNR TEXT,
        MATNR TEXT, PWERK TEXT, DWERK TEXT,
        PSMNG REAL,                    -- order quantity
        WEMNG REAL,                    -- delivered quantity
        PSAMG REAL,
        KDAUF TEXT, KDPOS TEXT,
        DGLTP TEXT,                    -- basic finish date
        LTRMI TEXT, DAUAT TEXT, ELIKZ TEXT,
        PRIMARY KEY (AUFNR, POSNR)
    )""",
    "RESB": """CREATE TABLE RESB (
        RSNUM TEXT, RSPOS TEXT,
        MATNR TEXT, WERKS TEXT, LGORT TEXT,
        BDMNG REAL,                    -- requirement quantity
        ENMNG REAL,                    -- withdrawn quantity
        BDTER TEXT,                    -- requirement date
        MEINS TEXT, SHKZG TEXT,
        AUFNR TEXT, PLNUM TEXT,
        BAUGR TEXT,                    -- assembly the component goes into
        XLOEK TEXT, KZEAR TEXT, POSNR TEXT, DUMPS TEXT,
        PRIMARY KEY (RSNUM, RSPOS)
    )""",

    # ---------------- Sales ----------------
    "VBAK": """CREATE TABLE VBAK (
        VBELN TEXT PRIMARY KEY,
        ERDAT TEXT, AUART TEXT, VKORG TEXT, VTWEG TEXT, SPART TEXT,
        KUNNR TEXT, NETWR REAL, WAERK TEXT, VDATU TEXT,
        BSTNK TEXT,                    -- customer PO number
        AUDAT TEXT, ERNAM TEXT
    )""",
    "VBAP": """CREATE TABLE VBAP (
        VBELN TEXT, POSNR TEXT,
        MATNR TEXT, WERKS TEXT,
        KWMENG REAL, VRKME TEXT,
        NETWR REAL, WAERK TEXT, NETPR REAL,
        PSTYV TEXT, LGORT TEXT, ABGRU TEXT, ARKTX TEXT,
        PRIMARY KEY (VBELN, POSNR)
    )""",
    "VBEP": """CREATE TABLE VBEP (
        VBELN TEXT, POSNR TEXT, ETENR TEXT,
        EDATU TEXT,                    -- schedule line (delivery) date
        WMENG REAL,                    -- ordered quantity
        BMENG REAL,                    -- confirmed quantity
        MBDAT TEXT,                    -- material availability date
        ETTYP TEXT, LIFSP TEXT, WADAT TEXT,
        PRIMARY KEY (VBELN, POSNR, ETENR)
    )""",

    # ---------------- Partners ----------------
    "KNA1": """CREATE TABLE KNA1 (
        KUNNR TEXT PRIMARY KEY, NAME1 TEXT, ORT01 TEXT, LAND1 TEXT, KTOKD TEXT
    )""",
    "LFA1": """CREATE TABLE LFA1 (
        LIFNR TEXT PRIMARY KEY, NAME1 TEXT, ORT01 TEXT, LAND1 TEXT, KTOKK TEXT
    )""",

    # ---------------- MRP list (MD04/MD05) ----------------
    "MDKP": """CREATE TABLE MDKP (
        DTART TEXT, MATNR TEXT, PLWRK TEXT,
        DTNUM TEXT PRIMARY KEY,
        DSDAT TEXT,                    -- MRP date
        DISPO TEXT, DISMM TEXT, BESKZ TEXT, MEINS TEXT,
        EISBE REAL, MDANZ INTEGER,     -- number of MRP elements
        BERW1 REAL, BERW2 REAL
    )""",
    "MDTB": """CREATE TABLE MDTB (
        DTNUM TEXT, DTPOS TEXT,
        DAT00 TEXT,                    -- element date
        DAT01 TEXT,                    -- rescheduling date (exceptions 10/15)
        DELKZ TEXT,                    -- MRP element type (WB/SH/VC/SB/BA/BE/PA/FE/U1)
        DELNR TEXT, DELPS TEXT, DELET TEXT,
        MNG01 REAL,                    -- quantity (+receipt / -issue)
        MNG02 REAL,                    -- available quantity after element
        PLUMI TEXT,                    -- +/-
        AUSKZ TEXT,                    -- exception exists flag
        AUSSL TEXT,                    -- exception group (MD06)
        AUSNR TEXT,                    -- exception number (simplified, see module doc)
        LIFNR TEXT, KUNNR TEXT, UMSKZ TEXT, PLAAB TEXT,
        PRIMARY KEY (DTNUM, DTPOS)
    )""",

    # ---------------- Reference texts ----------------
    "T458A": """CREATE TABLE T458A (
        AUSNR TEXT PRIMARY KEY, AUSSL TEXT, TEXT1 TEXT
    )""",

    # ---------------- Agent state (Z-tables) ----------------
    "ZCAUSE": """CREATE TABLE ZCAUSE (
        CAUSE_ID TEXT PRIMARY KEY,
        CAUSE_TYPE TEXT, CAUSE_KEY TEXT, TITLE TEXT,
        DIAGNOSIS TEXT, REASONING TEXT,
        MATERIALS TEXT, EXCEPTIONS TEXT, PEGGING TEXT,
        REVENUE_AT_RISK REAL, ORDERS_AFFECTED TEXT, OEMS_AFFECTED TEXT,
        STOPPAGE_RISK TEXT, DAYS_LATE REAL, IMPACT_SCORE REAL,
        STATUS TEXT, CREATED_AT TEXT, UPDATED_AT TEXT
    )""",
    "ZACTION": """CREATE TABLE ZACTION (
        ACTION_ID TEXT PRIMARY KEY,
        CAUSE_ID TEXT, ACTION_TYPE TEXT, BAPI TEXT,
        TITLE TEXT, TRADEOFFS TEXT, PARAMS TEXT,
        VALUE_INR REAL, RISK TEXT, AUTO_ELIGIBLE TEXT,
        STATUS TEXT,                  -- proposed|pending_approval|auto_executed|executed|rejected|undone
        REJECT_REASON TEXT, EDITED TEXT,
        BEFORE_IMAGE TEXT,
        VERIFIED TEXT,                -- ''|VERIFIED|FAILED
        VERIFY_NOTE TEXT,
        ACTOR TEXT, CREATED_AT TEXT, EXECUTED_AT TEXT, UPDATED_AT TEXT
    )""",
    "ZSPLAN": """CREATE TABLE ZSPLAN (
        REC_ID TEXT PRIMARY KEY,
        RTYPE TEXT,                   -- buy|transfer|reduce
        MATNR TEXT, MEINS TEXT,
        POLICY TEXT,                  -- abs_level|doc_dem (safety-stock policy used)
        TARGET_QTY REAL,              -- the stock target the plan protects
        LIFNR TEXT, FROM_WERKS TEXT,  -- sourcing: vendor or supplying plant
        QTY REAL, NEED_BY TEXT, ORDER_BY TEXT,
        LEADTIME_DAYS REAL, LEADTIME_NOTE TEXT,
        VALUE_INR REAL, RATIONALE TEXT,
        OPS TEXT,                     -- simulated BAPI ops to release
        STATUS TEXT,                  -- open|released|declined|undone
        DOC TEXT,                     -- created document number(s)
        BEFORE_IMAGE TEXT, VERIFIED TEXT, VERIFY_NOTE TEXT,
        REJECT_REASON TEXT, ACTOR TEXT,
        CREATED_AT TEXT, UPDATED_AT TEXT
    )""",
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
    "ZLOG": """CREATE TABLE ZLOG (
        LOG_ID INTEGER PRIMARY KEY AUTOINCREMENT,
        TS TEXT, ACTOR TEXT, EVENT TEXT, ACTION_ID TEXT, CAUSE_ID TEXT, DETAIL TEXT
    )""",
    "ZCONFIG": """CREATE TABLE ZCONFIG (
        PARAM TEXT PRIMARY KEY, VALUE TEXT
    )""",
}

# MD06 exception groups per T458A: 1..8
T458A_ROWS = [
    ("02", "1", "New, and opening date in the past"),
    ("05", "2", "Opening date in the past"),
    ("06", "2", "Start date in the past"),
    ("07", "2", "Finish date in the past"),
    ("10", "3", "Reschedule in (bring process forward)"),
    ("15", "3", "Reschedule out (postpone process)"),
    ("20", "3", "Cancel process"),
    ("25", "5", "Excess stock in individual segment"),
    ("26", "5", "Shortage in individual segment"),
    ("30", "4", "Plan process according to schedule"),
    ("40", "6", "Coverage not provided by master plan"),
    ("96", "7", "Stock fallen below safety stock level"),
]

DELKZ_TEXT = {
    "WB": "Plant stock", "SH": "Safety stock", "VC": "Sales order",
    "SB": "Dependent reservation", "BA": "Purchase requisition",
    "BE": "PO schedule line", "PA": "Planned order", "FE": "Production order",
    "U1": "Stock transport order",
}

DEFAULT_CONFIG = {
    # Automotive pilot policy: the agent recommends and verifies, but every ERP
    # write is owned by a named business role.  A cheap part can still stop a
    # vehicle line, so monetary value alone is never an execution authority.
    "governance_mode": "approval_only",
    "auto_execute_enabled": "false",
    "max_auto_value_inr": "50000",
    "auto_allowed_types": "convert_planned_to_pr",
    "planner_name": "Planner",
}


def create_all(conn: sqlite3.Connection) -> None:
    for name, ddl in TABLES.items():
        conn.execute(f"DROP TABLE IF EXISTS {name}")
        conn.execute(ddl)
    for ausnr, aussl, text in T458A_ROWS:
        conn.execute("INSERT INTO T458A VALUES (?,?,?)", (ausnr, aussl, text))
    for k, v in DEFAULT_CONFIG.items():
        conn.execute("INSERT INTO ZCONFIG VALUES (?,?)", (k, v))
    conn.commit()
