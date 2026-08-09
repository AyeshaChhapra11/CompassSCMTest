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
    assert sorted(late["materials"]) == ["RM-BUMPER-FR", "RM-DASH-MOLD", "RM-TRIM-DOOR"]
    assert len({e["delnr"] for e in late["exceptions"]}) == 3  # 3 POs, one cause
    lead = cause_of(causes, "leadtime_mismatch")
    assert sorted(lead["materials"]) == ["RM-CAST-BLK", "RM-CAST-HEAD",
                                         "RM-FORG-CRANK", "RM-SENS-O2"]
    assert cause_of(causes, "stock_elsewhere")["materials"] == ["RM-ECU-ENG"]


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


def test_approval_only_pilot_never_auto_executes(fresh_conn):
    _e, causes, queue = run_scan(fresh_conn)
    autos = db.rows(fresh_conn, "SELECT * FROM ZACTION WHERE STATUS='auto_executed'")
    assert autos == []
    assert agent.get_config(fresh_conn)["governance_mode"] == "approval_only"
    # Value is context, never execution authority: even the former low-value
    # planned-order conversions wait for a named material planner.
    assert {a["type"] for a in queue} >= {"expedite_po", "create_sto",
                                          "fix_leadtime", "fix_safety_stock",
                                          "convert_planned_to_pr"}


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
    agent.approve_action(fresh_conn, fix["action_id"], "Master-data owner")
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


def test_blocked_stock_diagnosed_and_release_verifies(fresh_conn):
    """quality_hold scenario: shortage while a lot sits in blocked stock ->
    the agent proposes releasing it (movement 343) instead of buying/moving."""
    _e, causes, queue = run_scan(fresh_conn)
    blocked = cause_of(causes, "blocked_stock")
    assert blocked["materials"] == ["RM-SEAT-FAB"]
    assert "quality hold" in blocked["title"]
    act = blocked["action"]
    assert act and act["type"] == "release_blocked"
    before = db.one(fresh_conn, "SELECT LABST, SPEME FROM MARD "
                                "WHERE MATNR='RM-SEAT-FAB' AND WERKS='1000'")
    try:
        agent.approve_action(fresh_conn, act["action_id"], "Planner")
        assert False, "quality stock cannot be released by a material planner"
    except ValueError as e:
        assert "Quality" in str(e)
    v = agent.approve_action(fresh_conn, act["action_id"], "Quality team")
    assert v["verified"] is True
    after = db.one(fresh_conn, "SELECT LABST, SPEME FROM MARD "
                               "WHERE MATNR='RM-SEAT-FAB' AND WERKS='1000'")
    qty = act["ops"][0]["qty"]
    assert after["LABST"] == before["LABST"] + qty
    assert after["SPEME"] == before["SPEME"] - qty
    # undo restores the stock split exactly
    agent.undo_action(fresh_conn, act["action_id"], "Planner")
    restored = db.one(fresh_conn, "SELECT LABST, SPEME FROM MARD "
                                  "WHERE MATNR='RM-SEAT-FAB' AND WERKS='1000'")
    assert restored["LABST"] == before["LABST"]
    assert restored["SPEME"] == before["SPEME"]


def test_threshold_zero_stops_auto_execution(fresh_conn):
    fresh_conn.execute(
        "INSERT OR REPLACE INTO ZCONFIG VALUES ('max_auto_value_inr', '0')")
    fresh_conn.commit()
    _e, _c, _q = run_scan(fresh_conn)
    autos = db.rows(fresh_conn, "SELECT * FROM ZACTION WHERE STATUS='auto_executed'")
    assert autos == []
    pend = db.rows(fresh_conn, "SELECT * FROM ZACTION WHERE STATUS='pending_approval'")
    assert any(a["ACTION_TYPE"] == "convert_planned_to_pr" for a in pend)


def test_causes_have_fixed_queue_priority_and_decision_evidence(fresh_conn):
    _e, causes, _q = run_scan(fresh_conn)
    assert {c["decision_queue"] for c in causes} <= {
        "protect_production", "stabilize_inbound", "release_cash"}
    assert {c["priority"] for c in causes} <= {"P1", "P2", "P3"}
    assert any(c["priority"] == "P1" for c in causes)
    assert any(c["decision_queue"] == "release_cash" for c in causes)
    for c in causes:
        assert c["confidence"] in ("HIGH", "MEDIUM", "LOW")
        assert c["data_as_of"]
        assert c["evidence"]
        if c["action"]:
            assert c["action"]["approval_required"] is True
            assert c["approver"] == c["action"]["approver"]
