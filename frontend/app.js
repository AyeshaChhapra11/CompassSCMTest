/* Compass · MRP Control Tower — vanilla JS frontend */
"use strict";

const $ = (sel) => document.querySelector(sel);
const inr = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });

const state = { causes: {}, queue: [], config: null, scanning: false,
  dashboard: null, log: [], matNames: {} };

/* ================= friendly-language layer =================
   Buyers read plain words; SAP codes stay visible as small
   secondary detail so key users can verify in the system. */

const STATUS_LABEL = {
  diagnosed: "Investigating", monitoring: "Watching",
  awaiting_approval: "Waiting for you", executing: "Fixing",
  verified: "Fixed & verified", verify_failed: "Re-check failed",
  rejected: "Declined", reopened: "Reopened",
};

const AGENT_STATE_LABEL = {
  "Idle": "Ready", "Monitoring": "Watching", "Diagnosing": "Investigating",
  "Executing": "Applying fixes", "Awaiting approval": "Needs your review",
};

// MD06 exception numbers -> what they mean to a person
const EXC_LABEL = {
  "02": "New order overdue", "05": "Start date passed", "06": "Start date passed",
  "07": "Delivery overdue", "10": "Needed earlier", "15": "Needed later",
  "20": "Not needed", "25": "Excess stock", "26": "Shortage",
  "30": "Re-plan needed", "40": "No supply lined up", "96": "Below safety stock",
};

// MRP element codes -> plain names
const ELEMENT_LABEL = {
  WB: "Stock on hand", SH: "Safety stock", VC: "Customer order",
  SB: "Production needs", BA: "Purchase requisition", BE: "Supplier delivery (PO)",
  PA: "Planned order", FE: "Production order", U1: "Stock transfer",
};

/* ================= formatting ================= */

function fmtMoney(v) {
  if (!v) return "₹0";
  const n = Math.round(v);
  if (n >= 1e7) return "₹" + (n / 1e7).toFixed(2).replace(/\.?0+$/, "") + " Cr";
  if (n >= 1e5) return "₹" + (n / 1e5).toFixed(1).replace(/\.0$/, "") + " L";
  return "₹" + inr.format(n);
}

function fmtDate(d) {
  if (!d || d.length !== 8) return d || "";
  return `${d.slice(6, 8)}.${d.slice(4, 6)}.${d.slice(0, 4)}`;
}

function matName(m) { return state.matNames[m] || m; }

/* ================= chat feed ================= */

function feedMsg(cls, html) {
  const el = document.createElement("div");
  el.className = `msg ${cls}`;
  el.innerHTML = html;
  $("#feed").appendChild(el);
  $("#feed").scrollTop = $("#feed").scrollHeight;
  return el;
}

function setAndon(stateName) {
  $("#andon").dataset.state = stateName;
  $("#andon-text").textContent = AGENT_STATE_LABEL[stateName] || stateName;
}

/* ================= bootstrap ================= */

async function bootstrap() {
  const r = await fetch("/api/bootstrap");
  const data = await r.json();
  state.config = data.config;
  $("#threshold").value = data.config.max_auto_value_inr;
  renderKpis(data.kpis);
  state.causes = {};
  data.causes.forEach((c) => { state.causes[c.cause_id] = c; });
  renderCards();
  state.queue = data.queue;
  renderQueue();
  renderLog(data.log);
  (data.materials || []).forEach((m) => { state.matNames[m.MATNR] = m.MAKTX; });
  state.dashboard = data.dashboard;
  renderDashboard();
  initDataBrowser(data.materials);
  const anyAwait = data.queue.length > 0;
  setAndon(anyAwait ? "Awaiting approval" : "Idle");
  if (!Object.keys(state.causes).length) {
    feedMsg("msg-agent", "<b>agent</b> · Hi! Press <b>Check now</b> or type " +
      "<i>scan</i> and I'll look through the supply plan for problems.");
  } else {
    feedMsg("msg-agent", `<b>agent</b> · Welcome back: ${data.causes.length} issue(s) ` +
      `on the board, ${data.queue.length} waiting for your approval.`);
  }
}

