/* Compass · MRP Control Tower — vanilla JS frontend */
"use strict";

const $ = (sel) => document.querySelector(sel);
const inr = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });

const state = { causes: {}, queue: [], config: null, scanning: false,
  dashboard: null, log: [], matNames: {}, inventory: null, invFilter: "all",
  invType: "all", invView: "trend", network: null, netSel: null, kpis: null,
  supply: null, causeFilter: "all", invHorizon: 60, md04Horizon: 30 };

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

// inventory board health states -> what they mean to a person
const INV_LABEL = {
  critical: "Will run short", below_safety: "Below safety buffer",
  supply_late: "Supply running late", excess: "More than needed",
  healthy: "Healthy",
};
const INV_ORDER = ["critical", "below_safety", "supply_late", "excess", "healthy"];

const MTART_LABEL = { FERT: "Vehicle", HALB: "Aggregate (in-house)",
  ROH: "Bought-in part" };
const TYPE_FILTERS = [["all", "All types"], ["FERT", "Vehicles"],
  ["HALB", "Aggregates"], ["ROH", "Bought-in"]];
const LEAD_ISSUE_LABEL = {
  planning_and_delivery: "plan + delivery",
  master_data_gap: "planning gap",
  delivery_reliability: "delivery risk",
  no_history: "no history",
  supported: "supported",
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

function addDaysDats(dats, days) {
  const t = dnum(dats) + days * DAY_MS;
  const d = new Date(t);
  return `${d.getUTCFullYear()}${String(d.getUTCMonth() + 1).padStart(2, "0")}${String(d.getUTCDate()).padStart(2, "0")}`;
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
  state.inventory = data.inventory;
  state.supply = data.supply;
  renderInventory();
  renderSupply();
  renderDecisionCenter();
  initDataBrowser(data.materials);
  const anyAwait = data.queue.length > 0;
  setAndon(anyAwait ? "Awaiting approval" : "Idle");
  renderHub();
  if (!Object.keys(state.causes).length) {
    feedMsg("msg-agent", "<b>agent</b> · Hi! Press <b>Run daily review</b> or type " +
      "<i>scan</i> and I'll look through the supply plan for problems.");
  } else {
    feedMsg("msg-agent", `<b>agent</b> · Welcome back: ${data.causes.length} issue(s) ` +
      `on the board, ${data.queue.length} waiting for your approval.`);
  }
}

function renderKpis(k) {
  if (!k) return;
  state.kpis = k;
  $("#kpi-exceptions").textContent = k.p1_risks ?? 0;
  $("#kpi-materials").textContent = k.review_complete
    ? inr.format(k.vehicle_units_at_risk ?? 0) : "—";
  $("#kpi-materials").closest(".kpi").classList.toggle("is-muted", !k.review_complete);
  $("#kpi-materials").closest(".kpi").title = k.review_complete
    ? "Distinct vehicle-order units exposed across open root causes; overlapping causes are counted once"
    : "Run the daily review to trace material risks to distinct vehicle-order units";
  $("#kpi-revenue").textContent = k.earliest_shortage ? fmtDate(k.earliest_shortage) : "Clear";
  $("#kpi-pending").textContent = k.pending ?? 0;
  $("#kpi-auto").textContent = fmtMoney(k.avoidable_commitment ?? 0);
  renderDecisionCenter();
}

/* ================= automotive decision center ================= */

const PRIORITY_ORDER = { P1: 0, P2: 1, P3: 2 };

function decisionRiskMeta(c) {
  const bits = [];
  if (c.days_to_risk != null) bits.push(c.days_to_risk === 0 ? "risk active now" : `risk in ${c.days_to_risk}d`);
  if (c.vehicle_units_at_risk) bits.push(`${inr.format(c.vehicle_units_at_risk)} vehicle units`);
  if (c.production_orders_at_risk) bits.push(`${c.production_orders_at_risk} production orders`);
  if (c.shortage_qty) bits.push(`${inr.format(c.shortage_qty)} unit gap`);
  return bits.join(" · ") || c.priority_reason || "Planning review";
}

function riskDecisionHtml(c) {
  const action = c.action;
  return `<article class="decision-card" data-decision-cause="${c.cause_id}">
    <div class="decision-top"><span class="priority priority-${c.priority}">${c.priority}</span>
      <span class="decision-owner">${escapeHtml(c.approver)}</span></div>
    <h3>${escapeHtml(c.title)}</h3>
    <p class="decision-meta">${escapeHtml(decisionRiskMeta(c))}</p>
    <div class="decision-next"><span>Next best action</span><strong>${escapeHtml(action ? action.title : "Planner review required")}</strong></div>
    <footer><span>${c.confidence} confidence · data ${fmtDate(c.data_as_of)}</span>
      <button class="text-btn">Open evidence →</button></footer>
  </article>`;
}

function supplyDecisionHtml(r) {
  const verb = r.rtype === "reduce" ? "Cancel or reduce" : r.rtype === "transfer" ? "Transfer" : "Buy";
  return `<article class="decision-card supply-decision" data-supply-rec="${r.rec_id}">
    <div class="decision-top"><span class="priority priority-${r.priority}">${r.priority}</span>
      <span class="decision-owner">${escapeHtml(r.approver)}</span></div>
    <h3>${verb} ${inr.format(r.qty)} ${escapeHtml(r.meins)} · ${escapeHtml(r.mat_name || r.matnr)}</h3>
    <p class="decision-meta">${r.need_by ? `Needed ${fmtDate(r.need_by)} · ` : ""}${fmtMoney(r.value_inr)} affected</p>
    <div class="decision-next"><span>Why</span><strong>${escapeHtml(r.rationale)}</strong></div>
    <footer><span>${r.confidence} confidence · approval required</span>
      <button class="text-btn">Open action →</button></footer>
  </article>`;
}

function inferredDecisionQueue(c) {
  if (c.decision_queue) return c.decision_queue;
  const kind = String(c.ctype || "").toLowerCase();
  if (/excess|safety_stock_too_high|obsolete/.test(kind)) return "release_cash";
  if (/leadtime|lead_time|late|delivery|po_date/.test(kind)) return "stabilize_inbound";
  return "protect_production";
}

function inventoryDecisionHtml(r) {
  const when = r.days_to_risk == null ? "planning exception"
    : r.days_to_risk === 0 ? "risk active today" : `risk in ${r.days_to_risk}d`;
  return `<article class="decision-card inventory-decision" data-inventory-decision="${r.matnr}">
    <div class="decision-top"><span class="priority priority-${r.priority}">${r.priority}</span>
      <span class="decision-owner">${escapeHtml(r.approver)}</span></div>
    <h3>${escapeHtml(r.material)}</h3>
    <p class="decision-meta">${r.matnr} · ${when} · ${fmtMoney(r.value_inr)} stock</p>
    <div class="decision-next"><span>AI recommendation</span><strong>${escapeHtml(r.recommended_action)}</strong></div>
    <footer><span>${r.confidence} confidence · approval-only</span>
      <button class="text-btn">Open material →</button></footer>
  </article>`;
}

function renderTodayOverview() {
  const t = state.inventory && state.inventory.today;
  if (!t || !$("#today-overview")) return;
  $("#today-overview").dataset.status = t.status;
  $("#today-headline").textContent = t.headline;
  $("#today-summary").textContent = t.summary;
  $("#today-asof").textContent = `As of ${fmtDate(t.as_of)}`;
  const metrics = [
    [inr.format(t.total_parts), "planned materials", `${t.healthy_parts} healthy · ${t.attention_parts} need attention`, "parts"],
    [fmtMoney(t.stock_value), "inventory on hand", `${fmtMoney(t.attention_value)} tied to attention items`, "value"],
    [inr.format(t.open_po_lines), "open PO lines", `${t.receipts_due_7d} due in the next 7 days · ${t.overdue_receipts} overdue`, t.overdue_receipts ? "risk" : ""],
    [inr.format(t.open_pr_lines), "open requisitions", "purchase requests not yet closed", ""],
    [inr.format(t.open_actions), "actions awaiting approval", "human approval required before any SAP write", t.open_actions ? "warn" : ""],
    [inr.format(t.suppliers_at_risk), "supplier planning/delivery risks", `${t.blocked_parts} materials also have blocked stock`, t.suppliers_at_risk ? "risk" : ""],
  ];
  $("#today-metrics").innerHTML = metrics.map(([num, label, sub, cls]) => `
    <div class="today-metric ${cls}"><strong>${num}</strong><span>${label}</span><small>${sub}</small></div>`).join("");
}

function renderDecisionCenter() {
  const ids = ["#decision-protect", "#decision-stabilize", "#decision-cash"];
  if (!ids.every((id) => $(id))) return;
  const openCauses = Object.values(state.causes)
    .filter((c) => !["verified", "rejected"].includes(c.status))
    .sort((a, b) => (PRIORITY_ORDER[a.priority] ?? 9) - (PRIORITY_ORDER[b.priority] ?? 9)
      || (a.days_to_risk ?? 999) - (b.days_to_risk ?? 999));
  // Keep the diagnosed root cause and suppress only genuinely duplicate supply
  // actions. Generic uncovered-shortage cards have no action of their own, so
  // their generated buy/transfer proposal must remain visible.
  const covered = new Set(openCauses.filter((c) => c.action)
    .flatMap((c) => c.materials || []));
  const openSupply = ((state.supply && state.supply.recs) || [])
    .filter((r) => r.status === "open" && !covered.has(r.matnr));
  openCauses.forEach((c) => { c._decision_queue = inferredDecisionQueue(c); });
  const supplyMaterials = new Set(openSupply.map((r) => r.matnr));
  const inventoryDecisions = ((state.inventory && state.inventory.decisions) || [])
    .filter((r) => !covered.has(r.matnr) && !supplyMaterials.has(r.matnr));
  const lanes = {
    protect_production: { host: $("#decision-protect"), count: $("#decision-protect-count") },
    stabilize_inbound: { host: $("#decision-stabilize"), count: $("#decision-stabilize-count") },
    release_cash: { host: $("#decision-cash"), count: $("#decision-cash-count") },
  };
  Object.entries(lanes).forEach(([key, lane]) => {
    const causes = openCauses.filter((c) => c._decision_queue === key);
    const recs = openSupply.filter((r) => r.decision_queue === key);
    const inv = inventoryDecisions.filter((r) => r.decision_queue === key);
    lane.count.textContent = causes.length + recs.length + inv.length;
    lane.host.innerHTML = causes.map(riskDecisionHtml).join("") + recs.map(supplyDecisionHtml).join("") +
      inv.slice(0, 6).map(inventoryDecisionHtml).join("") +
      (inv.length > 6 ? `<button class="decision-more" data-open-material-health>+${inv.length - 6} more material recommendations →</button>` : "") ||
      `<div class="decision-empty">No open decisions in this queue.</div>`;
  });
  const all = openCauses.length + openSupply.length + inventoryDecisions.length;
  const p1 = openCauses.filter((c) => c.priority === "P1").length +
    openSupply.filter((r) => r.priority === "P1").length + inventoryDecisions.filter((r) => r.priority === "P1").length;
  if ($("#decision-summary")) {
    $("#decision-summary").innerHTML = `<span><strong>${all}</strong> active recommendations</span>
      <span><strong class="critical-text">${p1}</strong> need action first</span>
      <span><strong>${state.kpis ? state.kpis.pending : 0}</strong> await approval</span>
      <span>Every recommendation opens to its evidence and material projection.</span>`;
  }
  renderTodayOverview();
  document.querySelectorAll("[data-decision-cause]").forEach((el) =>
    el.addEventListener("click", () => gotoCause(el.dataset.decisionCause)));
  document.querySelectorAll("[data-supply-rec]").forEach((el) =>
    el.addEventListener("click", () => showView("supply")));
  document.querySelectorAll("[data-inventory-decision]").forEach((el) =>
    el.addEventListener("click", () => openMd04(el.dataset.inventoryDecision)));
  document.querySelectorAll("[data-open-material-health]").forEach((el) =>
    el.addEventListener("click", () => gotoTab("inv")));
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
    case "supply":
      state.supply = ev;
      renderSupply();
      renderDecisionCenter();
      break;
    case "kpi":
      renderKpis(ev.kpis);
      refreshDashboard();
      break;
    case "done":
      refreshLog();
      refreshDashboard();
      renderDecisionCenter();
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

const CAUSE_FILTERS = [["all", "All"], ["open", "Open"],
  ["fixed", "Fixed & verified"], ["declined", "Declined"]];

function causeGroup(c) {
  if (c.status === "verified") return "fixed";
  if (c.status === "rejected") return "declined";
  return "open";
}

function renderCards() {
  // causes awaiting approval live in the "Waiting for your approval" section;
  // everything else (investigating, fixed, watching, declined) renders here
  const all = Object.values(state.causes)
    .sort((a, b) => b.impact_score - a.impact_score)
    .filter((c) => c.status !== "awaiting_approval");
  $("#causes-empty").classList.toggle("hidden", all.length > 0);
  const fixed = all.filter((c) => c.status === "verified").length;
  $("#causes-sub").textContent = all.length
    ? `${fixed} fixed & verified · biggest impact first`
    : "";
  const counts = { all: all.length };
  all.forEach((c) => {
    counts[causeGroup(c)] = (counts[causeGroup(c)] || 0) + 1;
  });
  $("#cause-filters").innerHTML = all.length ? CAUSE_FILTERS.map(([key, lbl]) => `
    <button class="fchip ${state.causeFilter === key ? "active" : ""}"
      data-cfilter="${key}" ${!counts[key] ? "disabled" : ""}>
      ${lbl} <span class="fchip-n">${counts[key] || 0}</span></button>`).join("") : "";
  $("#cause-filters").querySelectorAll("[data-cfilter]").forEach((b) =>
    b.addEventListener("click", () => {
      state.causeFilter = b.dataset.cfilter;
      renderCards();
    }));
  const causes = state.causeFilter === "all" ? all
    : all.filter((c) => causeGroup(c) === state.causeFilter);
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
  renderDecisionCenter();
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
      <span class="priority priority-${c.priority || "P3"}">${c.priority || "P3"}</span>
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
      <div class="impact-item"><span class="impact-num risk">${c.days_to_risk == null ? "—" : c.days_to_risk + "d"}</span>
        <span class="impact-lbl">until material risk</span></div>
      <div class="impact-item"><span class="impact-num">${inr.format(c.vehicle_units_at_risk || 0)}</span>
        <span class="impact-lbl">vehicle units at risk</span></div>
      <div class="impact-item"><span class="impact-num">${escapeHtml(c.oems.join(", ") || "—")}</span>
        <span class="impact-lbl">customers affected</span></div>
      <div class="impact-item"><span class="impact-num stoppage-${c.stoppage_risk}">${c.stoppage_risk}</span>
        <span class="impact-lbl">line-stoppage risk</span></div>
      <div class="impact-item"><span class="impact-num">${escapeHtml(c.confidence || "—")}</span>
        <span class="impact-lbl">evidence confidence</span></div>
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
      <div class="action-meta">Owner: ${escapeHtml(a.approver || "Material planner")} · touches ${fmtMoney(a.value_inr)} of supply · ${a.risk} risk
        ${a.edited ? " · adjusted by you" : ""}
        ${a.actor === "agent" ? " · applied automatically"
          : a.actor ? ` · approved by ${escapeHtml(a.actor)}` : ""}</div>
      <div class="tradeoffs">${escapeHtml(a.tradeoffs)}</div>
      ${a.status === "rejected"
        ? `<div class="reject-reason">Declined: ${escapeHtml(a.reject_reason)}</div>` : ""}
      <div class="action-btns">
        ${a.status === "pending_approval" ? `
          <button class="btn btn-approve btn-sm" data-act="approve">Approve fix</button>
          <button class="btn btn-sm" data-act="preview"
            title="Simulate the fix and see projected stock before vs after">Preview impact</button>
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
      else if (act === "preview") openPreview(a);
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
    { actor: a.approver || "Material planner", edited_ops: editedOps }, a);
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
  renderDecisionCenter();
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

/* --- preview-impact modal (AWS-Insights-style before/after rebalance view) --- */

let previewCtx = null;

async function openPreview(a) {
  const r = await fetch(`/api/actions/${a.action_id}/preview`, { method: "POST" });
  if (!r.ok) {
    const err = await r.json().catch(() => ({}));
    feedMsg("msg-system", `⚠ ${err.detail || r.statusText}`);
    return;
  }
  const d = await r.json();
  previewCtx = a;
  $("#preview-sub").textContent = `${a.action_id} · ${d.title}`;
  const solved = d.exc_before - d.exc_after;
  const body = $("#preview-body");
  body.innerHTML = `
    <div class="preview-headline ${d.exc_after === 0 ? "ok" : ""}">
      ${d.exc_after === 0
        ? `✓ Clears all ${d.exc_before} open alert(s) on the affected materials.`
        : solved > 0
          ? `Clears ${solved} of ${d.exc_before} open alert(s) — ${d.exc_after} would remain.`
          : `Does not clear the open alerts by itself (${d.exc_before} before → ${d.exc_after} after).`}
      Touches ${fmtMoney(d.value_inr)} of supply.
    </div>
    <div class="legend">
      <span class="legend-item"><span class="dot" style="background:${CHART_C.base}"></span>Without the fix</span>
      <span class="legend-item"><span class="dot" style="background:${CHART_C.after}"></span>With the fix</span>
      <span class="legend-item"><span class="dash"></span>Safety stock</span>
    </div>`;
  d.materials.forEach((m) => {
    const block = document.createElement("div");
    block.className = "preview-mat";
    const better = m.after_min > m.before_min;
    block.innerHTML = `
      <div class="preview-mat-head">
        <span class="cell-main">${escapeHtml(m.name)}</span>
        <span class="cell-sub">${m.matnr}</span>
        <span class="preview-min">lowest projected:
          <b class="${m.before_min < 0 ? "neg-text" : ""}">${inr.format(m.before_min)}</b>
          → <b class="${m.after_min < 0 ? "neg-text" : better ? "ok-text" : ""}">${inr.format(m.after_min)}</b>
          ${m.meins ? " " + m.meins : ""}</span>
      </div>
      <div class="preview-chart"></div>`;
    renderProjChart(block.querySelector(".preview-chart"), {
      series: [
        { label: "Without fix", color: CHART_C.base, pts: m.before },
        { label: "With fix", color: CHART_C.after, pts: m.after },
      ],
      safety: m.safety, width: 840, height: 180, unit: m.meins,
    });
    body.appendChild(block);
  });
  $("#preview-modal").showModal();
}

$("#preview-approve").addEventListener("click", async () => {
  $("#preview-modal").close();
  if (previewCtx) await doApprove(previewCtx, null);
  previewCtx = null;
});

/* ================= approval queue ================= */

function renderQueue() {
  $("#count-queue").textContent = state.queue.length || "";
  $("#queue-empty").classList.toggle("hidden", state.queue.length > 0);
  const totalValue = state.queue.reduce((s, a) => s + (a.value_inr || 0), 0);
  $("#queue-sub").textContent = state.queue.length
    ? `${state.queue.length} fix(es) · ${fmtMoney(totalValue)} of supply touched · biggest first`
    : "";
  const wrap = $("#queue-cards");
  wrap.innerHTML = "";
  state.queue.forEach((a) => {
    const c = state.causes[a.cause_id] || {};
    const row = document.createElement("article");
    row.className = "qrow";
    row.id = `qcard-${a.action_id}`;
    row.dataset.cause = a.cause_id;
    row.dataset.risk = a.risk;
    row.innerHTML = `
      <div class="qrow-head">
        <div class="qrow-main">
          <div class="qrow-title">${escapeHtml(a.title)}</div>
          <div class="qrow-sub">${a.cause_id || ""} · ${escapeHtml(c.title || a.bapi)}
            ${c.stoppage_risk === "HIGH"
              ? `<span class="risk-word HIGH">· could stop a line</span>` : ""}
            ${c.revenue_at_risk
              ? `<span class="qrow-risk">· protects ${fmtMoney(c.revenue_at_risk)} of orders</span>` : ""}</div>
        </div>
        <div class="qrow-facts">
          <span class="qrow-value" title="Value of supply this fix touches">${fmtMoney(a.value_inr)}</span>
          <span class="risk-chip" data-r="${a.risk}">${a.risk} risk</span>
        </div>
        <div class="qrow-btns action-btns">
          <button class="btn btn-approve btn-sm" data-act="approve">Approve</button>
          <button class="btn btn-sm" data-act="preview"
            title="Simulate the fix — projected stock before vs after">Preview impact</button>
          <button class="btn btn-ghost btn-sm" data-act="edit">Adjust…</button>
          <button class="btn btn-reject btn-sm" data-act="reject">Decline…</button>
          <button class="btn btn-ghost btn-sm qrow-toggle" data-act="toggle"
            aria-expanded="false">Why? ▾</button>
        </div>
      </div>
      <div class="qrow-detail hidden">
        <div class="reasoning">${escapeHtml(c.reasoning || "")}</div>
        <div class="tradeoffs">${escapeHtml(a.tradeoffs || "")}</div>
        <div class="exc-chips">
          ${(c.materials || []).map((m) => `<button class="mat" data-matnr="${m}"
            title="${escapeHtml(matName(m))} — see its stock projection">${m}</button>`).join("")}
          <span class="action-bapi" title="Simulated SAP call">${escapeHtml(a.bapi)}</span>
        </div>
      </div>`;
    row.querySelectorAll(".mat").forEach((b) =>
      b.addEventListener("click", () => openMd04(b.dataset.matnr)));
    const detail = row.querySelector(".qrow-detail");
    row.querySelectorAll("[data-act]").forEach((b) =>
      b.addEventListener("click", () => {
        const act = b.dataset.act;
        if (act === "approve") doApprove(a, null);
        else if (act === "preview") openPreview(a);
        else if (act === "edit") openEdit(a);
        else if (act === "reject") showRejectBox(row, a);
        else if (act === "toggle") {
          const open = detail.classList.toggle("hidden");
          b.textContent = open ? "Why? ▾" : "Hide ▴";
          b.setAttribute("aria-expanded", String(!open));
        }
      }));
    wrap.appendChild(row);
  });
  renderCards();   // a cause moving in/out of the queue changes both sections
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

let md04Ctx = null;

async function openMd04(matnr) {
  const r = await fetch(`/api/md04/${encodeURIComponent(matnr)}`);
  if (!r.ok) return;
  md04Ctx = await r.json();
  renderMd04();
  $("#md04-modal").showModal();
}

function renderMd04() {
  const data = md04Ctx;
  if (!data) return;
  const matnr = data.header.MATNR;
  const horizon = state.md04Horizon;
  const start = data.header.DSDAT;
  const end = addDaysDats(start, horizon);
  $("#md04-title").textContent = `Stock projection · ${data.maktx}`;
  $("#md04-sub").textContent =
    `${matnr} · Chakan plant · safety stock ${inr.format(data.header.EISBE)} · ` +
    `as of ${fmtDate(data.header.DSDAT)} · SAP view: MD04`;
  $("#md04-date-range").textContent = `${fmtDate(start)} → ${fmtDate(end)}`;
  document.querySelectorAll("[data-md04-horizon]").forEach((b) =>
    b.classList.toggle("active", Number(b.dataset.md04Horizon) === horizon));

  const lt = data.lead_time;
  const models = data.used_in_models || [];
  const recommendations = data.recommendations || [];
  $("#md04-insights").innerHTML = `
    <section class="insight-card ai-insight">
      <div class="insight-head"><span class="insight-icon">AI</span><div>
        <span class="insight-label">Next-best actions</span>
        <strong>${recommendations.length} recommendation${recommendations.length === 1 ? "" : "s"}</strong>
      </div></div>
      <div class="ai-rec-list">${recommendations.map((rec) => `
        <article class="ai-rec">
          <span class="priority priority-${rec.priority}">${rec.priority}</span>
          <div><strong>${escapeHtml(rec.title)}</strong>
            <p>${escapeHtml(rec.reason)}</p>
            <small>${escapeHtml(rec.owner)} · ${rec.confidence} confidence${rec.approval_required ? " · approval required" : ""}</small>
          </div>
          ${rec.action_id ? `<button class="text-btn" data-ai-action="${rec.action_id}">Review →</button>` :
            rec.rec_id ? `<button class="text-btn" data-ai-supply="${rec.rec_id}">Open →</button>` : ""}
        </article>`).join("")}</div>
    </section>
    <section class="insight-card leadtime-card ${lt ? "lt-" + lt.status : ""}">
      <span class="insight-label">Supplier lead time</span>
      ${lt ? `<div class="leadtime-numbers">
          <div><strong>${inr.format(lt.master_days)}d</strong><small>SAP planned</small></div>
          <span class="leadtime-arrow">→</span>
          <div><strong>${lt.actual_days == null ? "—" : inr.format(lt.actual_days) + "d"}</strong><small>actual median</small></div>
        </div>
        <p>${escapeHtml(lt.supplier || "No assigned supplier")} · ${lt.receipts} receipts · ${lt.on_time_rate == null ? "no OTD history" : lt.on_time_rate + "% on time"}</p>
        <span class="lt-status lt-${lt.status}">${lt.status.replace("_", " ")}</span>
        ${lt.next_delivery ? `<small>Next: PO ${lt.next_po} · ${fmtDate(lt.next_delivery)} · ${inr.format(lt.next_delivery_qty)} units</small>` : ""}`
        : `<div class="insight-empty">Not externally procured.</div>`}
    </section>
    <section class="insight-card model-card">
      <span class="insight-label">Used in vehicle models</span>
      <strong>${models.length} model${models.length === 1 ? "" : "s"}</strong>
      <div class="model-usage-list">${models.length ? models.map((m) => `
        <div class="model-usage"><span><b>${escapeHtml(m.name)}</b><small>${m.matnr}${m.via.length ? " · via " + escapeHtml(m.via.join(" → ")) : ""}</small></span>
          <span><b>${inr.format(m.qty_per_vehicle)}</b><small>per vehicle · ${inr.format(m.weekly_build)}/wk</small></span></div>`).join("")
        : `<div class="insight-empty">No finished-vehicle BOM usage.</div>`}</div>
    </section>`;
  $("#md04-insights").querySelectorAll("[data-ai-action]").forEach((b) =>
    b.addEventListener("click", () => {
      const cause = Object.values(state.causes).find((c) => c.action && c.action.action_id === b.dataset.aiAction);
      $("#md04-modal").close();
      if (cause) gotoCause(cause.cause_id);
    }));
  $("#md04-insights").querySelectorAll("[data-ai-supply]").forEach((b) =>
    b.addEventListener("click", () => { $("#md04-modal").close(); showView("supply"); }));

  // projected-stock chart above the movement table
  const allPts = [];
  let bal = 0;
  data.elements.forEach((e) => {
    if (e.DELKZ === "SH") return;
    if (e.DELKZ === "WB") bal = e.MNG01 || 0;
    else bal += e.MNG01 || 0;
    allPts.push({ d: e.DAT00, b: Math.round(bal * 10) / 10 });
  });
  const pts = horizonPoints(allPts, start, horizon);
  if (pts.length) {
    renderProjChart($("#md04-chart"), {
      series: [{ label: "Projected stock", color: CHART_C.base, pts }],
      safety: data.header.EISBE, width: 840, height: 190,
      unit: data.header.MEINS || "", anchor: start, horizonDays: horizon,
    });
  } else {
    $("#md04-chart").innerHTML = "";
  }
  const tb = $("#md04-table tbody");
  tb.innerHTML = "";
  data.elements.filter((e) => e.DAT00 >= start && e.DAT00 <= end).forEach((e) => {
    const modelText = (e.MODELS || []).map((m) => m.name).join(", ");
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td>${fmtDate(e.DAT00)}</td>
      <td title="SAP element ${e.DELKZ}">${ELEMENT_LABEL[e.DELKZ] || e.DELKZ_TEXT}</td>
      <td><span>${escapeHtml(e.DEMAND_SOURCE || modelText || "—")}</span>
        ${modelText && modelText !== e.DEMAND_SOURCE ? `<div class="cell-sub">${escapeHtml(modelText)}</div>` : ""}</td>
      <td>${e.DELNR}${e.DELPS ? "/" + e.DELPS : ""}${e.LIFNR ? " · " + e.LIFNR : ""}${e.KUNNR ? " · " + e.KUNNR : ""}</td>
      <td>${e.DAT01 ? fmtDate(e.DAT01) : ""}</td>
      <td class="${e.AUSNR ? "exc-cell" : ""}" title="${e.AUSNR ? "SAP exception " + e.AUSNR : ""}">
        ${e.AUSNR ? (EXC_LABEL[e.AUSNR] || "Alert") : ""}</td>
      <td class="r ${e.MNG01 < 0 ? "neg" : ""}">${inr.format(e.MNG01)}</td>
      <td class="r ${e.MNG02 < 0 ? "neg" : ""}">${inr.format(e.MNG02)}</td>`;
    tb.appendChild(tr);
  });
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
});

