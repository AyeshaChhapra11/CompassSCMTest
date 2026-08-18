"""AI intelligence layer: risk simulation, safety optimizer, what-if engine."""
import json

from backend import agent, db, inventory_ai, mrp_engine
from backend.server import _inventory


def test_stockout_risk_is_deterministic_and_bounded(readonly_conn):
    a = inventory_ai.stockout_risk(readonly_conn)
    b = inventory_ai.stockout_risk(readonly_conn)
    assert a == b, "same dataset must produce identical risk numbers"
    assert a["rows"], "materials with demand must be scored"
    for row in a["rows"]:
        assert 0 <= row["p_stockout"] <= 100
        assert row["band"] in ("severe", "high", "watch", "resilient")
        assert row["confidence"] in ("HIGH", "MEDIUM", "LOW")
        assert row["drivers"]
        if row["runout_p10"] and row["runout_p90"]:
            assert row["runout_p10"] <= row["runout_p90"]


def test_stockout_risk_flags_known_critical_materials(fresh_conn):
    anchor = inventory_ai._as_of(fresh_conn)
    mrp_engine.run_mrp(fresh_conn, today=anchor)
    inv = _inventory(fresh_conn)
    risk = inventory_ai.stockout_risk(fresh_conn, inv["rows"])
    by = {r["matnr"]: r for r in risk["rows"]}
    critical = [r for r in inv["rows"] if r["status"] == "critical" and r["matnr"] in by]
    healthy = [r for r in inv["rows"] if r["status"] == "healthy" and r["matnr"] in by]
    assert critical, "the seeded dataset always contains critical materials"
    avg_crit = sum(by[r["matnr"]]["p_stockout"] for r in critical) / len(critical)
    avg_ok = sum(by[r["matnr"]]["p_stockout"] for r in healthy) / max(1, len(healthy))
    assert avg_crit > avg_ok, "deterministically-short materials must score riskier"
    assert avg_crit >= 50, "a projected shortage should survive the simulation"


def test_safety_recommendations_math_and_shape(fresh_conn):
    anchor = inventory_ai._as_of(fresh_conn)
    mrp_engine.run_mrp(fresh_conn, today=anchor)
    inv = _inventory(fresh_conn)
    recs = inventory_ai.safety_recommendations(fresh_conn, inv["rows"])
    assert recs["rows"], "purchased materials with demand must get a recommendation"
    for row in recs["rows"]:
        assert row["recommended"] >= 0
        assert row["delta"] == row["recommended"] - row["current"]
        assert row["verdict"] in ("well_set", "release_cash", "close_gap", "no_buffer")
        assert row["service_level"] in ("99%", "95%", "90%")
        # cash released is positive exactly when the buffer shrinks
        if row["verdict"] == "release_cash":
            assert row["cash_impact"] > 0
        if row["verdict"] in ("close_gap", "no_buffer"):
            assert row["cash_impact"] < 0
    s = recs["summary"]
    assert s["cash_releasable"] >= 0 and s["gap_investment"] >= 0


def test_queue_safety_action_creates_governed_pending_action(fresh_conn):
    anchor = inventory_ai._as_of(fresh_conn)
    mrp_engine.run_mrp(fresh_conn, today=anchor)
    inv = _inventory(fresh_conn)
    recs = inventory_ai.safety_recommendations(fresh_conn, inv["rows"])
    target = next(r for r in recs["rows"] if r["verdict"] != "well_set")
    out = inventory_ai.queue_safety_action(fresh_conn, target["matnr"],
                                           target["recommended"])
    a = db.one(fresh_conn, "SELECT * FROM ZACTION WHERE ACTION_ID=?",
               (out["action_id"],))
    assert a["STATUS"] == "pending_approval"
    assert a["ACTION_TYPE"] == "fix_safety_stock"
    ops = json.loads(a["PARAMS"])
    assert ops[0]["changes"]["EISBE"] == target["recommended"]
    # approving it must actually write the new EISBE (with undo image)
    agent.execute_action(fresh_conn, out["action_id"], "Master-data owner")
    marc = db.one(fresh_conn, "SELECT EISBE FROM MARC WHERE MATNR=? AND WERKS=?",
                  (target["matnr"], agent.PLANT))
    assert marc["EISBE"] == target["recommended"]