function renderKpis(k) {
  if (!k) return;
  $("#kpi-exceptions").textContent = k.exceptions;
  $("#kpi-materials").textContent = k.materials;
  $("#kpi-revenue").textContent = fmtMoney(k.revenue_at_risk || 0);
  $("#kpi-pending").textContent = k.pending;
  $("#kpi-auto").textContent = k.auto_executed;
}

/* ================= scan (SSE over fetch) ================= */

async function runScan() {
  if (state.scanning) return;
  state.scanning = true;
  $("#btn-scan").disabled = true;
  state.causes = {};
  renderCards();
  const resp = await fetch("/api/agent/scan", { method: "POST" });
  const reader = resp.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let idx;
    while ((idx = buf.indexOf("\n\n")) >= 0) {
      const chunk = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      if (chunk.startsWith("data: ")) handleEvent(JSON.parse(chunk.slice(6)));
    }
  }
  state.scanning = false;
  $("#btn-scan").disabled = false;
}

function handleEvent(ev) {
  switch (ev.type) {
    case "status":
      setAndon(ev.status);
      break;
    case "narration":
      feedMsg("msg-agent", "<b>agent</b> · " + escapeHtml(ev.text));
      break;
    case "card":
      state.causes[ev.cause.cause_id] = ev.cause;
      renderCards();
      break;
    case "reasoning":
      typeReasoning(ev.cause_id, ev.text);
      break;
    case "queue":
      state.queue = ev.queue;
      renderQueue();
      refreshDashboard();
      break;
    case "kpi":
      renderKpis(ev.kpis);
      refreshDashboard();
      break;
    case "done":
      refreshLog();
      refreshDashboard();
      break;
    default:
  }
}

/* typewriter streaming of per-card reasoning */
function typeReasoning(causeId, text) {
  const box = document.querySelector(`#card-${causeId} .reasoning`);
  if (!box) return;
  box.dataset.full = text;
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (reduced) { box.textContent = text; return; }
  box.innerHTML = "<span class='typed'></span><span class='caret'>▌</span>";
  const typed = box.querySelector(".typed");
  let i = 0;
  const step = () => {
    if (box.dataset.full !== text) return;         // superseded
    i = Math.min(text.length, i + 3);
    typed.textContent = text.slice(0, i);
    if (i < text.length) setTimeout(step, 12);
    else box.textContent = text;
  };
  step();
}

/* ================= cards ================= */

function renderCards() {
  const causes = Object.values(state.causes)
    .sort((a, b) => b.impact_score - a.impact_score);
  $("#count-causes").textContent = causes.length || "";
  $("#causes-empty").classList.toggle("hidden", causes.length > 0);
  const wrap = $("#cards");
  const openIds = new Set(causes.map((c) => c.cause_id));
  [...wrap.children].forEach((el) => {
    if (!openIds.has(el.dataset.id)) el.remove();
  });
  causes.forEach((c) => {
    let el = document.getElementById(`card-${c.cause_id}`);
    if (!el) {
      el = document.createElement("article");
      el.id = `card-${c.cause_id}`;
      el.className = "card";
      el.dataset.id = c.cause_id;
      wrap.appendChild(el);
    }
    const prevReasoning = el.querySelector(".reasoning");
    const keepTyped = prevReasoning && prevReasoning.dataset.full === c.reasoning;
    el.dataset.status = c.status;
    el.innerHTML = cardHtml(c);
    if (keepTyped) el.querySelector(".reasoning").replaceWith(prevReasoning);
    wireCard(el, c);
  });
}

