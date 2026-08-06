"""Agent diagnosis, grouping, impact ranking, HITL lifecycle, undo, thresholds."""
import json

from backend import agent, db


def run_scan(conn):
    events = list(agent.scan(conn))
    return events, agent.causes_state(conn), agent.queue_state(conn)


def cause_of(causes, ctype):
    return next(c for c in causes if c["ctype"] == ctype)


def test_scan_diagnoses_and_groups(fresh_conn):
    _events, causes, queue = run_scan(fresh_conn)
    late = cause_of(causes, "late_vendor_po")
    assert sorted(late["materials"]) == ["RM-GROMMET", "RM-RESIN-PA66", "RM-TAPE-PVC"]
    assert len({e["delnr"] for e in late["exceptions"]}) == 3  # 3 POs, one cause
    lead = cause_of(causes, "leadtime_mismatch")
    assert sorted(lead["materials"]) == ["RM-BRKT-STL", "RM-SENS-TEMP",
                                         "RM-WIRE-15", "RM-WIRE-25"]
    assert cause_of(causes, "stock_elsewhere")["materials"] == ["RM-CONN-24P"]


def test_impact_ranking_and_pegging(fresh_conn):
    _e, causes, _q = run_scan(fresh_conn)
    scores = [c["impact_score"] for c in causes]
    assert scores == sorted(scores, reverse=True)
    late = cause_of(causes, "late_vendor_po")
    assert late["revenue_at_risk"] > 1_000_000
    assert len(late["oems"]) >= 2
    assert late["pegging"]["hops"], "pegging chain should be recorded"
    sto = cause_of(causes, "stock_elsewhere")
    assert sto["stoppage_risk"] == "HIGH"
    assert sto["revenue_at_risk"] > 0


def test_auto_execute_within_threshold_and_verified(fresh_conn):
    _e, causes, queue = run_scan(fresh_conn)
    autos = db.rows(fresh_conn, "SELECT * FROM ZACTION WHERE STATUS='auto_executed'")
    assert {a["ACTION_TYPE"] for a in autos} == {"convert_planned_to_pr"}
    assert all(a["VERIFIED"] == "VERIFIED" for a in autos)
    assert all(a["VALUE_INR"] <= 50000 for a in autos)
    # conversions actually mutated the tables: PLAF gone, EBAN created
    for a in autos:
        op = json.loads(a["PARAMS"])[0]
        assert db.one(fresh_conn, "SELECT 1 AS X FROM PLAF WHERE PLNUM=?",
                      (op["plnum"],)) is None
        assert db.one(fresh_conn, "SELECT 1 AS X FROM EBAN WHERE BANFN=?",
                      (op["banfn"],)) is not None
    # everything above threshold / not allowed waits for a human
    assert {a["type"] for a in queue} >= {"expedite_po", "create_sto",
                                          "fix_leadtime", "fix_safety_stock"}


def test_approve_executes_verifies_and_logs(fresh_conn):
    _e, _c, queue = run_scan(fresh_conn)
    exp = next(a for a in queue if a["type"] == "expedite_po")
    v = agent.approve_action(fresh_conn, exp["action_id"], "Planner")
    assert v["verified"] is True
    a = db.one(fresh_conn, "SELECT * FROM ZACTION WHERE ACTION_ID=?",
               (exp["action_id"],))
    assert a["STATUS"] == "executed" and a["VERIFIED"] == "VERIFIED"
    events = [r["EVENT"] for r in db.rows(
        fresh_conn, "SELECT EVENT FROM ZLOG WHERE ACTION_ID=?", (exp["action_id"],))]
    assert {"approve", "execute", "verify"} <= set(events)


def test_approve_with_edited_quantities(fresh_conn):
    _e, _c, queue = run_scan(fresh_conn)
    sto = next(a for a in queue if a["type"] == "create_sto")
    ops = sto["ops"]
    ops[0]["qty"] = ops[0]["qty"] + 100
    agent.approve_action(fresh_conn, sto["action_id"], "Planner", edited_ops=ops)
    a = db.one(fresh_conn, "SELECT * FROM ZACTION WHERE ACTION_ID=?",
               (sto["action_id"],))
    assert a["EDITED"] == "X"
    created = json.loads(a["PARAMS"])[0]
    row = db.one(fresh_conn, "SELECT MENGE FROM EKPO WHERE EBELN=?",
                 (created["ebeln"],))
    assert row["MENGE"] == ops[0]["qty"]


def test_reject_requires_reason(fresh_conn):
    _e, _c, queue = run_scan(fresh_conn)
    aid = queue[0]["action_id"]
    try:
        agent.reject_action(fresh_conn, aid, "Planner", "   ")
        assert False, "empty reason must be rejected"
    except ValueError:
        pass
    agent.reject_action(fresh_conn, aid, "Planner", "vendor already confirmed air freight")
    a = db.one(fresh_conn, "SELECT * FROM ZACTION WHERE ACTION_ID=?", (aid,))
    assert a["STATUS"] == "rejected"
    assert "air freight" in a["REJECT_REASON"]


def test_undo_restores_before_image(fresh_conn):
    _e, _c, queue = run_scan(fresh_conn)
    fix = next(a for a in queue if a["type"] == "fix_safety_stock")
    m = fix["ops"][0]["matnr"]
    before = db.one(fresh_conn, "SELECT EISBE FROM MARC WHERE MATNR=? AND WERKS='1000'",
                    (m,))["EISBE"]
    agent.approve_action(fresh_conn, fix["action_id"], "Planner")
    changed = db.one(fresh_conn, "SELECT EISBE FROM MARC WHERE MATNR=? AND WERKS='1000'",
                     (m,))["EISBE"]
    assert changed != before
    agent.undo_action(fresh_conn, fix["action_id"], "Planner")
    restored = db.one(fresh_conn, "SELECT EISBE FROM MARC WHERE MATNR=? AND WERKS='1000'",
                      (m,))["EISBE"]
    assert restored == before
    a = db.one(fresh_conn, "SELECT STATUS FROM ZACTION WHERE ACTION_ID=?",
               (fix["action_id"],))
    assert a["STATUS"] == "undone"


def test_verification_reruns_mrp_on_mutated_tables(fresh_conn):
    """'Verified' must mean: the exception is gone from a fresh MRP run."""
    _e, causes, queue = run_scan(fresh_conn)
    late = cause_of(causes, "late_vendor_po")
    ebelns = {e["delnr"] for e in late["exceptions"]}
    pre = db.rows(fresh_conn, "SELECT DELNR FROM MDTB WHERE AUSNR='10'")
    assert ebelns <= {r["DELNR"] for r in pre}
    agent.approve_action(fresh_conn, late["action"]["action_id"], "Planner")
    post = {r["DELNR"] for r in
            db.rows(fresh_conn, "SELECT DELNR FROM MDTB WHERE AUSNR='10'")}
    assert not (ebelns & post), "exception 10 should be cleared after expedite"


def test_threshold_zero_stops_auto_execution(fresh_conn):
    fresh_conn.execute(
        "INSERT OR REPLACE INTO ZCONFIG VALUES ('max_auto_value_inr', '0')")
    fresh_conn.commit()
    _e, _c, _q = run_scan(fresh_conn)
    autos = db.rows(fresh_conn, "SELECT * FROM ZACTION WHERE STATUS='auto_executed'")
    assert autos == []
    pend = db.rows(fresh_conn, "SELECT * FROM ZACTION WHERE STATUS='pending_approval'")
    assert any(a["ACTION_TYPE"] == "convert_planned_to_pr" for a in pend)
