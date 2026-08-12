"""The inventory status board: per-material health computed from MDKP/MDTB."""
import json

from backend import agent, db, server, supply_planner


def test_inventory_board_shape_and_classification(fresh_conn):
    inv = server._inventory(fresh_conn)
    assert inv["total"] == len(inv["rows"]) > 0
    assert sum(inv["summary"].values()) == inv["total"]
    assert inv["total_value"] >= 0
    for r in inv["rows"]:
        assert r["status"] in server.INV_STATUSES
        assert r["stock"] >= 0 and r["demand"] >= 0 and r["incoming"] >= 0
        # classification priority: shortfall > safety dip > late supply > excess
        if "40" in r["excs"] or (r["min_projected"] is not None
                                 and r["min_projected"] < 0):
            assert r["status"] == "critical"
        elif "96" in r["excs"]:
            assert r["status"] == "below_safety"
    # board is sorted most-urgent first
    ranks = [server.INV_STATUSES.index(r["status"]) for r in inv["rows"]]
    assert ranks == sorted(ranks)
    # the seeded dataset always contains problems
    assert inv["summary"]["healthy"] < inv["total"]


def test_inventory_links_flagged_materials_to_causes(fresh_conn):
    for _ in agent.scan(fresh_conn):
        pass
    inv = server._inventory(fresh_conn)
    linked = [r for r in inv["rows"] if r["cause_id"]]
    assert linked, "materials the agent flagged should link to an open cause"
    for r in linked:
        assert r["cause_id"].startswith("RC")


def test_inventory_projection_and_risk_days(fresh_conn):
    inv = server._inventory(fresh_conn)
    for r in inv["rows"]:
        assert r["projection"], f"{r['matnr']} has no projection series"
        assert len(r["daily_7"]) == 7
        assert r["daily_7"][0]["d"] == inv["as_of"]
        assert r["daily_7"][-1]["d"] > r["daily_7"][0]["d"]
        assert set(r["horizon_totals"]) == {"7", "30", "60"}
        assert r["horizon_totals"]["7"]["incoming"] <= r["horizon_totals"]["60"]["incoming"]
        assert r["horizon_totals"]["7"]["demand"] <= r["horizon_totals"]["60"]["demand"]
        # a material that will run short must have a concrete risk date
        if r["status"] == "critical":
            assert r["risk_shortfall_days"] is not None
        # shortfall implies the buffer (if any) breaks no later than the stockout
        if r["risk_shortfall_days"] is not None and r["risk_buffer_days"] is not None:
            assert r["risk_buffer_days"] <= r["risk_shortfall_days"]


def test_inventory_line_impact_and_supplier_fields(fresh_conn):
    inv = server._inventory(fresh_conn)
    li = inv["line_impact"]
    for r in inv["rows"]:
        # supplier is flattened for the board from the lead-time record
        if r["lead_time"]:
            assert r["supplier"] == r["lead_time"]["supplier"]
        if r["line_stop_days"] is not None:
            # an uncovered demand always belongs to at least one build/sales line
            assert r["lines_affected"] >= 1
            assert r["line_stop_date"]
            assert r["stoppage"] in ("LOW", "MEDIUM", "HIGH")
        else:
            assert r["lines_affected"] == 0 and r["revenue_blocked"] == 0
    stopping = [r for r in inv["rows"] if r["line_stop_days"] is not None]
    assert stopping, "the seeded dataset always contains starving build lines"
    assert li["days_to_line_stop"] == min(r["line_stop_days"] for r in stopping)
    assert li["lines_affected"] >= max(r["lines_affected"] for r in stopping)
    # dedup across materials: network total never exceeds the per-material sum
    assert li["revenue_blocked"] <= sum(r["revenue_blocked"] for r in stopping) + 1e-6
    assert li["revenue_blocked"] > 0, "committed builds behind shortages carry revenue"