function cardHtml(c) {
  const a = c.action;
  const excs = [...new Set(c.exceptions.map((e) => e.ausnr))].sort();
  const stamp = a && a.verified === "VERIFIED"
    ? `<div class="stamp" title="The agent re-ran the plan after this fix and the alert is gone">FIXED ✓</div>`
    : a && a.verified === "FAILED"
      ? `<div class="stamp failed">RE-CHECK FAILED</div>` : "";
  return `
    ${stamp}
    <div class="card-top">
      <span class="card-id">${c.cause_id}</span>
      <span class="card-title">${escapeHtml(c.title)}</span>
      <span class="chip chip-status" data-s="${c.status}">${STATUS_LABEL[c.status] || c.status}</span>
    </div>
    <div class="exc-chips">
      ${excs.map((x) => `<span class="exc" title="SAP exception message ${x}">
        ${EXC_LABEL[x] || "Alert"} <span class="code">· ${x}</span></span>`).join("")}
      ${c.materials.map((m) => `<button class="mat" data-matnr="${m}"
        title="${escapeHtml(matName(m))} — see its stock projection">${m}</button>`).join("")}
    </div>
    <div class="reasoning">${escapeHtml(c.reasoning || "")}</div>
    <div class="impact">
      <div class="impact-item"><span class="impact-num risk">${fmtMoney(c.revenue_at_risk)}</span>
        <span class="impact-lbl">revenue at risk</span></div>
      <div class="impact-item"><span class="impact-num">${c.orders_affected.length}</span>
        <span class="impact-lbl">customer orders</span></div>
      <div class="impact-item"><span class="impact-num">${escapeHtml(c.oems.join(", ") || "—")}</span>
        <span class="impact-lbl">customers affected</span></div>
      <div class="impact-item"><span class="impact-num stoppage-${c.stoppage_risk}">${c.stoppage_risk}</span>
        <span class="impact-lbl">line-stoppage risk</span></div>
      ${c.days_late ? `<div class="impact-item"><span class="impact-num">${c.days_late} days</span>
        <span class="impact-lbl">worst delay</span></div>` : ""}
    </div>
    ${a ? actionHtml(a) : ""}
  `;
}

function actionHtml(a) {
  const busy = ["executed", "auto_executed", "rejected", "undone"].includes(a.status);
  return `
    <div class="action">
      <span class="action-eyebrow">Recommended fix</span>
      <div class="action-head">
        <span class="action-title">${escapeHtml(a.title)}</span>
        <span class="action-bapi" title="Simulated SAP call">${escapeHtml(a.bapi)}</span>
      </div>
      <div class="action-meta">Touches ${fmtMoney(a.value_inr)} of supply · ${a.risk} risk
        ${a.edited ? " · adjusted by you" : ""}
        ${a.actor === "agent" ? " · applied automatically"
          : a.actor ? ` · approved by ${escapeHtml(a.actor)}` : ""}</div>
      <div class="tradeoffs">${escapeHtml(a.tradeoffs)}</div>
      ${a.status === "rejected"
        ? `<div class="reject-reason">Declined: ${escapeHtml(a.reject_reason)}</div>` : ""}
      <div class="action-btns">
        ${a.status === "pending_approval" ? `
          <button class="btn btn-approve btn-sm" data-act="approve">Approve fix</button>
          <button class="btn btn-sm" data-act="edit">Adjust…</button>
          <button class="btn btn-reject btn-sm" data-act="reject">Decline…</button>` : ""}
        ${!busy || a.status === "rejected" ? "" : `
          <button class="btn btn-ghost btn-sm" data-act="undo"
            title="Restore everything exactly as it was before this fix">Undo</button>`}
        ${a.verify_note && a.verified === "FAILED"
          ? `<span class="hint">${escapeHtml(a.verify_note)}</span>` : ""}
      </div>
    </div>`;
}

function wireCard(el, c) {
  el.querySelectorAll(".mat").forEach((b) =>
    b.addEventListener("click", () => openMd04(b.dataset.matnr)));
  const a = c.action;
  if (!a) return;
  el.querySelectorAll("[data-act]").forEach((b) => {
    b.addEventListener("click", () => {
      const act = b.dataset.act;
      if (act === "approve") doApprove(a, null);
      else if (act === "edit") openEdit(a);
      else if (act === "reject") showRejectBox(el, a);
      else if (act === "undo") doUndo(a);
    });
  });
}

