"""FastAPI server: REST + SSE for the MRP exception agent, serves frontend/.

Run:  python -m backend.server   (or: uvicorn backend.server:app --reload)
"""
from __future__ import annotations

import json
import os
import time

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import agent, db, generate_dataset, mrp_engine
from .sap_schema import DELKZ_TEXT, TABLES

app = FastAPI(title="Compass MRP Exception Agent")

FRONTEND = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "frontend")
NARRATION_DELAY = 0.35   # seconds between streamed events, for the live feel


def conn_():
    if not os.path.exists(db.DB_PATH):
        generate_dataset.main()
    return db.get_conn()


# ---------------------------------------------------------------- state

@app.get("/api/bootstrap")
def bootstrap():
    conn = conn_()
    try:
        kpis = _kpis(conn)
        return {"causes": agent.causes_state(conn), "queue": agent.queue_state(conn),
                "log": agent.log_state(conn), "config": agent.get_config(conn),
                "kpis": kpis, "materials": _materials(conn),
                "dashboard": _dashboard(conn)}
    finally:
        conn.close()


@app.get("/api/dashboard")
def dashboard():
    conn = conn_()
    try:
        return _dashboard(conn)
    finally:
        conn.close()


def _dashboard(conn) -> dict:
    """Aggregates for the overview: risk ladder, exception mix, OEM exposure,
    pending spotlight, verification tallies."""
    exc_mix = db.rows(conn, """
        SELECT t.AUSNR, MAX(a.TEXT1) AS TEXT1, COUNT(*) AS N
        FROM MDTB t LEFT JOIN T458A a ON a.AUSNR = t.AUSNR
        WHERE t.AUSNR != '' GROUP BY t.AUSNR ORDER BY N DESC""")
    ladder, oem, stoppage = [], {}, {"HIGH": 0, "MEDIUM": 0, "LOW": 0}
    open_rev = 0.0
    for c in db.rows(conn, "SELECT * FROM ZCAUSE ORDER BY IMPACT_SCORE DESC"):
        is_open = c["STATUS"] not in ("verified", "rejected")
        ladder.append({
            "cause_id": c["CAUSE_ID"], "title": c["TITLE"], "ctype": c["CAUSE_TYPE"],
            "revenue": c["REVENUE_AT_RISK"] or 0, "score": c["IMPACT_SCORE"] or 0,
            "stoppage": c["STOPPAGE_RISK"] or "LOW", "status": c["STATUS"],
            "days_late": c["DAYS_LATE"] or 0, "open": is_open,
            "materials": json.loads(c["MATERIALS"] or "[]")})
        if is_open:
            stoppage[c["STOPPAGE_RISK"] or "LOW"] = \
                stoppage.get(c["STOPPAGE_RISK"] or "LOW", 0) + 1
            open_rev += c["REVENUE_AT_RISK"] or 0
            for s in json.loads(c["PEGGING"] or "{}").get("sales", []):
                if s.get("customer"):
                    oem[s["customer"]] = oem.get(s["customer"], 0) + (s.get("value") or 0)
    pending = [{"action_id": a["ACTION_ID"], "cause_id": a["CAUSE_ID"],
                "title": a["TITLE"], "type": a["ACTION_TYPE"], "bapi": a["BAPI"],
                "value": a["VALUE_INR"] or 0, "risk": a["RISK"]}
               for a in db.rows(conn, """SELECT * FROM ZACTION
                   WHERE STATUS='pending_approval' ORDER BY VALUE_INR DESC""")]
    verified = db.one(conn, "SELECT COUNT(*) AS N FROM ZACTION "
                            "WHERE VERIFIED='VERIFIED'")["N"]
    failed = db.one(conn, "SELECT COUNT(*) AS N FROM ZACTION "
                          "WHERE VERIFIED='FAILED'")["N"]
    return {"exc_mix": exc_mix, "ladder": ladder,
            "oem": sorted(({"customer": k, "value": round(v, 2)}
                           for k, v in oem.items()),
                          key=lambda x: -x["value"]),
            "stoppage": stoppage, "open_revenue": round(open_rev, 2),
            "pending": pending,
            "queue_value": round(sum(p["value"] for p in pending), 2),
            "verified": verified, "verify_failed": failed}