def test_inventory_today_summary_and_decisions_exist_before_agent_scan(fresh_conn):
    # the generated dataset ships pre-scanned for the demo; strip the agent's
    # findings to prove the board is useful without any scan having run
    fresh_conn.execute("DELETE FROM ZCAUSE")
    fresh_conn.execute("DELETE FROM ZACTION")
    fresh_conn.commit()
    inv = server._inventory(fresh_conn)
    today = inv["today"]
    assert today["total_parts"] == inv["total"]
    assert today["healthy_parts"] + today["attention_parts"] == inv["total"]
    assert today["stock_value"] == inv["total_value"]
    assert today["open_po_lines"] > 0
    assert today["open_pr_lines"] >= 0
    assert today["status"] in ("critical", "watch", "healthy")
    assert today["headline"] and today["summary"]
    assert inv["decisions"], "decision center must be useful before the deep scan runs"
    assert {d["decision_queue"] for d in inv["decisions"]} <= {
        "protect_production", "stabilize_inbound", "release_cash"}
    assert all(d["recommended_action"] and d["approver"] for d in inv["decisions"])
    kpis = server._kpis(fresh_conn, inv)
    assert kpis["p1_risks"] > 0, "MRP-derived P1 count must not be blank before a scan"
    assert kpis["earliest_shortage"] == min(
        d["risk_date"] for d in inv["decisions"]
        if d["status"] == "critical" and d["risk_date"])
    assert kpis["review_complete"] is False
    assert kpis["vehicle_units_at_risk"] == 0


def test_supplier_leadtime_visibility_uses_receipt_history(fresh_conn):
    inv = server._inventory(fresh_conn)
    lead = inv["lead_times"]
    assert lead["tracked"] > 0
    assert sum(lead["counts"].values()) == lead["tracked"]
    cast = next(r for r in lead["rows"] if r["matnr"] == "RM-CAST-BLK")
    assert cast["supplier"] == "Deccan Castings & Forge"
    assert cast["actual_days"] > cast["master_days"]
    assert cast["variance_days"] > 0
    assert cast["receipts"] >= 5
    assert cast["status"] == "at_risk"
    assert cast["issue_type"] in ("master_data_gap", "planning_and_delivery")
    assert "PLIFZ" in cast["recommendation"]


def test_leadtime_recommendation_does_not_repeat_fixed_master_data(fresh_conn):
    before = server._supplier_leadtime(fresh_conn, "RM-CAST-BLK")
    fresh_conn.execute("UPDATE MARC SET PLIFZ=? WHERE MATNR='RM-CAST-BLK' AND WERKS=?",
                       (before["actual_days"], agent.PLANT))
    fresh_conn.commit()
    after = server._supplier_leadtime(fresh_conn, "RM-CAST-BLK")
    assert after["issue_type"] == "delivery_reliability"
    assert "matches history" in after["recommendation"]
    assert "supplier recovery" in after["recommendation"]


def test_material_detail_traces_bom_to_models_and_ai_actions(fresh_conn):
    for _ in agent.scan(fresh_conn):
        pass
    supply_planner.generate_plan(fresh_conn)
    detail = server._md04(fresh_conn, "RM-CAST-BLK")
    assert detail["available_horizons"] == [7, 30, 60]
    models = {m["matnr"]: m for m in detail["used_in_models"]}
    assert "VH-SUV-TRX" in models and "VH-LCV-C7" in models
    assert models["VH-SUV-TRX"]["qty_per_vehicle"] > 0
    assert models["VH-SUV-TRX"]["via"], "indirect component usage must show assembly path"
    demands = [e for e in detail["elements"] if e["DELKZ"] in ("SB", "VC")]
    assert demands
    assert any(e["DEMAND_SOURCE"] and e["MODELS"] for e in demands)
    assert detail["lead_time"]["status"] == "at_risk"
    assert detail["recommendations"]
    assert all(r["priority"] in ("P1", "P2", "P3") for r in detail["recommendations"])
    assert any(r["owner"] == "Master-data owner" for r in detail["recommendations"])