function showRejectBox(cardEl, a) {
  const btns = cardEl.querySelector(".action-btns");
  if (btns.querySelector(".reject-box")) return;
  const box = document.createElement("div");
  box.className = "reject-box";
  box.innerHTML = `
    <input type="text" placeholder="Why are you declining? (required) — e.g. supplier confirmed air freight">
    <button class="btn btn-reject btn-sm">Confirm</button>`;
  btns.appendChild(box);
  const input = box.querySelector("input");
  input.focus();
  box.querySelector("button").addEventListener("click", async () => {
    if (!input.value.trim()) { input.reportValidity(); input.focus(); return; }
    await post(`/api/actions/${a.action_id}/reject`,
      { actor: "Planner", reason: input.value.trim() }, a);
    feedMsg("msg-system", `✕ Declined — ${input.value.trim()}`);
  });
}

/* ================= approve / edit / undo ================= */

async function doApprove(a, editedOps) {
  setAndon("Executing");
  feedMsg("msg-agent", `<b>agent</b> · Applying the fix now (${a.bapi})…`);
  const data = await post(`/api/actions/${a.action_id}/approve`,
    { actor: "Planner", edited_ops: editedOps }, a);
  if (data && data.verify) {
    feedMsg("msg-agent", "<b>agent</b> · Re-checked the plan: " +
      (data.verify.verified ? "the alert is gone. Fixed and verified."
        : `the alert is still there — ${data.verify.note}`));
  }
  setAndon(state.queue.length ? "Awaiting approval" : "Monitoring");
}

async function doUndo(a) {
  const data = await post(`/api/actions/${a.action_id}/undo`, { actor: "Planner" }, a);
  if (data) feedMsg("msg-system", "↩ Undone — everything restored to how it was before.");
}