/* ================= projection charts =================
   Step-line charts of projected physical stock. Palette validated with the
   dataviz six-checks: #2563eb (projection), #e85a30 (after fix) — CVD-safe
   pair; #d97706 dashed = safety-stock reference. Text stays in ink tokens. */

const CHART_C = { base: "#2563eb", after: "#e85a30", safety: "#d97706" };
const DAY_MS = 864e5;

function dnum(dats) {
  return Date.UTC(+dats.slice(0, 4), +dats.slice(4, 6) - 1, +dats.slice(6, 8));
}

function horizonPoints(points, anchor, days) {
  if (!points || !points.length) return [];
  const x0 = dnum(anchor || points[0].d);
  const x1 = x0 + days * DAY_MS;
  const sorted = [...points].sort((a, b) => dnum(a.d) - dnum(b.d));
  let opening = sorted[0].b;
  sorted.forEach((p) => { if (dnum(p.d) <= x0) opening = p.b; });
  const out = [{ d: anchor || sorted[0].d, b: opening }];
  sorted.forEach((p) => {
    const t = dnum(p.d);
    if (t > x0 && t <= x1) out.push(p);
  });
  return out;
}

function fmtAxisQty(v) {
  if (Math.abs(v) >= 1000) return (v / 1000).toFixed(Math.abs(v) >= 10000 ? 0 : 1) + "k";
  return String(Math.round(v));
}