def _kpis(conn) -> dict:
    excs = db.one(conn, "SELECT COUNT(*) AS N FROM MDTB WHERE AUSNR != ''")["N"]
    mats = db.one(conn, "SELECT COUNT(DISTINCT k.MATNR) AS N FROM MDTB t "
                        "JOIN MDKP k ON k.DTNUM=t.DTNUM WHERE t.AUSNR != ''")["N"]
    rev = db.one(conn, "SELECT SUM(REVENUE_AT_RISK) AS S FROM ZCAUSE "
                       "WHERE STATUS NOT IN ('verified','rejected')")["S"] or 0
    pend = db.one(conn, "SELECT COUNT(*) AS N FROM ZACTION "
                        "WHERE STATUS='pending_approval'")["N"]
    autos = db.one(conn, "SELECT COUNT(*) AS N FROM ZACTION "
                         "WHERE STATUS='auto_executed'")["N"]
    return {"exceptions": excs, "materials": mats, "revenue_at_risk": rev,
            "pending": pend, "auto_executed": autos}


def _materials(conn) -> list[dict]:
    return db.rows(conn, """
        SELECT m.MATNR, k.MAKTX, m.MTART, c.WERKS, c.DISMM, c.DISPO, c.BESKZ,
               c.EISBE, c.PLIFZ, c.STRGR
        FROM MARA m JOIN MAKT k ON k.MATNR = m.MATNR
        JOIN MARC c ON c.MATNR = m.MATNR
        ORDER BY m.MTART DESC, m.MATNR""")


# ---------------------------------------------------------------- agent scan (SSE)

@app.post("/api/agent/scan")
@app.get("/api/agent/scan")
def scan_stream():
    def gen():
        conn = conn_()
        try:
            for ev in agent.scan(conn):
                yield f"data: {json.dumps(ev)}\n\n"
                if ev["type"] in ("narration", "status", "card"):
                    time.sleep(NARRATION_DELAY)
                if ev["type"] == "reasoning":
                    pass  # frontend types it out client-side
            yield f"data: {json.dumps({'type': 'kpi', 'kpis': _kpis(conn)})}\n\n"
        finally:
            conn.close()
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------- actions

class ApproveBody(BaseModel):
    actor: str = "Planner"
    edited_ops: list | None = None


class RejectBody(BaseModel):
    actor: str = "Planner"
    reason: str