async function post(url, body, action) {
  const r = await fetch(url, { method: "POST",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!r.ok) {
    const err = await r.json().catch(() => ({}));
    feedMsg("msg-system", `⚠ ${err.detail || r.statusText}`);
    return null;
  }
  const data = await r.json();
  if (data.cause && data.cause.cause_id) {
    state.causes[data.cause.cause_id] = data.cause;
    renderCards();
  }
  if (data.queue) { state.queue = data.queue; renderQueue(); }
  if (data.kpis) renderKpis(data.kpis);
  if (data.log) renderLog(data.log);
  refreshDashboard();
  return data;
}

/* --- edit modal --- */

let editCtx = null;

function openEdit(a) {
  editCtx = { action: a, ops: JSON.parse(JSON.stringify(a.ops)) };
  $("#edit-sub").textContent = `${a.action_id} · ${a.title}`;
  const wrap = $("#edit-ops");
  wrap.innerHTML = "";
  const EDITABLE = { qty: "number", new_eindt: "date", eindt: "date", lfdat: "date" };
  const FIELD_LABEL = { qty: "Quantity", new_eindt: "New delivery date",
    eindt: "Delivery date", lfdat: "Delivery date" };
  const PARAM_LABEL = { EISBE: "Safety stock", PLIFZ: "Lead time (days)",
    MINBE: "Reorder point" };
  editCtx.ops.forEach((op, i) => {
    const row = document.createElement("div");
    row.className = "op-row";
    let head = `<span>${op.bapi}</span>`;
    if (op.ebeln) head += `<span>PO ${op.ebeln}${op.ebelp ? "/" + op.ebelp : ""}</span>`;
    if (op.plnum) head += `<span>Plan ${op.plnum}</span>`;
    if (op.matnr) head += `<span title="${escapeHtml(matName(op.matnr))}">${op.matnr}</span>`;
    row.innerHTML = head;
    Object.entries(EDITABLE).forEach(([field, kind]) => {
      if (op[field] === undefined) return;
      const lab = document.createElement("label");
      lab.textContent = FIELD_LABEL[field] || field;
      const input = document.createElement("input");
      if (kind === "number") {
        input.type = "number"; input.step = "1"; input.min = "0";
        input.value = op[field];
        input.addEventListener("input", () => { op[field] = Number(input.value); });
      } else {
        input.type = "date";
        input.value = `${op[field].slice(0, 4)}-${op[field].slice(4, 6)}-${op[field].slice(6, 8)}`;
        input.addEventListener("input", () => {
          op[field] = input.value.replaceAll("-", "");
        });
      }
      lab.appendChild(input);
      row.appendChild(lab);
    });
    if (op.changes) {
      Object.keys(op.changes).forEach((k) => {
        const lab = document.createElement("label");
        lab.textContent = `${PARAM_LABEL[k] || k}${op.old ? ` (was ${op.old[k]})` : ""}`;
        const input = document.createElement("input");
        input.type = "number"; input.value = op.changes[k];
        input.addEventListener("input", () => { op.changes[k] = Number(input.value); });
        lab.appendChild(input);
        row.appendChild(lab);
      });
    }
    wrap.appendChild(row);
  });
  $("#edit-modal").showModal();
}

$("#edit-save").addEventListener("click", async () => {
  $("#edit-modal").close();
  if (editCtx) await doApprove(editCtx.action, editCtx.ops);
  editCtx = null;
});

/* ================= approval queue ================= */

function renderQueue() {
  $("#count-queue").textContent = state.queue.length || "";
  $("#queue-empty").classList.toggle("hidden", state.queue.length > 0);
  const wrap = $("#queue-cards");
  wrap.innerHTML = "";
  state.queue.forEach((a) => {
    const c = state.causes[a.cause_id];
    if (c) {
      const el = document.createElement("article");
      el.className = "card";
      el.id = `qcard-${a.action_id}`;
      el.dataset.status = c.status;
      el.innerHTML = cardHtml(c);
      wireCard(el, c);
      wrap.appendChild(el);
    }
  });
}

/* ================= log ================= */

async function refreshLog() {
  const r = await fetch("/api/bootstrap");
  const data = await r.json();
  renderLog(data.log);
  renderKpis(data.kpis);
}

function renderLog(rows) {
  state.log = rows || [];
  renderActivity();
  const tb = $("#log-table tbody");
  tb.innerHTML = "";
  (rows || []).forEach((r) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td class="mono">${r.TS}</td><td>${escapeHtml(r.ACTOR)}</td>
      <td>${escapeHtml(r.EVENT)}</td><td class="mono">${r.ACTION_ID || ""}</td>
      <td>${escapeHtml(r.DETAIL || "")}</td>`;
    tb.appendChild(tr);
  });
}

/* ================= MD04 modal ================= */

async function openMd04(matnr) {
  const r = await fetch(`/api/md04/${encodeURIComponent(matnr)}`);
  if (!r.ok) return;
  const data = await r.json();
  $("#md04-title").textContent = `Stock projection · ${data.maktx}`;
  $("#md04-sub").textContent =
    `${matnr} · Pune plant · safety stock ${inr.format(data.header.EISBE)} · ` +
    `as of ${fmtDate(data.header.DSDAT)} · SAP view: MD04`;
  const tb = $("#md04-table tbody");
  tb.innerHTML = "";
  data.elements.forEach((e) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td>${fmtDate(e.DAT00)}</td>
      <td title="SAP element ${e.DELKZ}">${ELEMENT_LABEL[e.DELKZ] || e.DELKZ_TEXT}</td>
      <td>${e.DELNR}${e.DELPS ? "/" + e.DELPS : ""}${e.LIFNR ? " · " + e.LIFNR : ""}${e.KUNNR ? " · " + e.KUNNR : ""}</td>
      <td>${e.DAT01 ? fmtDate(e.DAT01) : ""}</td>
      <td class="${e.AUSNR ? "exc-cell" : ""}" title="${e.AUSNR ? "SAP exception " + e.AUSNR : ""}">
        ${e.AUSNR ? (EXC_LABEL[e.AUSNR] || "Alert") : ""}</td>
      <td class="r ${e.MNG01 < 0 ? "neg" : ""}">${inr.format(e.MNG01)}</td>
      <td class="r ${e.MNG02 < 0 ? "neg" : ""}">${inr.format(e.MNG02)}</td>`;
    tb.appendChild(tr);
  });
  $("#md04-modal").showModal();
}