function fmtAxisDate(t) {
  const d = new Date(t);
  return `${String(d.getUTCDate()).padStart(2, "0")}.${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
}

function yTicks(lo, hi) {
  const span = hi - lo || 1;
  const step = [1, 2, 5].map((m) => m * 10 ** Math.floor(Math.log10(span / 3)))
    .concat(10 ** (Math.floor(Math.log10(span / 3)) + 1))
    .find((s) => span / s <= 4);
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) out.push(v);
  return out;
}

/* step-after path: stock holds its level until the next movement */
function stepPath(pts, xs, ys, xEnd) {
  let d = `M${xs(dnum(pts[0].d)).toFixed(1)},${ys(pts[0].b).toFixed(1)}`;
  for (let i = 1; i < pts.length; i++) {
    d += `H${xs(dnum(pts[i].d)).toFixed(1)}V${ys(pts[i].b).toFixed(1)}`;
  }
  d += `H${xs(xEnd).toFixed(1)}`;
  return d;
}

/* value of a step series at time t (last event at or before t) */
function stepValueAt(pts, t) {
  let v = pts[0].b;
  for (const p of pts) {
    if (dnum(p.d) <= t) v = p.b; else break;
  }
  return v;
}

/* Renders a chart into `host`.
   cfg: { series: [{label, color, pts:[{d,b}], dash}], safety, width, height, unit } */
function renderProjChart(host, cfg) {
  const W = cfg.width || 840, H = cfg.height || 200;
  const series = cfg.horizonDays
    ? cfg.series.map((s) => ({ ...s, pts: horizonPoints(s.pts, cfg.anchor, cfg.horizonDays) }))
    : cfg.series;
  const multi = series.length > 1;
  const PAD = { l: 48, r: multi ? 96 : 14, t: 12, b: 24 };
  const allPts = series.flatMap((s) => s.pts);
  if (!allPts.length) { host.innerHTML = ""; return; }
  const x0 = cfg.anchor ? dnum(cfg.anchor) : Math.min(...allPts.map((p) => dnum(p.d)));
  const x1 = cfg.horizonDays ? x0 + cfg.horizonDays * DAY_MS
    : Math.max(x0 + 55 * DAY_MS, ...allPts.map((p) => dnum(p.d)));
  let yMin = Math.min(0, ...allPts.map((p) => p.b));
  let yMax = Math.max(cfg.safety || 0, 1, ...allPts.map((p) => p.b));
  const padY = (yMax - yMin) * 0.08;
  yMax += padY;
  if (yMin < 0) yMin -= padY;
  const xs = (t) => PAD.l + ((t - x0) / (x1 - x0)) * (W - PAD.l - PAD.r);
  const ys = (v) => PAD.t + (1 - (v - yMin) / (yMax - yMin)) * (H - PAD.t - PAD.b);

  let g = "";
  yTicks(yMin, yMax).forEach((v) => {
    g += `<line x1="${PAD.l}" x2="${W - PAD.r}" y1="${ys(v).toFixed(1)}" y2="${ys(v).toFixed(1)}" class="cgrid"/>
      <text x="${PAD.l - 6}" y="${(ys(v) + 3).toFixed(1)}" class="ctext" text-anchor="end">${fmtAxisQty(v)}</text>`;
  });
  if (yMin < 0) {
    g += `<line x1="${PAD.l}" x2="${W - PAD.r}" y1="${ys(0).toFixed(1)}" y2="${ys(0).toFixed(1)}" class="czero"/>`;
  }
  const tickDays = cfg.horizonDays <= 7 ? 1 : cfg.horizonDays <= 30 ? 7 : 14;
  for (let t = x0; t <= x1 + 1; t += tickDays * DAY_MS) {
    g += `<text x="${xs(t).toFixed(1)}" y="${H - 7}" class="ctext" text-anchor="middle">${fmtAxisDate(t)}</text>`;
  }
  if (cfg.safety) {
    g += `<line x1="${PAD.l}" x2="${W - PAD.r}" y1="${ys(cfg.safety).toFixed(1)}" y2="${ys(cfg.safety).toFixed(1)}"
        stroke="${CHART_C.safety}" stroke-width="1.5" stroke-dasharray="4 3"/>
      <text x="${PAD.l + 4}" y="${(ys(cfg.safety) - 5).toFixed(1)}" class="ctext safety-lbl">safety stock</text>`;
  }
  series.forEach((s) => {
    g += `<path d="${stepPath(s.pts, xs, ys, x1)}" fill="none" stroke="${s.color}"
      stroke-width="2" stroke-linejoin="round" ${s.dash ? 'stroke-dasharray="6 4"' : ""}/>`;
  });
  if (multi) {
    // direct end labels: colored marker + ink text, nudged apart if they collide
    const ends = series.map((s) => ({ s, y: ys(s.pts[s.pts.length - 1].b) }))
      .sort((a, b) => a.y - b.y);
    for (let i = 1; i < ends.length; i++) {
      if (ends[i].y - ends[i - 1].y < 14) ends[i].y = ends[i - 1].y + 14;
    }
    ends.forEach((e) => {
      g += `<circle cx="${(W - PAD.r + 5).toFixed(1)}" cy="${e.y.toFixed(1)}" r="4" fill="${e.s.color}"/>
        <text x="${W - PAD.r + 13}" y="${(e.y + 3.5).toFixed(1)}" class="ctext ink">${e.s.label}</text>`;
    });
  }
  const hoverDots = series.map((s, i) =>
    `<circle class="cdot" data-i="${i}" r="4" fill="${s.color}" stroke="#fff" stroke-width="2" visibility="hidden"/>`).join("");

  const box = document.createElement("div");
  box.className = "chart-box";
  box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Projected stock over the next ${cfg.horizonDays || 60} days">
      ${g}
      <line class="ccross" y1="${PAD.t}" y2="${H - PAD.b}" visibility="hidden"/>
      ${hoverDots}
      <rect x="${PAD.l}" y="${PAD.t}" width="${W - PAD.l - PAD.r}" height="${H - PAD.t - PAD.b}" fill="transparent"/>
    </svg>
    <div class="chart-tip"></div>`;
  host.innerHTML = "";
  host.appendChild(box);

  const svg = box.querySelector("svg");
  const tip = box.querySelector(".chart-tip");
  const cross = box.querySelector(".ccross");
  const dots = [...box.querySelectorAll(".cdot")];
  const eventTimes = [...new Set(allPts.map((p) => dnum(p.d)))].sort((a, b) => a - b);
  svg.addEventListener("mousemove", (ev) => {
    const r = svg.getBoundingClientRect();
    const t = x0 + (((ev.clientX - r.left) * (W / r.width) - PAD.l) / (W - PAD.l - PAD.r)) * (x1 - x0);
    if (t < x0 - DAY_MS || t > x1 + DAY_MS) return;
    const near = eventTimes.reduce((a, b) => (Math.abs(b - t) < Math.abs(a - t) ? b : a));
    cross.setAttribute("x1", xs(near));
    cross.setAttribute("x2", xs(near));
    cross.setAttribute("visibility", "visible");
    let rowsHtml = `<div class="tipdate">${fmtAxisDate(near)}</div>`;
    series.forEach((s, i) => {
      const v = stepValueAt(s.pts, near);
      dots[i].setAttribute("cx", xs(near));
      dots[i].setAttribute("cy", ys(v));
      dots[i].setAttribute("visibility", "visible");
      rowsHtml += `<div class="tiprow"><span class="dot" style="background:${s.color}"></span>
        ${escapeHtml(s.label)}: <b>${inr.format(Math.round(v))}</b>${cfg.unit ? " " + cfg.unit : ""}</div>`;
    });
    tip.innerHTML = rowsHtml;
    tip.style.display = "block";
    const px = (xs(near) / W) * r.width;
    tip.style.left = Math.min(px + 12, r.width - tip.offsetWidth - 4) + "px";
    tip.style.top = "8px";
  });
  svg.addEventListener("mouseleave", () => {
    tip.style.display = "none";
    cross.setAttribute("visibility", "hidden");
    dots.forEach((d) => d.setAttribute("visibility", "hidden"));
  });
}