def test_preview_simulates_fix_without_persisting(fresh_conn):
    for _ in agent.scan(fresh_conn):
        pass
    pend = db.rows(fresh_conn, "SELECT * FROM ZACTION WHERE STATUS='pending_approval' "
                               "ORDER BY ACTION_ID")
    assert pend
    eket_before = db.rows(fresh_conn, "SELECT * FROM EKET ORDER BY EBELN, EBELP, ETENR")
    marc_before = db.rows(fresh_conn, "SELECT * FROM MARC ORDER BY MATNR, WERKS")
    plaf_before = db.rows(fresh_conn, "SELECT * FROM PLAF ORDER BY PLNUM")
    for a in pend:
        p = server._preview(fresh_conn, a["ACTION_ID"])
        assert p["materials"], f"{a['ACTION_ID']} preview has no materials"
        for m in p["materials"]:
            assert m["before"] and m["after"]
        # a recommended fix should never make the plan worse
        assert p["exc_after"] <= p["exc_before"], a["ACTION_ID"]
    # the simulation rolled back: source tables and the action are untouched
    assert db.rows(fresh_conn, "SELECT * FROM EKET ORDER BY EBELN, EBELP, ETENR") == eket_before
    assert db.rows(fresh_conn, "SELECT * FROM MARC ORDER BY MATNR, WERKS") == marc_before
    assert db.rows(fresh_conn, "SELECT * FROM PLAF ORDER BY PLNUM") == plaf_before
    still = db.rows(fresh_conn, "SELECT * FROM ZACTION WHERE STATUS='pending_approval'")
    assert len(still) == len(pend)


def test_network_map_and_health_buckets(fresh_conn):
    for _ in agent.scan(fresh_conn):
        pass
    net = server._network(fresh_conn)
    assert net["plant"]["total"] > 0
    assert len(net["vendors"]) == 7 and len(net["customers"]) == 5
    assert net["warehouse"]["stock"], "Chakan should hold transferable stock"
    kripa = next(v for v in net["vendors"] if v["id"] == "V003")
    assert kripa["late_pos"] > 0, "the seeded late vendor should be flagged"
    assert all("lead_time" in v for v in net["vendors"])
    cast_vendor = next(v for v in net["vendors"] if v["id"] == "V001")
    assert cast_vendor["lead_time"]["actual_days"] > cast_vendor["lead_time"]["planned_days"]
    ids = {net["plant"]["id"], net["warehouse"]["id"]} \
        | {v["id"] for v in net["vendors"]} | {c["id"] for c in net["customers"]}
    for lane in net["lanes"]:
        assert lane["frm"] in ids and lane["to"] in ids
    for site in [net["plant"], net["warehouse"]] + net["vendors"] + net["customers"]:
        assert len(site["geo"]) == 2
    # health strip: every material gets one square per bucket, and a material
    # that will run short shows a red square somewhere
    inv = server._inventory(fresh_conn)
    for r in inv["rows"]:
        assert len(r["buckets"]) == len(server.BUCKET_SPEC)
        assert all(b["state"] in ("ok", "buffer", "short", "excess")
                   for b in r["buckets"])
        if r["status"] == "critical":
            assert any(b["state"] == "short" for b in r["buckets"])


def test_vehicle_model_exposure(fresh_conn):
    for _ in agent.scan(fresh_conn):
        pass
    models = server._models(fresh_conn)
    assert len(models) == 12, "every vehicle model appears"
    hit = [m for m in models if m["at_risk"] > 0]
    assert hit, "component shortages must trace to vehicle models"
    for m in hit:
        assert m["at_risk"] <= m["order_value"] + 1e-6
        assert m["causes"], f"{m['matnr']} at risk but no linked causes"
        assert 0 < m["risk_pct"] <= 100
    for m in models:
        assert m["weekly"] > 0 and m["customer"]