/* ================= data browser ================= */

const BROWSE_TABLES = ["MARA", "MARC", "MARD", "MBEW", "MAST", "STKO", "STPO", "PLAF",
  "EBAN", "EKKO", "EKPO", "EKET", "EKBE", "AFKO", "AFPO", "RESB", "VBAK", "VBAP",
  "VBEP", "KNA1", "LFA1", "MDKP", "MDTB", "T458A", "ZACTION", "ZCAUSE", "ZLOG"];

function initDataBrowser() {
  const sel = $("#table-select");
  if (sel.options.length) return;
  BROWSE_TABLES.forEach((t) => {
    const o = document.createElement("option");
    o.value = o.textContent = t;
    sel.appendChild(o);
  });
  sel.addEventListener("change", () => loadTable(sel.value));
  loadTable(sel.value);
}

async function loadTable(name) {
  const r = await fetch(`/api/table/${name}`);
  const data = await r.json();
  const tbl = $("#data-table");
  tbl.innerHTML = "";
  if (!data.rows.length) { tbl.innerHTML = "<tr><td>(empty)</td></tr>"; return; }
  const cols = Object.keys(data.rows[0]);
  tbl.innerHTML = `<thead><tr>${cols.map((c) => `<th>${c}</th>`).join("")}</tr></thead>`;
  const tb = document.createElement("tbody");
  data.rows.forEach((row) => {
    const tr = document.createElement("tr");
    tr.innerHTML = cols.map((c) => `<td>${escapeHtml(String(row[c] ?? ""))}</td>`).join("");
    tb.appendChild(tr);
  });
  tbl.appendChild(tb);
}

/* ================= chat ================= */

$("#chat-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const input = $("#chat-input");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  feedMsg("msg-user", escapeHtml(text));
  const r = await fetch("/api/chat", { method: "POST",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }) });
  const data = await r.json();
  feedMsg("msg-agent", "<b>agent</b> · " + escapeHtml(data.reply));
  if (data.trigger_scan) runScan();
  if (data.config_changed) {
    const b = await (await fetch("/api/bootstrap")).json();
    $("#threshold").value = b.config.max_auto_value_inr;
  }
});

/* ================= overview dashboard ================= */

let dashPending = false;

async function refreshDashboard() {
  if (dashPending) return;              // coalesce bursts during a scan
  dashPending = true;
  setTimeout(async () => {
    dashPending = false;
    const r = await fetch("/api/dashboard");
    if (r.ok) { state.dashboard = await r.json(); renderDashboard(); }
  }, 250);
}