/* compact stock projection for the selected real-date horizon */
function sparkSvg(r, asOf, horizon) {
  const pts = horizonPoints(r.projection, asOf, horizon);
  if (!pts || !pts.length) return "";
  const W = 120, H = 30, P = 2.5;
  const x0 = dnum(asOf || pts[0].d);
  const x1 = x0 + horizon * DAY_MS;
  const yMin = Math.min(0, ...pts.map((p) => p.b));
  const yMax = Math.max(r.safety || 0, 1, ...pts.map((p) => p.b));
  const xs = (t) => P + ((t - x0) / (x1 - x0)) * (W - 2 * P);
  const ys = (v) => P + (1 - (v - yMin) / (yMax - yMin)) * (H - 2 * P);
  let s = `<svg class="spark" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" aria-hidden="true">`;
  if (yMin < 0) s += `<line x1="${P}" x2="${W - P}" y1="${ys(0).toFixed(1)}" y2="${ys(0).toFixed(1)}" class="czero"/>`;
  if (r.safety) s += `<line x1="${P}" x2="${W - P}" y1="${ys(r.safety).toFixed(1)}" y2="${ys(r.safety).toFixed(1)}"
      stroke="${CHART_C.safety}" stroke-width="1" stroke-dasharray="3 2" opacity=".8"/>`;
  s += `<path d="${stepPath(pts, xs, ys, x1)}" fill="none" stroke="${CHART_C.base}" stroke-width="1.5" stroke-linejoin="round"/>`;
  const min = pts.reduce((a, b) => (b.b < a.b ? b : a));
  if (min.b < (r.safety || 0)) {
    const col = min.b < 0 ? "var(--critical)" : "var(--warning)";
    s += `<circle cx="${xs(dnum(min.d)).toFixed(1)}" cy="${ys(min.b).toFixed(1)}" r="2.5" fill="${col}"/>`;
  }
  return s + "</svg>";
}

