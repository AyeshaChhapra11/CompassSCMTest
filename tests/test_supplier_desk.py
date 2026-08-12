"""Supplier Desk: outbound supplier actions with per-field confidence."""
import json

import pytest

from backend import db, supplier_desk, supply_planner


def scen_map(conn) -> dict:
    r = db.one(conn, "SELECT VALUE FROM ZCONFIG WHERE PARAM='seeded_scenarios'")
    return json.loads(r["VALUE"])


def by_scen(conn, name: str) -> str:
    return next(m for m, f in scen_map(conn).items() if f["scen"] == name)


def confirm_all(node):
    """Simulate the buyer confirming every low-confidence field in the UI."""
    if isinstance(node, dict):
        if node.get("confidence") == "review":
            node["confirmed"] = True
        for v in node.values():
            confirm_all(v)
    elif isinstance(node, list):
        for v in node:
            confirm_all(v)
    return node


def case_of(conn, ctype):
    return next(c for c in supplier_desk.state(conn)["cases"]
                if c["ctype"] == ctype)


# ---------------------------------------------------------------- dataset

def test_seeded_rejected_receipts(readonly_conn):
    matnr = by_scen(readonly_conn, "quality_hold")
    rows = db.rows(readonly_conn,
                   "SELECT * FROM EKBE WHERE MATNR=? AND BWART='122'", (matnr,))
    assert len(rows) == 2
    assert all(r["SHKZG"] == "H" and r["BEWTP"] == "Q" for r in rows)
    # returns must not pollute the OTD/lead-time stats (they filter BEWTP='E')
    stats = supply_planner.vendor_stats(readonly_conn, matnr)
    assert sum(s["n"] for s in stats.values()) == 8   # one per HIST_OFFSETS entry


# ---------------------------------------------------------------- detection

def test_scan_detects_all_four_types(fresh_conn):
    counts = supplier_desk.scan(fresh_conn)
    st = supplier_desk.state(fresh_conn)
    types = {c["ctype"] for c in st["cases"]}
    assert types == {"create_po", "escalation", "quality_claim", "scorecard"}
    assert counts["create_po"] >= 1 and counts["escalation"] >= 1


def test_po_case_marks_moq_qty_for_review(fresh_conn):
    supplier_desk.scan(fresh_conn)
    moq_mat = by_scen(fresh_conn, "moq")
    case = next(c for c in supplier_desk.state(fresh_conn)["cases"]
                if c["ctype"] == "create_po" and moq_mat in c["materials"])
    line = next(l for l in case["draft"]["lines"] if l["matnr"] == moq_mat)
    assert line["qty"]["confidence"] == "review"
    assert "minimum" in line["qty"]["note"].lower()


def test_escalation_case_has_past_due_and_review_dates(fresh_conn):
    supplier_desk.scan(fresh_conn)
    esc = [c for c in supplier_desk.state(fresh_conn)["cases"]
           if c["ctype"] == "escalation"]
    assert esc
    case = esc[0]
    assert case["evidence"]["past_due"]
    assert all(l["days_late"] > 0 for l in case["evidence"]["past_due"])
    assert all(d["new_date"]["confidence"] == "review"
               for d in case["draft"]["requested_dates"])


def test_quality_claim_references_returns(fresh_conn):
    supplier_desk.scan(fresh_conn)
    matnr = by_scen(fresh_conn, "quality_hold")
    case = next(c for c in supplier_desk.state(fresh_conn)["cases"]
                if c["ctype"] == "quality_claim" and matnr in c["materials"])
    assert len(case["evidence"]["returns"]) == 2
    assert case["evidence"]["blocked_qty"] > 0
    assert case["draft"]["claim_amount"]["confidence"] == "review"


def test_scorecard_metrics_and_subjective_review(fresh_conn):
    supplier_desk.scan(fresh_conn)
    cards = [c for c in supplier_desk.state(fresh_conn)["cases"]
             if c["ctype"] == "scorecard"]
    assert 1 <= len(cards) <= supplier_desk.SCORECARD_TOP_N
    card = cards[0]
    assert 0.0 <= card["evidence"]["otd"] <= 1.0
    assert card["evidence"]["ppm"] >= 0
    assert card["draft"]["responsiveness"]["confidence"] == "review"
    assert card["draft"]["collaboration"]["confidence"] == "review"


# ---------------------------------------------------------------- decisions

def test_approve_blocked_while_review_fields_unconfirmed(fresh_conn):
    supplier_desk.scan(fresh_conn)
    case = case_of(fresh_conn, "scorecard")
    with pytest.raises(ValueError, match="review"):
        supplier_desk.approve(fresh_conn, case["case_id"], "Buyer", case["draft"])


def test_approve_create_po_creates_documents_and_undo_restores(fresh_conn):
    supplier_desk.scan(fresh_conn)
    case = case_of(fresh_conn, "create_po")
    result = supplier_desk.approve(fresh_conn, case["case_id"], "Buyer",
                                   confirm_all(case["draft"]))
    assert result["docs"]
    ebeln = result["docs"][0].split()[-1]
    assert db.one(fresh_conn, "SELECT * FROM EKKO WHERE EBELN=?", (ebeln,))
    after = next(c for c in supplier_desk.state(fresh_conn)["outbox"]
                 if c["case_id"] == case["case_id"])
    assert after["status"] == "approved" and after["verified"]
    supplier_desk.undo(fresh_conn, case["case_id"], "Buyer")
    assert not db.one(fresh_conn, "SELECT * FROM EKKO WHERE EBELN=?", (ebeln,))


def test_approve_escalation_renders_document_into_outbox(fresh_conn):
    supplier_desk.scan(fresh_conn)
    case = case_of(fresh_conn, "escalation")
    result = supplier_desk.approve(fresh_conn, case["case_id"], "Buyer",
                                   confirm_all(case["draft"]))
    assert result["doc"].startswith("OB-")
    sent = next(c for c in supplier_desk.state(fresh_conn)["outbox"]
                if c["case_id"] == case["case_id"])
    assert "past-due" in sent["draft"]["rendered"].lower()
    events = db.rows(fresh_conn, "SELECT * FROM ZLOG WHERE EVENT='dispatch'")
    assert any(case["case_id"] in (e["ACTION_ID"] or "") for e in events)


def test_reject_requires_reason_and_scan_preserves_decisions(fresh_conn):
    supplier_desk.scan(fresh_conn)
    esc = case_of(fresh_conn, "escalation")
    with pytest.raises(ValueError):
        supplier_desk.reject(fresh_conn, esc["case_id"], "Buyer", "  ")
    supplier_desk.reject(fresh_conn, esc["case_id"], "Buyer", "handled by phone")
    sc = case_of(fresh_conn, "scorecard")
    supplier_desk.approve(fresh_conn, sc["case_id"], "Buyer",
                          confirm_all(sc["draft"]))
    supplier_desk.scan(fresh_conn)
    st = supplier_desk.state(fresh_conn)
    assert any(c["case_id"] == esc["case_id"] for c in st["history"])
    assert any(c["case_id"] == sc["case_id"] for c in st["outbox"])


def test_undo_limited_to_po_cases(fresh_conn):
    supplier_desk.scan(fresh_conn)
    case = case_of(fresh_conn, "scorecard")
    supplier_desk.approve(fresh_conn, case["case_id"], "Buyer",
                          confirm_all(case["draft"]))
    with pytest.raises(ValueError):
        supplier_desk.undo(fresh_conn, case["case_id"], "Buyer")
