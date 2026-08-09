"""The supply planner: net requirements -> sourcing -> PO recommendations."""
from datetime import date

from backend import db, supply_planner


def test_generate_plan_covers_shortages_and_trims_excess(fresh_conn):
    summary = supply_planner.generate_plan(fresh_conn)
    st = supply_planner.state(fresh_conn)
    recs = st["recs"]
    assert recs, "the seeded dataset should always produce recommendations"
    assert summary["buy"] + summary["transfer"] > 0, "shortages must produce orders"
    for r in recs:
        assert r["status"] == "open"
        assert r["rtype"] in ("buy", "transfer", "reduce")
        assert r["qty"] > 0
        assert r["ops"], r["rec_id"]
        if r["rtype"] == "buy":
            assert r["order_by"] and r["need_by"]
            assert r["leadtime_days"] > 0
        if r["rtype"] == "transfer":
            assert r["from_werks"] and not r["lifnr"]
    # the STO-scenario material should be sourced as a transfer (stock at 1100)
    assert any(r["rtype"] == "transfer" and r["matnr"] == "RM-ECU-ENG"
               for r in recs)
    assert st["kpis"]["to_order"] > 0
    assert st["kpis"]["spend_pending"] > 0


def test_release_buy_rec_creates_po_and_verifies(fresh_conn):
    supply_planner.generate_plan(fresh_conn)
    # pick an order that is not already inside its lead time — those can land
    # after the need date and honestly verify as PARTIAL
    buy = next(r for r in supply_planner.state(fresh_conn)["recs"]
               if r["rtype"] == "buy" and r["lifnr"]
               and r["order_by"] > db.dats(date.today()))
    pos_before = db.one(fresh_conn, "SELECT COUNT(*) AS N FROM EKKO "
                                    "WHERE BSART='NB'")["N"]
    out = supply_planner.release_rec(fresh_conn, buy["rec_id"], "Buyer")
    assert out["docs"] and out["docs"][0].startswith("PO ")
    assert db.one(fresh_conn, "SELECT COUNT(*) AS N FROM EKKO "
                              "WHERE BSART='NB'")["N"] == pos_before + 1
    rec = next(r for r in supply_planner.state(fresh_conn)["recs"]
               if r["rec_id"] == buy["rec_id"])
    assert rec["status"] == "released"
    assert rec["verified"] == "VERIFIED", rec["verify_note"]
    # undo restores the tables
    supply_planner.undo_rec(fresh_conn, buy["rec_id"], "Buyer")
    assert db.one(fresh_conn, "SELECT COUNT(*) AS N FROM EKKO "
                              "WHERE BSART='NB'")["N"] == pos_before


def test_release_reduce_rec_keeps_target_safe(fresh_conn):
    supply_planner.generate_plan(fresh_conn)
    reduces = [r for r in supply_planner.state(fresh_conn)["recs"]
               if r["rtype"] == "reduce"]
    assert reduces, "the overstock scenario should yield a reduce recommendation"
    out = supply_planner.release_rec(fresh_conn, reduces[0]["rec_id"], "Buyer")
    assert out["verified"], out["note"]


def test_moq_and_lot_rounding_respected(fresh_conn):
    """moq scenario: the gap is below the supplier minimum, so the order is
    topped up to BSTMI and rounded to BSTRF."""
    supply_planner.generate_plan(fresh_conn)
    rec = next(r for r in supply_planner.state(fresh_conn)["recs"]
               if r["matnr"] == "RM-CELL-LFP" and r["rtype"] == "buy")
    assert rec["qty"] >= 500          # BSTMI
    assert rec["qty"] % 100 == 0      # BSTRF
    assert "minimum order" in rec["rationale"]


def test_dual_source_switches_to_reliable_vendor(fresh_conn):
    """dual_source scenario: history shows the recent vendor (V007) chronically
    late and the alternate (V006) punctual -> the planner switches."""
    supply_planner.generate_plan(fresh_conn)
    rec = next(r for r in supply_planner.state(fresh_conn)["recs"]
               if r["matnr"] == "RM-TYRE-R16" and r["rtype"] == "buy")
    assert rec["lifnr"] == "V006", rec
    assert "Switching supplier" in rec["leadtime_note"]


def test_demand_drop_surplus_gets_reduce_rec(fresh_conn):
    """demand_drop scenario: a PO bought for a cancelled OEM order is surplus."""
    supply_planner.generate_plan(fresh_conn)
    recs = supply_planner.state(fresh_conn)["recs"]
    assert any(r["matnr"] == "RM-CNG-KIT" and r["rtype"] == "reduce"
               for r in recs)


def test_decline_requires_reason(fresh_conn):
    supply_planner.generate_plan(fresh_conn)
    rec = supply_planner.state(fresh_conn)["recs"][0]
    try:
        supply_planner.decline_rec(fresh_conn, rec["rec_id"], "Buyer", "  ")
        assert False, "empty reason should be rejected"
    except ValueError:
        pass
    supply_planner.decline_rec(fresh_conn, rec["rec_id"], "Buyer",
                               "budget freeze this month")
    assert next(r for r in supply_planner.state(fresh_conn)["recs"]
                if r["rec_id"] == rec["rec_id"])["status"] == "declined"
