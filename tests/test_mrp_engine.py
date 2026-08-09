"""Dataset integrity + MRP engine exception generation."""
from backend import db, mrp_engine

KEY_TABLES = ["MARA", "MAKT", "MARC", "MARD", "MBEW", "MAST", "STKO", "STPO",
              "PLAF", "EKKO", "EKPO", "EKET", "EKBE", "AFKO", "AFPO", "RESB",
              "VBAK", "VBAP", "VBEP", "KNA1", "LFA1", "MDKP", "MDTB", "T458A"]


def _exceptions_by_material(conn):
    out = {}
    rows = db.rows(conn, """SELECT k.MATNR, t.AUSNR FROM MDTB t
                            JOIN MDKP k ON k.DTNUM = t.DTNUM WHERE t.AUSNR != ''""")
    for r in rows:
        out.setdefault(r["MATNR"], set()).add(r["AUSNR"])
    return out


def test_all_tables_populated(readonly_conn):
    for t in KEY_TABLES:
        n = readonly_conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        assert n > 0, f"{t} is empty"


def test_referential_integrity(readonly_conn):
    conn = readonly_conn
    assert db.rows(conn, """SELECT s.IDNRK FROM STPO s
        LEFT JOIN MARA m ON m.MATNR = s.IDNRK WHERE m.MATNR IS NULL""") == []
    assert db.rows(conn, """SELECT r.RSNUM FROM RESB r
        LEFT JOIN AFKO a ON a.AUFNR = r.AUFNR
        LEFT JOIN PLAF p ON p.PLNUM = r.PLNUM
        WHERE a.AUFNR IS NULL AND p.PLNUM IS NULL""") == []
    assert db.rows(conn, """SELECT e.EBELN FROM EKET e
        LEFT JOIN EKPO p ON p.EBELN = e.EBELN AND p.EBELP = e.EBELP
        WHERE p.EBELN IS NULL""") == []
    assert db.rows(conn, """SELECT v.VBELN FROM VBEP v
        LEFT JOIN VBAP p ON p.VBELN = v.VBELN AND p.POSNR = v.POSNR
        WHERE p.VBELN IS NULL""") == []
    assert db.rows(conn, """SELECT t.DTNUM FROM MDTB t
        LEFT JOIN MDKP k ON k.DTNUM = t.DTNUM WHERE k.DTNUM IS NULL""") == []


def test_marc_has_full_mrp_view(readonly_conn):
    row = db.one(readonly_conn, "SELECT * FROM MARC WHERE MATNR='RM-CAST-BLK'")
    for field in ("DISMM", "DISPO", "DISLS", "EISBE", "MINBE", "PLIFZ", "WEBAZ",
                  "BESKZ", "SOBSL", "STRGR", "MTVFP"):
        assert field in row


def test_seeded_root_causes_produce_expected_exceptions(readonly_conn):
    exc = _exceptions_by_material(readonly_conn)
    # RC1 late vendor POs (V003) -> reschedule in
    for m in ("RM-DASH-MOLD", "RM-TRIM-DOOR", "RM-BUMPER-FR"):
        assert "10" in exc.get(m, set()), f"{m} missing exception 10"
    # RC3 lead-time contradiction -> overdue PO
    for m in ("RM-CAST-BLK", "RM-CAST-HEAD", "RM-SENS-O2", "RM-FORG-CRANK"):
        assert "07" in exc.get(m, set()), f"{m} missing exception 07"
    # RC5 overdue planned orders
    for m in ("RM-CLAMP-HOSE", "RM-BELT-DRV"):
        assert exc.get(m, set()) & {"05", "06"}, f"{m} missing exception 05/06"
    # RC2 stale safety stocks -> phantom shortages / surplus
    assert "96" in exc.get("RM-FASTNR-M10", set())
    assert {"96", "20"} <= exc.get("RM-FILTER-OIL", set())
    assert {"96", "20"} <= exc.get("AG-BRAKE-SYS", set())
    # RC4 stock-elsewhere shortage
    assert "10" in exc.get("RM-ECU-ENG", set())


def test_clean_materials_have_no_exceptions(readonly_conn):
    exc = _exceptions_by_material(readonly_conn)
    for m in ("VH-SUV-TRX", "VH-EV-VOLTZ", "AG-ENG-D20", "RM-PISTON-D", "RM-BOLT-M8"):
        assert m not in exc, f"{m} unexpectedly has exceptions {exc.get(m)}"


def test_running_balance_is_consistent(readonly_conn):
    rows = db.rows(readonly_conn, """SELECT * FROM MDTB WHERE DTNUM =
        (SELECT DTNUM FROM MDKP WHERE MATNR='RM-TRIM-DOOR') ORDER BY DTPOS""")
    bal = 0.0
    for r in rows:
        bal += r["MNG01"]
        assert abs(bal - r["MNG02"]) < 0.01
    assert len(rows) > 3


def test_pegging_covers_demands_for_clean_material(readonly_conn):
    res = mrp_engine.run_material(readonly_conn, "RM-PISTON-D", "1000")
    assert res["demands"], "expected dependent demand"
    assert all(d["shortfall"] <= 1e-6 for d in res["demands"])


def test_reschedule_dates_present_on_exception_10(readonly_conn):
    rows = db.rows(readonly_conn,
                   "SELECT * FROM MDTB WHERE AUSNR='10' AND DAT01 != ''")
    assert rows, "exception 10 rows should carry a rescheduling date (DAT01)"
    for r in rows:
        assert r["DAT01"] < r["DAT00"], "reschedule-in target must be earlier"