/* ================= health strip (AWS-style day buckets) ================= */

const BK_LABEL = { ok: "fine", buffer: "below safety buffer",
  short: "runs out", excess: "more than needed" };

function stripHtml(buckets, compact) {
  if (!buckets || !buckets.length) return "";
  return `<span class="strip${compact ? " compact" : ""}">` + buckets.map((b) =>
    `<span class="bk bk-${b.state}"
       title="${b.label} · ${BK_LABEL[b.state]} · lowest projected ${inr.format(b.min)}"></span>`)
    .join("") + "</span>";
}

function healthBuckets(r, asOf, horizon) {
  const pts = horizonPoints(r.projection, asOf, horizon);
  if (!pts.length) return [];
  const ranges = [];
  if (horizon <= 7) {
    for (let d = 0; d <= horizon; d++) ranges.push([d === 0 ? "Today" : `+${d}d`, d, d]);
  } else {
    for (let d = 0; d < 7; d++) ranges.push([d === 0 ? "Today" : `+${d}d`, d, d]);
    for (let a = 7; a <= horizon; a += 7) ranges.push([`+${Math.ceil(a / 7)}w`, a, Math.min(horizon, a + 6)]);
  }
  return ranges.map(([label, a, b]) => {
    let lo = Infinity;
    for (let d = a; d <= b; d++) lo = Math.min(lo, stepValueAt(pts, dnum(asOf) + d * DAY_MS));
    let bucketState = "ok";
    if (lo < 0) bucketState = "short";
    else if (r.safety && lo < r.safety) bucketState = "buffer";
    else if (r.safety && lo > 3 * r.safety) bucketState = "excess";
    return { label, state: bucketState, min: Math.round(lo * 10) / 10 };
  });
}

function sevenDayProjection(r, asOf) {
  const pts = horizonPoints(r.projection, asOf, 6);
  const daily = r.daily_7 && r.daily_7.length === 7 ? r.daily_7
    : (pts.length ? Array.from({ length: 7 }, (_, i) => {
      const dats = addDaysDats(asOf, i);
      return { d: dats, b: stepValueAt(pts, dnum(dats)) };
    }) : []);
  return daily.map((point) => {
    const dats = point.d;
    const balance = point.b;
    let status = "ok";
    if (balance < 0) status = "short";
    else if (r.safety && balance < r.safety) status = "buffer";
    else if (r.safety && balance > 3 * r.safety) status = "excess";
    return { dats, balance, status };
  });
}

function inventoryDateHead(dats) {
  const d = new Date(dnum(dats));
  const weekday = new Intl.DateTimeFormat("en-IN", { weekday: "short", timeZone: "UTC" }).format(d);
  const dateLabel = new Intl.DateTimeFormat("en-IN", { day: "2-digit", month: "short", timeZone: "UTC" }).format(d);
  return `<span>${weekday}</span><b>${dateLabel}</b>`;
}

function renderInventoryHead(inv) {
  const head = $("#inv-head-row");
  if (!head) return;
  const fixed = `<th>Status</th><th>Material</th><th>Risk hits in</th><th>Supplier lead time</th>
    <th class="r">On hand</th><th class="r">Safety stock</th>`;
  if (state.invHorizon === 7) {
    const dates = Array.from({ length: 7 }, (_, i) => addDaysDats(inv.as_of, i));
    head.innerHTML = fixed + dates.map((d) => `<th class="r inv-date-head">${inventoryDateHead(d)}</th>`).join("") +
      `<th class="r">Stock value</th><th>Agent</th>`;
  } else {
    head.innerHTML = fixed + `<th class="r">Incoming (${state.invHorizon}d)</th>
      <th class="r">Demand (${state.invHorizon}d)</th><th>Next ${state.invHorizon} days</th>
      <th class="r">Stock value</th><th>Agent</th>`;
  }
}

function sevenDayCells(r, asOf) {
  return sevenDayProjection(r, asOf).map((d) => `
    <td class="r inv-day-cell day-${d.status}" title="Projected closing stock on ${fmtDate(d.dats)}">
      <b>${inr.format(Math.round(d.balance))}</b><small>${escapeHtml(r.meins)}</small>
    </td>`).join("");
}

/* ================= network map ================= */

const NET = { W: 560, H: 640 };
// visual nudges where two sites share a city (Chakan is 30 km from Pune;
// Ashva Motors is also in Pune)
const NET_OFFSET = { 1100: [-80, -24], C001: [104, 56],
  V001: [-90, 40],    // Kolhapur label would touch the Chakan plant labels
  V006: [-110, 8],    // Gurugram sits on top of Noida (Orion)
  V007: [30, -30],    // Aurangabad label would touch the Chakan plant donut
  C005: [110, 60] };  // Hosur sits between Bengaluru and Coimbatore labels

function netXY(node) {
  const [lat, lon] = node.geo;
  let x = (lon - 68.5) * 38;
  let y = (33 - lat) * 27.5;
  const off = NET_OFFSET[node.id];
  if (off) { x += off[0]; y += off[1]; }
  return [x, y];
}

async function loadNetwork(force) {
  if (state.network && !force) { renderNetwork(); return; }
  const r = await fetch("/api/network");
  if (r.ok) { state.network = await r.json(); renderNetwork(); }
}

function renderNetwork() {
  const n = state.network;
  if (!n) return;
  const nodes = {};
  [n.plant, n.warehouse, ...n.vendors, ...n.customers].forEach((s) => {
    nodes[s.id] = s;
    s.xy = netXY(s);
  });

  let g = "";
  // lanes beneath the nodes
  n.lanes.forEach((l) => {
    const a = nodes[l.frm], b = nodes[l.to];
    if (!a || !b) return;
    const [x1, y1] = a.xy, [x2, y2] = b.xy;
    const mx = (x1 + x2) / 2 + (y2 - y1) * 0.12;
    const my = (y1 + y2) / 2 - (x2 - x1) * 0.12;
    const cls = l.kind === "sto" ? (l.active ? "lane lane-sto active" : "lane lane-sto")
      : l.kind === "sales" ? (l.at_risk ? "lane lane-sales risk" : "lane lane-sales")
        : l.late ? "lane lane-supply late" : "lane lane-supply";
    g += `<path class="${cls}" d="M${x1},${y1} Q${mx},${my} ${x2},${y2}"/>`;
  });

  // vendors
  n.vendors.forEach((v) => {
    const [x, y] = v.xy;
    g += `<g class="net-node" data-node="vendor:${v.id}">
      <rect class="nhit" x="${x - 55}" y="${y - 16}" width="110" height="58"/>
      <circle cx="${x}" cy="${y}" r="9" class="nv ${v.late_pos ? "late" : ""}"/>
      ${v.late_pos ? `<text x="${x}" y="${y + 3.5}" class="nbadge">${v.late_pos}</text>` : ""}
      <text x="${x}" y="${y + 24}" class="nlabel">${escapeHtml(v.name)}</text>
      <text x="${x}" y="${y + 36}" class="nsub">${v.late_pos
        ? v.late_pos + " late PO(s)" : v.open_pos + " open PO(s)"}</text></g>`;
  });

  // customers (diamonds)
  n.customers.forEach((c) => {
    const [x, y] = c.xy;
    g += `<g class="net-node" data-node="customer:${c.id}">
      <rect class="nhit" x="${x - 55}" y="${y - 16}" width="110" height="60"/>
      <rect x="${x - 8}" y="${y - 8}" width="16" height="16" rx="3"
        transform="rotate(45 ${x} ${y})" class="nc ${c.revenue_at_risk ? "risk" : ""}"/>
      <text x="${x}" y="${y + 26}" class="nlabel">${escapeHtml(c.name)}</text>
      <text x="${x}" y="${y + 38}" class="nsub">${c.revenue_at_risk
        ? fmtMoney(c.revenue_at_risk) + " at risk" : "on schedule"}</text></g>`;
  });

  // Chakan warehouse
  {
    const [x, y] = n.warehouse.xy;
    g += `<g class="net-node" data-node="warehouse:1100">
      <rect class="nhit" x="${x - 60}" y="${y - 18}" width="120" height="64"/>
      <rect x="${x - 12}" y="${y - 12}" width="24" height="24" rx="6" class="nw"/>
      <text x="${x}" y="${y + 4}" class="nbadge ink">${n.warehouse.stock.length}</text>
      <text x="${x}" y="${y + 28}" class="nlabel">Nashik depot</text>
      <text x="${x}" y="${y + 40}" class="nsub">${n.sto_pending ? "transfer proposed" : "stock available"}</text></g>`;
  }

  // Pune plant with health donut
  {
    const p = n.plant, [x, y] = p.xy, r = 22, C = 2 * Math.PI * r;
    const segs = [
      ["var(--critical)", (p.summary.critical || 0) + (p.summary.supply_late || 0)],
      ["var(--warning)", p.summary.below_safety || 0],
      ["var(--info)", p.summary.excess || 0],
      ["var(--success)", p.summary.healthy || 0],
    ];
    const total = Math.max(1, segs.reduce((s, [, v]) => s + v, 0));
    let off = 0;
    let donut = "";
    segs.forEach(([col, v]) => {
      if (!v) return;
      const len = (v / total) * C;
      donut += `<circle cx="${x}" cy="${y}" r="${r}" fill="none" stroke="${col}"
        stroke-width="8" stroke-dasharray="${Math.max(0, len - 2)} ${C}"
        stroke-dashoffset="${-off}" transform="rotate(-90 ${x} ${y})"/>`;
      off += len;
    });
    g += `<g class="net-node" data-node="plant:${p.id}">
      <rect class="nhit" x="${x - 85}" y="${y - 34}" width="170" height="96"/>
      <circle cx="${x}" cy="${y}" r="${r + 7}" class="nplant-bg"/>${donut}
      <text x="${x}" y="${y + 4.5}" class="nbadge ink big">${p.attention}</text>
      <text x="${x}" y="${y + r + 22}" class="nlabel strong">Chakan plant</text>
      <text x="${x}" y="${y + r + 34}" class="nsub">${p.attention} of ${p.total} need attention</text></g>`;
  }

  $("#net-svg-wrap").innerHTML = `
    <svg viewBox="0 0 ${NET.W} ${NET.H}" role="img" aria-label="Supply network map of plants, vendors and customers">
      <defs><pattern id="netgrid" width="26" height="26" patternUnits="userSpaceOnUse">
        <circle cx="1.2" cy="1.2" r="1.2" class="netdot"/></pattern></defs>
      <rect width="${NET.W}" height="${NET.H}" fill="url(#netgrid)"/>
      ${g}</svg>`;

  $("#net-svg-wrap").querySelectorAll("[data-node]").forEach((el) =>
    el.addEventListener("click", () => {
      const [kind, id] = el.dataset.node.split(":");
      state.netSel = { kind, id };
      renderNetPanel();
    }));
  renderNetPanel();
}