function renderDashboard() {
  const d = state.dashboard;
  const hasBoard = d && d.ladder && d.ladder.length;
  $("#ov-empty").classList.toggle("hidden", !!hasBoard);
  $("#ov-body").classList.toggle("hidden", !hasBoard);
  if (!hasBoard) return;

  const open = d.ladder.filter((l) => l.open);
  const excTotal = d.exc_mix.reduce((s, e) => s + e.N, 0);

  $("#ov-tiles").innerHTML = `
    ${tile(fmtMoney(d.open_revenue), "Revenue at risk", d.open_revenue > 0 ? "risk" : "ok",
      `across ${open.length} open issue(s)`)}
    ${tile(d.stoppage.HIGH, "Could stop a line", d.stoppage.HIGH ? "risk" : "ok",
      d.stoppage.MEDIUM ? `+${d.stoppage.MEDIUM} medium risk` : "within 7 days")}
    ${tile(d.pending.length, "Waiting for your OK", d.pending.length ? "warn" : "ok",
      d.pending.length ? fmtMoney(d.queue_value) + " total value" : "all clear")}
    ${tile(excTotal, "Open alerts", "", `${d.exc_mix.length} different types`)}
    ${tile(d.verified, "Fixes verified", d.verified ? "ok" : "",
      d.verify_failed ? `${d.verify_failed} re-check(s) failed` : "re-checked after fixing")}
  `;

  // -- needs-you spotlight --
  const pw = $("#ov-pending");
  $("#ov-queue-sub").textContent = d.pending.length
    ? `${d.pending.length} fix(es) · ${fmtMoney(d.queue_value)} total` : "";
  pw.innerHTML = d.pending.length ? "" :
    `<div class="needs-clear">✓ Nothing waiting — the agent handles small fixes on
     its own, within your limit.</div>`;
  d.pending.forEach((p) => {
    const row = document.createElement("div");
    row.className = "pending-row";
    const cause = state.causes[p.cause_id];
    row.innerHTML = `
      <div class="pending-main">
        <div class="pending-title">${escapeHtml(p.title)}</div>
        <div class="pending-meta">${cause ? escapeHtml(cause.title) : escapeHtml(p.bapi)}</div>
      </div>
      <span class="pending-value">${fmtMoney(p.value)}</span>
      <span class="risk-chip" data-r="${p.risk}">${p.risk} risk</span>
      <button class="btn btn-sm" data-goto-action="${p.action_id}">Review</button>
      <button class="btn btn-approve btn-sm" data-approve="${p.action_id}">Approve</button>`;
    pw.appendChild(row);
  });

  // -- root-cause risk ladder (labels carry identity; color = labeled risk state) --
  const maxRev = Math.max(...d.ladder.map((l) => l.score), 1);
  $("#ov-ladder").innerHTML = "";
  d.ladder.forEach((l) => {
    const b = document.createElement("button");
    b.className = "bar-row";
    b.dataset.gotoCause = l.cause_id;
    b.title = `${l.cause_id} — open the full story`;
    b.innerHTML = `
      <span class="bar-label">${escapeHtml(l.title)}
        <span class="sub">${l.cause_id} · ${l.materials.slice(0, 3).join(" ")}${l.materials.length > 3 ? "…" : ""}</span>
      </span>
      <span class="bar-track"><span class="bar-fill ${l.open ? "" : "done"}"
        data-r="${l.open ? l.stoppage : ""}"
        style="width:${Math.max(2, (100 * l.score) / maxRev).toFixed(1)}%"></span></span>
      <span class="bar-value">${l.revenue ? fmtMoney(l.revenue) : STATUS_LABEL[l.status] || "—"}
        ${l.open ? `<span class="risk-word ${l.stoppage}">${l.stoppage}</span>` : " ✓"}</span>`;
    $("#ov-ladder").appendChild(b);
  });

  // -- alert mix (single-hue magnitude) --
  const maxN = Math.max(...d.exc_mix.map((e) => e.N), 1);
  $("#ov-excmix").innerHTML = d.exc_mix.map((e) => `
    <div class="bar-row" title="${escapeHtml(e.TEXT1 || "")} (SAP exception ${e.AUSNR})">
      <span class="bar-label">${EXC_LABEL[e.AUSNR] || "Alert"}
        <span class="sub">${escapeHtml(e.TEXT1 || "")} · ${e.AUSNR}</span></span>
      <span class="bar-track"><span class="bar-fill"
        style="width:${Math.max(2, (100 * e.N) / maxN).toFixed(1)}%"></span></span>
      <span class="bar-value">${e.N}</span>
    </div>`).join("");

  // -- OEM exposure (single-hue magnitude) --
  const maxOem = Math.max(...d.oem.map((o) => o.value), 1);
  $("#ov-oem").innerHTML = d.oem.length ? d.oem.map((o) => `
    <div class="bar-row">
      <span class="bar-label">${escapeHtml(o.customer)}</span>
      <span class="bar-track"><span class="bar-fill"
        style="width:${Math.max(2, (100 * o.value) / maxOem).toFixed(1)}%"></span></span>
      <span class="bar-value">${fmtMoney(o.value)}</span>
    </div>`).join("")
    : `<div class="needs-clear">✓ No customer schedules exposed right now.</div>`;

  renderActivity();
}