def _table_counts(conn):
    return {t: db.one(conn, f"SELECT COUNT(*) AS N FROM {t}")["N"]
            for t in ("EKET", "VBEP", "RESB", "MARC")}


def test_what_if_rolls_back_and_reports_deltas(fresh_conn):
    anchor = inventory_ai._as_of(fresh_conn)
    mrp_engine.run_mrp(fresh_conn, today=anchor)
    before = _table_counts(fresh_conn)
    eisbe_before = db.one(fresh_conn, "SELECT SUM(EISBE) AS S FROM MARC")["S"]
    out = inventory_ai.what_if(fresh_conn, slip_days=10, demand_pct=20,
                               safety_pct=-30)
    assert _table_counts(fresh_conn) == before
    assert db.one(fresh_conn, "SELECT SUM(EISBE) AS S FROM MARC")["S"] == eisbe_before
    base, scen = out["baseline"], out["scenario"]
    assert scen["critical"] >= base["critical"], \
        "slower suppliers plus higher demand can never reduce criticals"
    if base["first_line_stop_days"] is not None and scen["first_line_stop_days"] is not None:
        assert scen["first_line_stop_days"] <= base["first_line_stop_days"]
    for c in out["changes"]:
        assert c["before"] != c["after"] or c["before_day"] != c["after_day"]


def test_every_inventory_row_carries_an_ai_read(fresh_conn):
    anchor = inventory_ai._as_of(fresh_conn)
    mrp_engine.run_mrp(fresh_conn, today=anchor)
    inv = _inventory(fresh_conn)
    assert inv["rows"]
    for row in inv["rows"]:
        assert row["ai_read"] and isinstance(row["ai_read"], str)
        assert row["ai_why"], f"{row['matnr']} has no evidence behind its read"
        for fact in row["ai_why"]:
            assert fact["label"] and fact["value"]
    # a covered dip must tell the planner NOT to expedite
    covered = [r for r in inv["rows"] if r["status"] == "critical" and r["asn_covered"]]
    for row in covered:
        assert "Track the truck" in row["ai_read"]


def test_network_verdict_shape_and_determinism(fresh_conn):
    anchor = inventory_ai._as_of(fresh_conn)
    mrp_engine.run_mrp(fresh_conn, today=anchor)
    inv = _inventory(fresh_conn)
    risk = inventory_ai.stockout_risk(fresh_conn, inv["rows"])
    safety = inventory_ai.safety_recommendations(fresh_conn, inv["rows"])
    a = inventory_ai.network_verdict(fresh_conn, inv, risk, safety)
    b = inventory_ai.network_verdict(fresh_conn, inv, risk, safety)
    assert a == b
    assert 0 <= a["score"] <= 100
    assert a["grade"] in ("Resilient", "Stable", "Strained", "Under pressure")
    assert len(a["subscores"]) == 4
    for sub in a["subscores"]:
        assert 0 <= sub["score"] <= 100 and sub["note"]
    assert a["narrative"] and str(a["score"]) in a["narrative"]
    assert 1 <= len(a["actions"]) <= 3
    for act in a["actions"]:
        assert act["title"] and act["detail"] and act["route"]


def test_work_plan_sequences_the_board(fresh_conn):
    anchor = inventory_ai._as_of(fresh_conn)
    mrp_engine.run_mrp(fresh_conn, today=anchor)
    inv = _inventory(fresh_conn)
    risk = inventory_ai.stockout_risk(fresh_conn, inv["rows"])
    safety = inventory_ai.safety_recommendations(fresh_conn, inv["rows"])
    verdict = inventory_ai.network_verdict(fresh_conn, inv, risk, safety)
    plan = inventory_ai.work_plan(fresh_conn, inv, risk, safety, verdict)
    assert plan == inventory_ai.work_plan(fresh_conn, inv, risk, safety, verdict)
    assert plan["days"], "a board with 9 criticals must produce a plan"
    day_nums = [d["day"] for d in plan["days"]]
    assert day_nums == sorted(day_nums) and all(1 <= d <= 7 for d in day_nums)
    for d in plan["days"]:
        assert d["date"] and d["tasks"]
        assert d["outcome"].startswith("Done well")
        if d["day"] < 7:
            assert len(d["tasks"]) <= inventory_ai.MAX_TASKS_PER_DAY
        for t in d["tasks"]:
            assert t["title"] and t["detail"] and t["owner"] and t["route"]
            assert t["prio_label"] in ("P1", "P2", "P3")
            assert t["why"], f"task '{t['title']}' has no reasoning"
            assert t["due"] and len(t["due"]) == 8
    # scheduling is severity-first: day 1 leads with P1 work
    day1 = next(d for d in plan["days"] if d["day"] == 1)
    assert day1["tasks"][0]["prio_label"] == "P1"
    # every critical material appears somewhere in the plan
    crit = {r["matnr"] for r in inv["rows"] if r["status"] == "critical"}
    planned = {t["matnr"] for d in plan["days"] for t in d["tasks"] if t["matnr"]}
    assert crit <= planned
    # the loop always closes with the re-run
    assert any("Re-run the AI review" in t["title"]
               for d in plan["days"] for t in d["tasks"])