function renderNetPanel() {
  const n = state.network;
  if (!n) return;
  const sel = state.netSel || { kind: "plant", id: n.plant.id };
  const el = $("#net-panel");
  if (sel.kind === "plant") {
    const p = n.plant;
    const shown = p.products.slice(0, 9);
    el.innerHTML = `
      <div class="panel-head"><h2 class="panel-title">Chakan plant · materials</h2>
        <span class="panel-sub">${p.attention} of ${p.total} need attention</span></div>
      <div class="net-prods">${shown.map((m) => `
        <button class="net-prod" data-matnr="${m.matnr}" title="Open the stock projection">
          <span class="net-prod-name">${escapeHtml(m.name)}
            <span class="cell-sub">${m.matnr}</span></span>
          <span class="pill pill-${m.status}">${INV_LABEL[m.status]}</span>
          ${stripHtml(m.buckets, true)}
        </button>`).join("")}</div>
      <button class="btn btn-ghost btn-sm" data-goto-inv>See all ${p.total} on the Inventory tab ›</button>`;
    el.querySelectorAll(".net-prod").forEach((b) =>
      b.addEventListener("click", () => openMd04(b.dataset.matnr)));
    const goto = el.querySelector("[data-goto-inv]");
    if (goto) goto.addEventListener("click", () => gotoTab("inv"));
  } else if (sel.kind === "warehouse") {
    const w = n.warehouse;
    el.innerHTML = `
      <div class="panel-head"><h2 class="panel-title">Nashik plant depot</h2>
        <span class="panel-sub">stock that could be transferred to Chakan</span></div>
      ${n.sto_pending ? `<div class="preview-headline">A stock transfer to Chakan is
        waiting for your approval — see Alerts &amp; approvals.</div>` : ""}
      ${w.stock.map((s) => `<div class="net-row">
        <span>${escapeHtml(s.name)} <span class="cell-sub">${s.matnr}</span></span>
        <span class="mono-cell">${inr.format(s.qty)}</span></div>`).join("") ||
        `<div class="empty-inline">No transferable stock right now.</div>`}`;
  } else if (sel.kind === "vendor") {
    const v = n.vendors.find((x) => x.id === sel.id);
    if (!v) return;
    el.innerHTML = `
      <div class="panel-head"><h2 class="panel-title">${escapeHtml(v.name)}</h2>
        <span class="panel-sub">${escapeHtml(v.city)} · supplier ${v.id}</span></div>
      <div class="net-stat">${v.open_pos} open purchase order(s) ·
        ${v.late_pos ? `<b class="neg-text">${v.late_pos} running late</b>` : "all on time"}</div>
      ${v.lead_time ? `<div class="vendor-lt-card">
        <div><span>Planned</span><strong>${v.lead_time.planned_days == null ? "—" : v.lead_time.planned_days + "d"}</strong></div>
        <div><span>Actual</span><strong class="${v.lead_time.actual_days > v.lead_time.planned_days ? "neg-text" : ""}">${v.lead_time.actual_days == null ? "—" : v.lead_time.actual_days + "d"}</strong></div>
        <div><span>On time</span><strong>${v.lead_time.on_time_rate == null ? "—" : v.lead_time.on_time_rate + "%"}</strong></div>
        <div><span>At risk</span><strong>${v.lead_time.at_risk}/${v.lead_time.materials}</strong></div>
      </div>` : ""}
      ${v.pos.map((p) => `<div class="net-row">
        <span>PO ${p.ebeln} <span class="cell-sub">${escapeHtml(p.name)}</span></span>
        <span class="mono-cell">${fmtDate(p.eindt)}
          ${p.late ? `<span class="pill pill-critical">late</span>` : ""}</span></div>`).join("")}`;
  } else if (sel.kind === "customer") {
    const c = n.customers.find((x) => x.id === sel.id);
    if (!c) return;
    el.innerHTML = `
      <div class="panel-head"><h2 class="panel-title">${escapeHtml(c.name)}</h2>
        <span class="panel-sub">${escapeHtml(c.city)} · customer ${c.id}</span></div>
      <div class="net-stat">${c.orders_open} open sales order(s)</div>
      ${c.revenue_at_risk
        ? `<div class="preview-headline">${fmtMoney(c.revenue_at_risk)} of orders at risk
             across ${c.orders_at_risk} order(s) — the causes are on the Alerts tab.</div>`
        : `<div class="needs-clear">✓ No orders at risk for this customer.</div>`}`;
  }
}

/* ================= inventory status board ================= */

function renderLeadtimeVisibility(data) {
  if (!data || !data.rows) return;
  const c = data.counts;
  $("#leadtime-summary").textContent =
    `${data.planning_gaps || 0} planning gaps · ${data.delivery_risks || 0} supplier delivery risks · ${c.reliable || 0} fully supported`;
  const rows = data.rows.filter((r) => r.status !== "reliable").slice(0, 8);
  const maxDays = Math.max(30, ...rows.flatMap((r) => [r.master_days || 0, r.actual_days || 0]));
  $("#leadtime-visual").innerHTML = rows.length ? rows.map((r) => `
    <button class="leadtime-row" data-lt-mat="${r.matnr}" title="Open ${escapeHtml(r.material)}">
      <span class="leadtime-material"><b>${escapeHtml(r.material)}</b><small>${r.matnr} · ${escapeHtml(r.supplier || "No supplier")}</small></span>
      <span class="leadtime-bars">
        <span class="lt-bar-line"><i>SAP</i><b style="width:${Math.max(3, 100 * (r.master_days || 0) / maxDays)}%"></b><em>${inr.format(r.master_days)}d</em></span>
        <span class="lt-bar-line actual"><i>Actual</i><b style="width:${Math.max(3, 100 * (r.actual_days || 0) / maxDays)}%"></b><em>${r.actual_days == null ? "—" : inr.format(r.actual_days) + "d"}</em></span>
      </span>
      <span class="lt-otd">${r.on_time_rate == null ? "No history" : r.on_time_rate + "% OTD"}<small>${r.receipts} receipts</small></span>
      <span class="lt-status lt-${r.status}" title="${escapeHtml(r.recommendation)}">${LEAD_ISSUE_LABEL[r.issue_type] || r.status.replace("_", " ")}</span>
    </button>`).join("") : `<div class="decision-empty">Supplier lead times match receipt history.</div>`;
  $("#leadtime-visual").querySelectorAll("[data-lt-mat]").forEach((b) =>
    b.addEventListener("click", () => openMd04(b.dataset.ltMat)));
}