function tile(num, lbl, cls, sub) {
  return `<div class="tile"><span class="tile-num ${cls || ""}">${num}</span>
    <span class="tile-lbl">${lbl}</span>
    <span class="tile-sub">${sub || ""}</span></div>`;
}

function renderActivity() {
  const el = $("#ov-activity");
  if (!el) return;
  el.innerHTML = (state.log || []).slice(0, 8).map((r) => `
    <div class="activity-row">
      <span class="mono-cell">${(r.TS || "").slice(11)}</span>
      <span class="mono-cell">${escapeHtml(r.ACTOR)}</span>
      <span>${escapeHtml(r.EVENT)}${r.ACTION_ID ? " · " + r.ACTION_ID : ""}
        ${r.DETAIL ? " — " + escapeHtml(r.DETAIL) : ""}</span>
    </div>`).join("") || `<div class="needs-clear">No activity yet.</div>`;
}

/* dashboard navigation: jump to a cause card / queue entry */

function gotoTab(name) {
  document.querySelector(`.tab[data-tab="${name}"]`).click();
}

function flashCard(el) {
  if (!el) return;
  el.scrollIntoView({ behavior: "smooth", block: "center" });
  el.classList.remove("flash");
  requestAnimationFrame(() => el.classList.add("flash"));
}

$("#pane-overview").addEventListener("click", (ev) => {
  const causeBtn = ev.target.closest("[data-goto-cause]");
  if (causeBtn) {
    gotoTab("causes");
    flashCard(document.getElementById(`card-${causeBtn.dataset.gotoCause}`));
    return;
  }
  const reviewBtn = ev.target.closest("[data-goto-action]");
  if (reviewBtn) {
    gotoTab("queue");
    flashCard(document.getElementById(`qcard-${reviewBtn.dataset.gotoAction}`));
    return;
  }
  const approveBtn = ev.target.closest("[data-approve]");
  if (approveBtn) {
    const a = state.queue.find((x) => x.action_id === approveBtn.dataset.approve);
    if (a) doApprove(a, null);
  }
});

/* ================= misc wiring ================= */

$("#btn-scan").addEventListener("click", runScan);

$("#btn-reset").addEventListener("click", async () => {
  if (!confirm("Start the demo over? This rebuilds the sample data and clears all history.")) return;
  await fetch("/api/reset", { method: "POST" });
  $("#feed").innerHTML = "";
  feedMsg("msg-system", "Demo data rebuilt — fresh start.");
  bootstrap();
});

$("#threshold").addEventListener("change", async () => {
  const v = Number($("#threshold").value || 0);
  await fetch("/api/config", { method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ max_auto_value_inr: v }) });
  feedMsg("msg-system", `Got it — the agent will fix things up to ${fmtMoney(v)} without asking (from the next check).`);
});

document.querySelectorAll(".tab").forEach((t) => {
  t.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
    document.querySelectorAll(".pane").forEach((x) => x.classList.remove("active"));
    t.classList.add("active");
    $(`#pane-${t.dataset.tab}`).classList.add("active");
    if (t.dataset.tab === "log") refreshLog();
  });
});

document.querySelectorAll("[data-close]").forEach((b) =>
  b.addEventListener("click", () => b.closest("dialog").close()));

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

bootstrap();