def test_focused_chat_answers_about_one_material(fresh_conn):
    from backend.server import _focus_answer, _metric_answer
    anchor = inventory_ai._as_of(fresh_conn)
    mrp_engine.run_mrp(fresh_conn, today=anchor)
    inv = _inventory(fresh_conn)
    row = next(r for r in inv["rows"] if r["status"] == "critical")
    # the focus intro always answers, grounded on the material
    intro = _focus_answer(fresh_conn, row["matnr"], "__focus__")
    assert row["name"] in intro["reply"] and intro["matnr"] == row["matnr"]
    # each intent lane answers about THIS material, not the network
    why = _focus_answer(fresh_conn, row["matnr"], "why is it flagged")
    assert row["name"] in why["reply"] and "evidence" in why["reply"].lower()
    risk = _focus_answer(fresh_conn, row["matnr"], "what is the line-stop risk")
    assert "simulated futures" in risk["reply"] or "no line-stop exposure" in risk["reply"]
    # unknown material falls through to the global router
    assert _focus_answer(fresh_conn, "NOPE-123", "why") is None
    # metric tiles answer from the knowledge map with live figures
    m = _metric_answer(fresh_conn, "Revenue blocked", "₹12.7 Cr", "what is this")
    assert "committed sales" in m["reply"]
    m2 = _metric_answer(fresh_conn, "High-risk materials", "9", "what is this")
    assert "simulated futures" in m2["reply"] or "Monte Carlo" in m2["reply"]


def test_multi_focus_compares_materials(fresh_conn):
    from backend.server import _multi_focus_answer
    anchor = inventory_ai._as_of(fresh_conn)
    mrp_engine.run_mrp(fresh_conn, today=anchor)
    inv = _inventory(fresh_conn)
    picks = [r["matnr"] for r in inv["rows"][:3]]
    names = [r["name"] for r in inv["rows"][:3]]
    intro = _multi_focus_answer(fresh_conn, picks, "__focus__")
    assert all(n in intro["reply"] for n in names), "overview must cover every selection"
    order = _multi_focus_answer(fresh_conn, picks, "which should i tackle first")
    assert "1." in order["reply"] and "2." in order["reply"]
    risk = _multi_focus_answer(fresh_conn, picks, "compare risk")
    assert risk["viz"]["items"] and len(risk["viz"]["items"]) == 3
    # one known + one unknown id degrades to the single-material answer
    single = _multi_focus_answer(fresh_conn, [picks[0], "NOPE-1"], "why")
    assert names[0] in single["reply"]


def test_single_material_risk_matches_board_scale(readonly_conn):
    a = inventory_ai.single_material_risk(readonly_conn, "RM-ECU-ENG")
    b = inventory_ai.single_material_risk(readonly_conn, "RM-ECU-ENG")
    assert a == b, "same seed, same answer"
    assert 0 <= a["p"] <= 100 and a["band"] in ("severe", "high", "watch", "resilient")
    assert a["drivers"] and a["confidence"] in ("HIGH", "MEDIUM", "LOW")


def test_what_if_neutral_scenario_changes_nothing(fresh_conn):
    anchor = inventory_ai._as_of(fresh_conn)
    mrp_engine.run_mrp(fresh_conn, today=anchor)
    out = inventory_ai.what_if(fresh_conn)
    assert out["baseline"] == out["scenario"]
    assert out["changes"] == []