function renderInventory() {
  const inv = state.inventory;
  if (!inv || !inv.rows) return;

  renderTodayOverview();
  renderInventoryHead(inv);
  // count-inv badge: materials that are not healthy
  const attention = inv.total - (inv.summary.healthy || 0);
  $("#count-inv").textContent = attention || "";
  renderLeadtimeVisibility(inv.lead_times);
  document.querySelectorAll("[data-horizon]").forEach((b) =>
    b.classList.toggle("active", Number(b.dataset.horizon) === state.invHorizon));

  // clickable summary tiles double as filters
  const tiles = [{ key: "all", label: "All materials", n: inv.total }]
    .concat(INV_ORDER.map((k) => ({ key: k, label: INV_LABEL[k], n: inv.summary[k] || 0 })));
  $("#inv-tiles").innerHTML = tiles.map((t) => `
    <button class="inv-tile ${state.invFilter === t.key ? "active" : ""}" data-inv-filter="${t.key}"
      ${t.n === 0 && t.key !== "all" ? "disabled" : ""}>
      <span class="tile-num ${t.key === "all" ? "" : "inv-num-" + t.key}">${t.n}</span>
      <span class="tile-lbl">${t.label}</span>
    </button>`).join("");
  $("#inv-tiles").querySelectorAll("[data-inv-filter]").forEach((b) =>
    b.addEventListener("click", () => {
      state.invFilter = b.dataset.invFilter;
      renderInventory();
    }));

  $("#inv-note").textContent =
    `Stock health for every planned material · showing ${state.invHorizon} actual calendar days${state.invHorizon === 7 ? " as dated closing-stock columns" : ""} · total stock value ${fmtMoney(inv.total_value)}` +
    (inv.as_of ? ` · plan as of ${fmtDate(inv.as_of)}` : "");

  // type filter chips: vehicles / aggregates / bought-in parts
  const typeCounts = {};
  inv.rows.forEach((r) => {
    typeCounts[r.mtart] = (typeCounts[r.mtart] || 0) + 1;
  });
  $("#inv-type-chips").innerHTML = TYPE_FILTERS.map(([key, lbl]) => `
    <button class="fchip ${state.invType === key ? "active" : ""}" data-tfilter="${key}">
      ${lbl} <span class="fchip-n">${key === "all" ? inv.total : typeCounts[key] || 0}</span>
    </button>`).join("");
  $("#inv-type-chips").querySelectorAll("[data-tfilter]").forEach((b) =>
    b.addEventListener("click", () => {
      state.invType = b.dataset.tfilter;
      renderInventory();
    }));

  const rows = inv.rows.filter((r) =>
    (state.invFilter === "all" || r.status === state.invFilter) &&
    (state.invType === "all" || r.mtart === state.invType));
  const tb = $("#inv-table tbody");
  tb.innerHTML = "";
  rows.forEach((r) => {
    const belowSafety = r.min_projected != null && r.min_projected < r.safety;
    // AWS-Insights-style "risk in days": when trouble actually starts
    let riskHtml = `<span class="cell-sub">—</span>`;
    if (r.risk_shortfall_days != null && r.risk_shortfall_days <= state.invHorizon) {
      riskHtml = `<span class="riskday neg">${r.risk_shortfall_days}d</span>
        <div class="cell-sub">runs out</div>`;
    } else if (r.risk_buffer_days != null && r.risk_buffer_days <= state.invHorizon) {
      riskHtml = `<span class="riskday amber">${r.risk_buffer_days}d</span>
        <div class="cell-sub">below buffer</div>`;
    } else if (r.risk_shortfall_days != null || r.risk_buffer_days != null) {
      riskHtml = `<span class="cell-sub">outside ${state.invHorizon}d view</span>`;
    }
    const lt = r.lead_time;
    const selectedPts = horizonPoints(r.projection, inv.as_of, state.invHorizon);
    const selectedMin = selectedPts.length ? Math.min(...selectedPts.map((p) => p.b)) : r.min_projected;
    const totals = (r.horizon_totals && r.horizon_totals[String(state.invHorizon)]) ||
      { incoming: r.incoming, demand: r.demand };
    const projectionCells = state.invHorizon === 7 ? sevenDayCells(r, inv.as_of) : `
      <td class="r mono-cell">${inr.format(totals.incoming)}</td>
      <td class="r mono-cell">${inr.format(totals.demand)}</td>
      <td title="${state.invView === "health"
        ? `Projected health over the next ${state.invHorizon} actual days`
        : `Projected stock, next ${state.invHorizon} actual days — dashed line is safety stock`}">${state.invView === "health"
          ? stripHtml(healthBuckets(r, inv.as_of, state.invHorizon), true)
          : sparkSvg(r, state.inventory.as_of, state.invHorizon)}
        <div class="cell-sub ${selectedMin < 0 ? "neg" : selectedMin < r.safety ? "warn-sub" : ""}">low in view: ${inr.format(selectedMin)}</div></td>`;
    const tr = document.createElement("tr");
    tr.className = "inv-row";
    tr.dataset.matnr = r.matnr;
    tr.innerHTML = `
      <td><span class="pill pill-${r.status}">${INV_LABEL[r.status]}</span></td>
      <td><div class="cell-main">${escapeHtml(r.name)}</div>
        <div class="cell-sub">${r.matnr} · ${MTART_LABEL[r.mtart] || r.mtart}</div></td>
      <td>${riskHtml}</td>
      <td>${lt ? `<div class="leadtime-cell"><b>${inr.format(lt.master_days)}d SAP</b>
          <span>vs ${lt.actual_days == null ? "—" : inr.format(lt.actual_days) + "d actual"}</span>
          <small>${escapeHtml(lt.supplier || "No supplier")} · ${lt.on_time_rate == null ? "no OTD" : lt.on_time_rate + "% OTD"}</small>
          <i class="lt-status lt-${lt.status}" title="${escapeHtml(lt.recommendation)}">${LEAD_ISSUE_LABEL[lt.issue_type] || lt.status.replace("_", " ")}</i></div>` : `<span class="cell-sub">In-house</span>`}</td>
      <td class="r mono-cell">${inr.format(r.stock)} ${r.meins}
        ${r.blocked ? `<div class="cell-sub warn-sub" title="Stock on a quality hold — unusable until released">+${inr.format(r.blocked)} blocked</div>` : ""}
        ${r.cover_days != null ? `<div class="cell-sub">≈${r.cover_days >= 60 ? "60+" : r.cover_days}d cover</div>` : ""}</td>
      <td class="r mono-cell">${inr.format(r.safety)}</td>
      ${projectionCells}
      <td class="r mono-cell">${fmtMoney(r.value)}</td>
      <td>${r.cause_id
        ? `<button class="btn btn-sm inv-issue" data-goto-cause="${r.cause_id}"
             title="The agent flagged this material — open the full story">
             ${r.cause_status === "awaiting_approval" ? "Approve fix" : "View issue"} ›</button>`
        : r.n_alerts ? `<span class="cell-sub">${r.n_alerts} minor alert(s)</span>` : `<span class="cell-sub">—</span>`}</td>`;
    tr.addEventListener("click", (ev) => {
      if (ev.target.closest("[data-goto-cause]")) return;
      openMd04(r.matnr);
    });
    const issueBtn = tr.querySelector("[data-goto-cause]");
    if (issueBtn) issueBtn.addEventListener("click", () => gotoCause(issueBtn.dataset.gotoCause));
    tb.appendChild(tr);
  });
}

async function refreshInventory() {
  const r = await fetch("/api/inventory");
  if (r.ok) {
    state.inventory = await r.json();
    renderInventory();
    renderDecisionCenter();
  }
}

/* ================= overview dashboard ================= */

let dashPending = false;

async function refreshDashboard() {
  if (dashPending) return;              // coalesce bursts during a scan
  dashPending = true;
  setTimeout(async () => {
    dashPending = false;
    const r = await fetch("/api/dashboard");
    if (r.ok) { state.dashboard = await r.json(); renderDashboard(); }
    refreshInventory();
    if (state.network) loadNetwork(true);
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

  const inv = state.inventory;
  $("#ov-tiles").innerHTML = `
    ${inv ? tile(`${inv.summary.healthy || 0}/${inv.total}`, "Materials healthy",
      inv.summary.healthy === inv.total ? "ok" : "",
      `${inv.total - (inv.summary.healthy || 0)} need attention — see Inventory`) : ""}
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

  // -- vehicle models: how much of each model's order book is at risk --
  const models = d.models || [];
  const maxRisk = Math.max(...models.map((m) => m.at_risk), 1);
  $("#ov-models").innerHTML = models.map((m) => {
    const r = m.risk_pct >= 50 ? "HIGH" : m.risk_pct >= 15 ? "MEDIUM" : "LOW";
    const causes = m.causes.map((c) => c.cause_id).join(", ");
    return `
    <button class="bar-row" data-md04="${m.matnr}"
      title="${escapeHtml(m.name)} — ${m.causes.length
        ? "affected by " + escapeHtml(causes) : "no open issues"}">
      <span class="bar-label">${escapeHtml(m.name)}
        <span class="sub">${m.matnr} · ${escapeHtml(m.customer)} · ~${m.weekly}/wk
          ${m.causes.length ? "· " + causes : ""}</span></span>
      <span class="bar-track"><span class="bar-fill ${m.at_risk ? "" : "done"}"
        data-r="${m.at_risk ? r : ""}"
        style="width:${Math.max(2, (100 * m.at_risk) / maxRisk).toFixed(1)}%"></span></span>
      <span class="bar-value">${m.at_risk ? fmtMoney(m.at_risk) : "on track"}
        ${m.at_risk ? `<span class="risk-word ${r}">${m.risk_pct}%</span>` : " ✓"}</span>
    </button>`;
  }).join("");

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

/* a cause card can live in either section of the agent pane */
function gotoCause(causeId) {
  gotoTab("agent");
  flashCard(document.getElementById(`card-${causeId}`) ||
    document.querySelector(`#queue-cards [data-cause="${causeId}"]`));
}

$("#pane-overview").addEventListener("click", (ev) => {
  const mdBtn = ev.target.closest("[data-md04]");
  if (mdBtn) {
    openMd04(mdBtn.dataset.md04);
    return;
  }
  const causeBtn = ev.target.closest("[data-goto-cause]");
  if (causeBtn) {
    gotoCause(causeBtn.dataset.gotoCause);
    return;
  }
  const reviewBtn = ev.target.closest("[data-goto-action]");
  if (reviewBtn) {
    gotoTab("agent");
    flashCard(document.getElementById(`qcard-${reviewBtn.dataset.gotoAction}`));
    return;
  }
  const approveBtn = ev.target.closest("[data-approve]");
  if (approveBtn) {
    const a = state.queue.find((x) => x.action_id === approveBtn.dataset.approve);
    if (a) doApprove(a, null);
  }
});

/* ================= agent hub & views ================= */

function showView(name) {
  document.querySelectorAll(".view").forEach((v) =>
    v.classList.toggle("active", v.id === `view-${name}`));
  if (name === "hub") renderHub();
  if (name === "supply") loadSupply();
}

document.querySelectorAll("[data-open-view]").forEach((b) =>
  b.addEventListener("click", () => showView(b.dataset.openView)));

function hubKpi(num, lbl, cls) {
  return `<span class="hub-kpi"><b class="${cls || ""}">${num}</b>${lbl}</span>`;
}

function renderHub() {
  const k = state.kpis, inv = state.inventory;
  if (k) {
    $("#hub-inv-kpis").innerHTML =
      hubKpi(k.pending, "waiting for you", k.pending ? "warn" : "ok") +
      hubKpi(fmtMoney(k.revenue_at_risk || 0), "revenue at risk",
        k.revenue_at_risk ? "risk" : "ok") +
      (inv ? hubKpi(`${inv.summary.healthy || 0}/${inv.total}`,
        "materials healthy", "") : "");
  }
  const s = state.supply;
  $("#hub-sup-kpis").innerHTML = s
    ? hubKpi(s.kpis.to_order, "materials to order", s.kpis.to_order ? "warn" : "ok") +
      hubKpi(fmtMoney(s.kpis.spend_pending), "spend for release", "") +
      hubKpi(fmtMoney(s.kpis.excess_value), "cancellable spend",
        s.kpis.excess_value ? "" : "ok")
    : `<span class="hint">Open the agent to build the first plan.</span>`;
}

/* ================= supply planner ================= */

const PLANT_LABEL = { 1000: "Chakan", 1100: "Nashik" };
const POLICY_LABEL = { abs_level: "safety-stock policy", doc_dem: "7-day-cover policy" };

async function loadSupply(force) {
  if (state.supply && !force) { renderSupply(); return; }
  const r = await fetch("/api/supply/state");
  if (r.ok) { state.supply = await r.json(); renderSupply(); }
}

$("#btn-plan").addEventListener("click", async () => {
  const b = $("#btn-plan");
  b.disabled = true;
  b.textContent = "Planning…";
  const r = await fetch("/api/supply/plan", { method: "POST" });
  if (r.ok) { state.supply = await r.json(); renderSupply(); }
  b.disabled = false;
  b.textContent = "Refresh action plan";
});

async function supPost(url, body) {
  const r = await fetch(url, { method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}) });
  if (!r.ok) {
    const err = await r.json().catch(() => ({}));
    alert(err.detail || r.statusText);
    return null;
  }
  state.supply = await r.json();
  renderSupply();
  return state.supply;
}