@app.post("/api/actions/{action_id}/approve")
def approve(action_id: str, body: ApproveBody):
    conn = conn_()
    try:
        v = agent.approve_action(conn, action_id, body.actor, body.edited_ops)
        return {"ok": True, "verify": v, "cause": _cause_of_action(conn, action_id),
                "queue": agent.queue_state(conn), "kpis": _kpis(conn),
                "log": agent.log_state(conn)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


@app.post("/api/actions/{action_id}/reject")
def reject(action_id: str, body: RejectBody):
    conn = conn_()
    try:
        agent.reject_action(conn, action_id, body.actor, body.reason)
        return {"ok": True, "cause": _cause_of_action(conn, action_id),
                "queue": agent.queue_state(conn), "kpis": _kpis(conn),
                "log": agent.log_state(conn)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


@app.post("/api/actions/{action_id}/undo")
def undo(action_id: str, body: ApproveBody):
    conn = conn_()
    try:
        agent.undo_action(conn, action_id, body.actor)
        return {"ok": True, "cause": _cause_of_action(conn, action_id),
                "queue": agent.queue_state(conn), "kpis": _kpis(conn),
                "log": agent.log_state(conn)}
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


def _cause_of_action(conn, action_id: str) -> dict:
    a = db.one(conn, "SELECT CAUSE_ID FROM ZACTION WHERE ACTION_ID=?", (action_id,))
    return agent.public_cause(conn, a["CAUSE_ID"]) if a else {}


# ---------------------------------------------------------------- MD04 drill-down

@app.get("/api/md04/{matnr}")
def md04(matnr: str, werks: str = "1000"):
    conn = conn_()
    try:
        kp = db.one(conn, "SELECT * FROM MDKP WHERE MATNR=? AND PLWRK=?", (matnr, werks))
        if not kp:
            raise HTTPException(404, f"no MRP list for {matnr}/{werks}")
        tb = db.rows(conn, "SELECT * FROM MDTB WHERE DTNUM=? ORDER BY DTPOS",
                     (kp["DTNUM"],))
        for r in tb:
            r["DELKZ_TEXT"] = DELKZ_TEXT.get(r["DELKZ"], r["DELKZ"])
        return {"header": kp, "maktx": agent.maktx(conn, matnr), "elements": tb}
    finally:
        conn.close()


# ---------------------------------------------------------------- data browser

@app.get("/api/table/{name}")
def table(name: str, limit: int = 200):
    if name.upper() not in TABLES:
        raise HTTPException(404, "unknown table")
    conn = conn_()
    try:
        return {"name": name.upper(),
                "rows": db.rows(conn, f"SELECT * FROM {name.upper()} LIMIT ?", (limit,))}
    finally:
        conn.close()


# ---------------------------------------------------------------- config / chat / reset

class ConfigBody(BaseModel):
    auto_execute_enabled: bool | None = None
    max_auto_value_inr: float | None = None
    auto_allowed_types: list[str] | None = None


@app.post("/api/config")
def set_config(body: ConfigBody):
    conn = conn_()
    try:
        updates = {}
        if body.auto_execute_enabled is not None:
            updates["auto_execute_enabled"] = "true" if body.auto_execute_enabled else "false"
        if body.max_auto_value_inr is not None:
            updates["max_auto_value_inr"] = str(body.max_auto_value_inr)
        if body.auto_allowed_types is not None:
            updates["auto_allowed_types"] = ",".join(body.auto_allowed_types)
        for k, v in updates.items():
            conn.execute("INSERT OR REPLACE INTO ZCONFIG VALUES (?,?)", (k, v))
        agent.log(conn, "Planner", "config", detail=json.dumps(updates))
        conn.commit()
        return {"ok": True, "config": agent.get_config(conn)}
    finally:
        conn.close()


class ChatBody(BaseModel):
    text: str


@app.post("/api/chat")
def chat(body: ChatBody):
    """Tiny intent router so the chat panel is interactive between scans."""
    text = body.text.strip().lower()
    conn = conn_()
    try:
        cfg = agent.get_config(conn)
        if text in ("scan", "rescan", "run", "run scan", "check", "check now"):
            return {"reply": "On it - checking the whole supply plan now...",
                    "trigger_scan": True}
        if text.startswith("threshold"):
            try:
                val = float(text.split()[-1].replace(",", ""))
            except ValueError:
                return {"reply": "Usage: threshold 75000"}
            conn.execute("INSERT OR REPLACE INTO ZCONFIG VALUES "
                         "('max_auto_value_inr', ?)", (str(val),))
            conn.commit()
            agent.log(conn, "Planner", "config", detail=f"max_auto_value_inr={val}")
            return {"reply": f"Done - I'll fix things worth up to Rs {val:,.0f} "
                             f"without asking, starting from the next check.",
                    "config_changed": True}
        if text.startswith("explain"):
            cid = text.split()[-1].upper()
            c = agent.public_cause(conn, cid)
            if not c:
                return {"reply": f"No cause {cid} on the board. Try 'explain RC01'."}
            return {"reply": f"{c['title']}\n\n{c['reasoning']}"}
        if text in ("status", "state"):
            k = _kpis(conn)
            return {"reply": f"Right now: {k['exceptions']} open alerts on "
                             f"{k['materials']} materials, Rs "
                             f"{k['revenue_at_risk']:,.0f} of orders at risk, "
                             f"{k['pending']} fixes waiting for you, "
                             f"{k['auto_executed']} fixed automatically."}
        return {"reply": "Here's what I understand: 'scan' - check the plan | "
                         "'status' - where things stand | 'explain RC01' - the full "
                         "story behind an issue | 'threshold 75000' - how much I can "
                         f"fix without asking (currently Rs "
                         f"{cfg['max_auto_value_inr']:,.0f})."}
    finally:
        conn.close()


@app.post("/api/reset")
def reset():
    generate_dataset.main()
    conn = conn_()
    try:
        agent.log(conn, "Planner", "reset", detail="dataset regenerated")
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


# ---------------------------------------------------------------- frontend

@app.get("/")
def index():
    return FileResponse(os.path.join(FRONTEND, "index.html"))


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8730)