def test_kpis_deduplicate_vehicle_units_and_avoidable_supply(fresh_conn):
    for _ in agent.scan(fresh_conn):
        pass
    supply_planner.generate_plan(fresh_conn)
    causes = [c for c in agent.causes_state(fresh_conn)
              if c["status"] not in ("verified", "rejected")]
    distinct = {}
    for c in causes:
        for sale in c["pegging"].get("sales", []):
            key = (sale.get("vbeln"), sale.get("posnr"))
            distinct[key] = max(distinct.get(key, 0), sale.get("qty") or 0)
    kpis = server._kpis(fresh_conn)
    assert kpis["review_complete"] is True
    assert kpis["vehicle_units_at_risk"] == round(sum(distinct.values()), 1)
    assert kpis["vehicle_units_at_risk"] < sum(c["vehicle_units_at_risk"] for c in causes)

    by_material = {}
    for r in db.rows(fresh_conn, "SELECT MATNR, VALUE_INR FROM ZSPLAN "
                                "WHERE STATUS='open' AND RTYPE='reduce'"):
        by_material[r["MATNR"]] = max(by_material.get(r["MATNR"], 0), r["VALUE_INR"] or 0)
    for r in db.rows(fresh_conn, "SELECT PARAMS, VALUE_INR FROM ZACTION "
                                "WHERE STATUS='pending_approval' AND ACTION_TYPE='fix_safety_stock'"):
        mats = {op.get("matnr") for op in json.loads(r["PARAMS"] or "[]") if op.get("matnr")}
        for matnr in mats:
            by_material[matnr] = max(by_material.get(matnr, 0), (r["VALUE_INR"] or 0) / len(mats))
    assert kpis["avoidable_commitment"] == round(sum(by_material.values()), 2)
    assert kpis["avoidable_items"] == len(by_material)


def test_rescan_after_approval_does_not_collide(fresh_conn):
    """Regression: action ids restarting at A001 each scan collided with kept
    executed/rejected history and crashed the scan mid-stream."""
    for _ in agent.scan(fresh_conn):
        pass
    a = db.one(fresh_conn, "SELECT ACTION_ID FROM ZACTION "
                           "WHERE STATUS='pending_approval' ORDER BY ACTION_ID")
    full = db.one(fresh_conn, "SELECT ACTION_TYPE FROM ZACTION WHERE ACTION_ID=?",
                  (a["ACTION_ID"],))
    actor = ({"release_blocked": "Quality team",
              "fix_leadtime": "Master-data owner",
              "fix_safety_stock": "Master-data owner"}.get(full["ACTION_TYPE"],
                                                            "Material planner"))
    agent.approve_action(fresh_conn, a["ACTION_ID"], actor)
    events = list(agent.scan(fresh_conn))   # raised IntegrityError before the fix
    assert events[-1]["type"] == "done"
    ids = [r["ACTION_ID"] for r in db.rows(fresh_conn, "SELECT ACTION_ID FROM ZACTION")]
    assert len(ids) == len(set(ids))
    # cause ids are never reused, so a new cause can't inherit an old scan's
    # executed action, and every open cause links to its own current action
    hist = {r["CAUSE_ID"] for r in db.rows(
        fresh_conn, "SELECT DISTINCT CAUSE_ID FROM ZACTION "
                    "WHERE CAUSE_ID NOT IN (SELECT CAUSE_ID FROM ZCAUSE)")}
    for c in db.rows(fresh_conn, "SELECT CAUSE_ID FROM ZCAUSE"):
        assert c["CAUSE_ID"] not in hist
        pub = agent.public_cause(fresh_conn, c["CAUSE_ID"])
        if pub["action"]:
            assert pub["action"]["cause_id"] == c["CAUSE_ID"]
            assert pub["action"]["status"] in ("pending_approval", "proposed",
                                               "executed", "auto_executed")