function supRow(r) {
  const el = document.createElement("article");
  el.className = "sp-row";
  el.dataset.rtype = r.rtype;
  const kind = { buy: "Buy", transfer: "Move", reduce: "Cancel" }[r.rtype];
  const src = r.rtype === "transfer"
    ? `from ${PLANT_LABEL[r.from_werks] || r.from_werks} (our own stock)`
    : r.rtype === "buy"
      ? `from ${escapeHtml(r.lifnr_name || r.lifnr || "usual supplier")}`
      : `${r.ops.length} supply document(s)`;
  const timing = r.rtype === "reduce" ? "" :
    ` · order by <b>${fmtDate(r.order_by)}</b> · needed ${fmtDate(r.need_by)}
      · ${r.leadtime_days} day lead time`;
  el.innerHTML = `
    <div class="sp-head">
      <span class="sp-kind sp-${r.rtype}">${kind}</span>
      <div class="sp-main">
        <div class="sp-title">${inr.format(r.qty)} ${r.meins} ·
          ${escapeHtml(r.mat_name || r.matnr)}
          <span class="cell-sub">${r.matnr}</span></div>
        <div class="sp-meta">${src}${timing}
          · <span class="pill-mini">${POLICY_LABEL[r.policy] || r.policy}</span></div>
      </div>
      <div class="sp-side">
        <span class="sp-value">${fmtMoney(r.value_inr)}</span>
        ${r.rtype !== "reduce" ? `
          <label class="sp-qty">Qty <input type="number" min="1" step="1"
            value="${r.qty}"></label>` : ""}
        <button class="btn btn-approve btn-sm" data-sp="release">
          ${r.rtype === "buy" ? "Release PO" : r.rtype === "transfer"
            ? "Release transfer" : "Cancel surplus"}</button>
        <button class="btn btn-reject btn-sm" data-sp="decline">Decline…</button>
      </div>
    </div>
    <div class="sp-rationale">${escapeHtml(r.rationale)}</div>
    ${r.leadtime_note ? `<div class="sp-note">⚠ ${escapeHtml(r.leadtime_note)}</div>` : ""}`;
  el.querySelector('[data-sp="release"]').addEventListener("click", () => {
    const qtyInput = el.querySelector(".sp-qty input");
    supPost(`/api/supply/recs/${r.rec_id}/release`,
      { actor: r.approver || "Operational buyer", qty: qtyInput ? Number(qtyInput.value) : null });
  });
  el.querySelector('[data-sp="decline"]').addEventListener("click", () => {
    if (el.querySelector(".reject-box")) return;
    const box = document.createElement("div");
    box.className = "reject-box";
    box.innerHTML = `
      <input type="text" placeholder="Why decline? (required) — e.g. budget freeze, vendor on hold">
      <button class="btn btn-reject btn-sm">Confirm</button>`;
    el.appendChild(box);
    const input = box.querySelector("input");
    input.focus();
    box.querySelector("button").addEventListener("click", () => {
      if (!input.value.trim()) { input.reportValidity(); input.focus(); return; }
      supPost(`/api/supply/recs/${r.rec_id}/decline`,
        { actor: r.approver || "Operational buyer", reason: input.value.trim() });
    });
  });
  return el;
}

function renderSupply() {
  const s = state.supply;
  if (!s) return;
  renderDecisionCenter();
  const k = s.kpis;
  $("#sup-tiles").innerHTML =
    tile(k.to_order, "Materials to order", k.to_order ? "warn" : "ok",
      "buy or move before they run short") +
    tile(fmtMoney(k.spend_pending), "Spend for your release", "",
      "drafted purchase orders & transfers") +
    tile(fmtMoney(k.excess_value), "Committed spend you can cancel",
      k.excess_value ? "warn" : "ok", "supply nobody needs") +
    tile(k.released, "Released", k.released ? "ok" : "",
      "documents created in SAP");

  const open = s.recs.filter((r) => r.status === "open");
  const orders = open.filter((r) => r.rtype !== "reduce");
  const reduces = open.filter((r) => r.rtype === "reduce");
  const hist = s.recs.filter((r) => r.status !== "open");

  $("#sup-orders-sub").textContent = orders.length
    ? `${orders.length} order(s) · ${fmtMoney(orders.reduce((t, r) => t + r.value_inr, 0))} · adjust the quantity before releasing if needed`
    : "";
  $("#sup-orders-empty").classList.toggle("hidden", orders.length > 0);
  const ow = $("#sup-orders");
  ow.innerHTML = "";
  orders.forEach((r) => ow.appendChild(supRow(r)));

  $("#sup-reduce-sub").textContent = reduces.length
    ? `cancelling frees ${fmtMoney(reduces.reduce((t, r) => t + r.value_inr, 0))} — checked against the full 60-day plan`
    : "";
  $("#sup-reduce-empty").classList.toggle("hidden", reduces.length > 0);
  const rw = $("#sup-reduce");
  rw.innerHTML = "";
  reduces.forEach((r) => rw.appendChild(supRow(r)));

  $("#sup-history-empty").classList.toggle("hidden", hist.length > 0);
  const hw = $("#sup-history");
  hw.innerHTML = "";
  hist.forEach((r) => {
    const row = document.createElement("div");
    row.className = "net-row";
    const kind = { buy: "Buy", transfer: "Move", reduce: "Cancel" }[r.rtype];
    row.innerHTML = `
      <span>${r.rec_id} · ${kind} ${inr.format(r.qty)} × ${escapeHtml(r.mat_name || r.matnr)}
        ${r.doc ? `<span class="cell-sub">${escapeHtml(r.doc)}</span>` : ""}
        ${r.status === "declined" ? `<span class="cell-sub">declined: ${escapeHtml(r.reject_reason)}</span>` : ""}
      </span>
      <span class="sp-hist-side">
        ${r.status === "released" && r.verified === "VERIFIED"
          ? `<span class="pill pill-healthy">verified</span>` : ""}
        ${r.status === "released" && r.verified === "PARTIAL"
          ? `<span class="pill pill-below_safety" title="${escapeHtml(r.verify_note)}">partial</span>` : ""}
        <span class="chip chip-status">${r.status}</span>
        ${r.status === "released"
          ? `<button class="btn btn-ghost btn-sm" data-sp-undo="${r.rec_id}">Undo</button>` : ""}
      </span>`;
    const undo = row.querySelector("[data-sp-undo]");
    if (undo) undo.addEventListener("click", () =>
      supPost(`/api/supply/recs/${r.rec_id}/undo`, { actor: "Buyer" }));
    hw.appendChild(row);
  });
}

/* ================= misc wiring ================= */

$("#btn-scan").addEventListener("click", runScan);

$("#btn-reset").addEventListener("click", async () => {
  if (!confirm("Start the demo over? This rebuilds the sample data and clears all history.")) return;
  await fetch("/api/reset", { method: "POST" });
  $("#feed").innerHTML = "";
  feedMsg("msg-system", "Demo data rebuilt — fresh start.");
  bootstrap();
});

document.querySelectorAll(".tab").forEach((t) => {
  t.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
    document.querySelectorAll(".pane").forEach((x) => x.classList.remove("active"));
    t.classList.add("active");
    $(`#pane-${t.dataset.tab}`).classList.add("active");
    if (t.dataset.tab === "log") refreshLog();
    if (t.dataset.tab === "network") loadNetwork();
  });
});

document.querySelectorAll("[data-open-tab]").forEach((b) =>
  b.addEventListener("click", () => gotoTab(b.dataset.openTab)));

document.querySelectorAll("[data-invview]").forEach((b) =>
  b.addEventListener("click", () => {
    state.invView = b.dataset.invview;
    document.querySelectorAll("[data-invview]").forEach((x) =>
      x.classList.toggle("active", x === b));
    $("#strip-legend").classList.toggle("hidden", state.invView !== "health");
    renderInventory();
  }));

document.querySelectorAll("[data-horizon]").forEach((b) =>
  b.addEventListener("click", () => {
    state.invHorizon = Number(b.dataset.horizon);
    renderInventory();
  }));

document.querySelectorAll("[data-md04-horizon]").forEach((b) =>
  b.addEventListener("click", () => {
    state.md04Horizon = Number(b.dataset.md04Horizon);
    renderMd04();
  }));

document.querySelectorAll("[data-close]").forEach((b) =>
  b.addEventListener("click", () => b.closest("dialog").close()));

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

bootstrap();
