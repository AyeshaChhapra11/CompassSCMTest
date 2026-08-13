"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const nf = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });

const app = {
  data: null,
  network: null,
  workflow: [],
  route: "inventory",
  selectedMaterial: "",
  materialDetail: null,
  materialTab: "overview",
  networkTab: "all",
  networkRiskOnly: false,
  filterStatus: "",
  filterSupplier: "",
  filterLineStop: "",
  filterRevenue: "",
  rebalanceTab: "moves",
  selectedRec: "",
  selectedExcess: "",
  selectedDead: "",
  abcFilter: "",
  digest: null,
  digestAudience: "leader",
  workFilter: "all",
  dataset: null,
  supplier: null,
  sdTab: "radar",
  sdView: "list",
  selectedCase: "",
};

const routeMeta = {
  inventory: ["Agent 01 · Inventory Management", "Network control tower"],
  material: ["Agent 02 · Material Management", "Material workbench"],
  rebalance: ["Agent 03 · Rebalance Agent", "Network rebalancing"],
  supplier: ["Agent 04 · Outreach Desk", "Outbound actions"],
  resolution: ["Shared workspace · Resolution Hub", "Resolution Hub"],
  digest: ["Workspace · Morning briefing", "Daily Digest"],
  dataset: ["Reference · Synthetic SAP dataset", "The data behind Compass"],
};

const statusLabel = {
  critical: "Stock-out risk",
  below_safety: "Below safety",
  supply_late: "Supply late",
  excess: "Excess",
  healthy: "Healthy",
  short: "Shortage",
  buffer: "Below buffer",
  ok: "Healthy",
};

const plantName = { "1000": "Chakan vehicle plant", "1100": "Nashik plant depot" };
const elementLabel = {
  WB: "Stock on hand", SH: "Safety stock", VC: "Build program",
  SB: "Production requirement", BA: "Purchase requisition", BE: "Purchase order",
  PA: "Planned order", FE: "Production order", U1: "Stock transfer",
};

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[char]));
}

function fmtMoney(value) {
  const n = Number(value) || 0;
  if (Math.abs(n) >= 1e7) return `₹${(n / 1e7).toFixed(n >= 1e8 ? 1 : 2).replace(/\.0+$/, "")} Cr`;
  if (Math.abs(n) >= 1e5) return `₹${(n / 1e5).toFixed(1).replace(/\.0$/, "")} L`;
  return `₹${nf.format(Math.round(n))}`;
}

function fmtDate(dats, short = false) {
  if (!dats || String(dats).length !== 8) return dats || "—";
  const d = new Date(Date.UTC(+dats.slice(0, 4), +dats.slice(4, 6) - 1, +dats.slice(6, 8)));
  return new Intl.DateTimeFormat("en-IN", short
    ? { day: "2-digit", month: "short" }
    : { day: "2-digit", month: "short", year: "numeric" }).format(d);
}

function metric(icon, label, value, note = "") {
  return `<article class="metric-card"><span class="metric-icon">${icon}</span><div><small>${escapeHtml(label)}</small><strong>${escapeHtml(value)}</strong><em>${escapeHtml(note)}</em></div></article>`;
}

function toast(message, highlight = "") {
  const el = document.createElement("div");
  el.className = "toast";
  el.innerHTML = highlight ? `<b>${escapeHtml(highlight)}</b> ${escapeHtml(message)}` : escapeHtml(message);
  $("#toast-region").append(el);
  setTimeout(() => el.remove(), 4200);
}

async function request(url, options = {}) {
  const response = await fetch(url, options);
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(payload.detail || `Request failed (${response.status})`);
  }
  return response.json();
}

function showSkeletons() {
  const tile = `<div class="skeleton-tile"><i></i><i class="wide"></i><i></i></div>`;
  $("#network-metrics").innerHTML = tile.repeat(4);
  $("#impact-metrics").innerHTML = tile.repeat(3);
  $("#risk-summary").innerHTML = `<div class="risk-stat">${`<span class="skeleton-line"></span>`.repeat(3)}</div>`.repeat(6);
  $("#network-body").innerHTML = `<tr><td colspan="14">${`<div class="skeleton-row"></div>`.repeat(6)}</td></tr>`;
  $("#resolution-stats").innerHTML = tile.repeat(4);
}

// rotating topbar presence line: what the agent is doing between interactions
const TICKER_IDLE = [
  (d) => `Watching ${d?.inventory?.total ?? "…"} materials across the network`,
  (d) => `${d?.kpis?.p1_risks ?? 0} production risks under active watch`,
  (d) => `Reconciling receipts against ${d?.inventory?.today?.open_po_lines ?? "…"} open PO lines`,
  (d) => `${d?.kpis?.pending ?? 0} governed actions waiting on approvers`,
  () => "Re-checking supplier lead times against receipt history",
];
let tickerTimer, tickerIdx = 0;
function startTicker() {
  clearInterval(tickerTimer);
  const el = $("#agent-ticker-text");
  if (!el) return;
  const rotate = () => {
    el.classList.remove("tick-in");
    void el.offsetWidth;   // restart the fade animation
    el.textContent = TICKER_IDLE[tickerIdx++ % TICKER_IDLE.length](app.data);
    el.classList.add("tick-in");
  };
  rotate();
  tickerTimer = setInterval(rotate, 5200);
}

function tickerFlash(message) {
  const el = $("#agent-ticker-text");
  if (!el) return;
  clearInterval(tickerTimer);
  el.classList.remove("tick-in");
  void el.offsetWidth;
  el.textContent = message;
  el.classList.add("tick-in");
  setTimeout(startTicker, 4200);
}

async function boot({ quiet = false } = {}) {
  if (!app.data) showSkeletons();
  try {
    const [data, network, workflow] = await Promise.all([
      request("/api/bootstrap"),
      request("/api/network"),
      request("/api/workflow").catch(() => ({ items: [] })),
    ]);
    app.data = data;
    app.network = network;
    app.workflow = workflow.items?.length ? workflow.items : fallbackWorkflow(data);
    app.selectedMaterial ||= chooseInitialMaterial();
    renderAll();
    startTicker();
    // fill the Outreach Desk nav badge without blocking boot
    request("/api/supplier-desk/state").then((st) => { app.supplier = st; renderSupplierDesk(); }).catch(() => {});
    await loadMaterial(app.selectedMaterial, true);
    if (!quiet) toast("Live SAP plan and agent recommendations loaded.", "Compass");
  } catch (error) {
    console.error(error);
    toast(error.message || "Unable to load the control tower.", "Error");
  }
}

function fallbackWorkflow(data) {
  const items = [];
  (data.queue || []).forEach((q) => items.push({
    item_id: q.action_id, source_id: q.action_id, source: "Inventory Management",
    kind: "approval", title: q.title, material: "", material_name: "Multiple materials",
    priority: "P2", ai_flagged: true, ai_note: q.tradeoffs || "AI traced this alert to a governed action.",
    action_label: "Review approval", value_inr: q.value_inr || 0,
    status: "awaiting", assignee: "Unassigned", due_text: "Today",
  }));
  (data.supply?.recs || []).filter((r) => r.status === "open").forEach((r) => items.push({
    item_id: r.rec_id, source_id: r.rec_id,
    source: r.rtype === "buy" ? "Material Management" : "Rebalance Agent",
    kind: r.rtype, title: `${r.rtype === "buy" ? "Create purchase order" : r.rtype === "transfer" ? "Release transfer" : "Cancel excess supply"}: ${r.mat_name}`,
    material: r.matnr, material_name: r.mat_name, priority: r.priority || "P2",
    ai_flagged: true, ai_note: r.rationale, action_label: r.rtype === "buy" ? "Create purchase order" : r.rtype === "transfer" ? "Release transfer" : "Cancel excess supply",
    value_inr: r.value_inr || 0, status: "awaiting", assignee: "Unassigned", due_text: "Today",
  }));
  return items;
}

function chooseInitialMaterial() {
  const transfer = app.data.supply?.recs?.find((r) => r.rtype === "transfer" && r.status === "open");
  return transfer?.matnr || app.data.inventory?.rows?.find((r) => r.status === "critical")?.matnr || app.data.inventory?.rows?.[0]?.matnr || "";
}

function renderAll() {
  renderChrome();
  renderInventory();
  renderMaterialOptions();
  renderRebalance();
  renderWorkflow();
  renderAutopilotState();
}

function renderChrome() {
  const k = app.data.kpis || {};
  const openWork = app.workflow.filter((item) => item.status !== "resolved").length;
  $("#nav-risk-count").textContent = k.p1_risks ?? 0;
  $("#nav-move-count").textContent = (app.data.supply?.recs || []).filter((r) => r.status === "open" && ["transfer", "reduce"].includes(r.rtype)).length;
  $("#nav-work-count").textContent = openWork;
  $("#top-work-count").textContent = openWork;
  $("#as-of").textContent = fmtDate(k.data_as_of, true);
}

function gotoRoute(route, material = "") {
  if (material) app.selectedMaterial = material;
  app.route = route;
  $$(".page").forEach((page) => page.classList.toggle("active", page.dataset.page === route));
  $$(".nav-item").forEach((item) => item.classList.toggle("active", item.dataset.route === route));
  $("#page-crumb").textContent = routeMeta[route][0];
  $("#page-title").textContent = routeMeta[route][1];
  document.body.classList.remove("nav-open");
  window.scrollTo({ top: 0, behavior: "smooth" });
  if (route === "material") {
    if (material) {
      $("#material-select").value = material;
      loadMaterial(material);
    } else {
      requestAnimationFrame(() => drawInventoryChart(selectedInventoryRow()));
    }
  }
  if (route === "digest") loadDigest();
  if (route === "dataset") loadDataset();
  if (route === "supplier") loadSupplierDesk();
  if (route === "rebalance") {
    if (material) {
      app.selectedExcess = material;
      const candidate = (app.data.supply?.recs || []).find((r) => r.matnr === material && r.status === "open" && r.rtype !== "buy");
      const deadItem = (app.data?.control?.slow_dead?.items || []).find((x) => x.matnr === material);
      if (candidate) {
        app.rebalanceTab = candidate.rtype === "reduce" ? "liquidate" : "moves";
        app.selectedRec = candidate.rec_id;
      } else if (deadItem) {
        app.rebalanceTab = deadItem.cls === "dead" ? "liquidate" : "dead";
        if (deadItem.cls === "dead") app.selectedRec = material; else app.selectedDead = material;
      }
    }
    renderRebalance();
  }
}

function renderInventory() {
  const inv = app.data.inventory;
  const k = app.data.kpis;
  const control = app.data.control || {};
  const rows = inv.rows || [];
  const totalValue = rows.reduce((sum, row) => sum + (row.value || 0), 0);
  const withCover = rows.filter((r) => Number.isFinite(r.cover_days));
  const avgCover = withCover.reduce((sum, r) => sum + r.cover_days, 0) / Math.max(1, withCover.length);
  const locations = 2 + (app.network.vendors?.length || 0) + (app.network.customers?.length || 0);
  $("#network-metrics").innerHTML = [
    metric("▥", "Units in network", nf.format(control.network_units ?? rows.reduce((s, r) => s + (r.stock || 0), 0)), `${fmtMoney(totalValue)} at standard price`),
    metric("◷", "Network cover", `${avgCover.toFixed(1)} days`, `${inv.summary.healthy} of ${inv.total} materials healthy`),
    metric("⌂", "Connected nodes", nf.format(locations), `2 plants · ${app.network.vendors?.length || 0} vendors · ${app.network.customers?.length || 0} region yards`),
    metric("▦", "Materials tracked", nf.format(inv.total), `${inv.total - inv.summary.healthy} flagged by the agent`),
  ].join("");

  const impact = inv.line_impact || {};
  const stopDays = impact.days_to_line_stop;
  $("#impact-metrics").innerHTML = [
    `<article class="metric-card impact-card ${stopDays != null && stopDays <= 7 ? "danger" : ""}"><span class="metric-icon">◉</span><div><small>Days to first line stop</small><strong>${stopDays == null ? "No stop projected" : stopDays === 0 ? "Today" : `${stopDays} day${stopDays === 1 ? "" : "s"}`}</strong><em>${stopDays == null ? "Every build line is covered inside the 60-day horizon" : "First build line starves without a fix"}</em></div></article>`,
    `<article class="metric-card impact-card ${impact.lines_affected ? "danger" : ""}"><span class="metric-icon">☰</span><div><small>Build lines affected</small><strong>${nf.format(impact.lines_affected || 0)}</strong><em>Production and sales lines starving on short materials</em></div></article>`,
    `<article class="metric-card impact-card ${impact.revenue_blocked ? "danger" : ""}"><span class="metric-icon">₹</span><div><small>Revenue blocked</small><strong>${fmtMoney(impact.revenue_blocked || 0)}</strong><em>Across ${impact.sales_lines || 0} committed sales lines (deduplicated)</em></div></article>`,
  ].join("");

  const supplierSelect = $("#flt-supplier");
  if (supplierSelect) {
    const suppliers = [...new Set(rows.map((r) => r.supplier).filter(Boolean))].sort();
    supplierSelect.innerHTML = `<option value="">Supplier · All</option>` +
      suppliers.map((s) => `<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`).join("");
    supplierSelect.value = app.filterSupplier;
  }

  $("#risk-summary").innerHTML = [
    ["Recoverable shortage units", nf.format(control.shortage_units ?? 0), `${control.shortage_orders || 0} committed build lines still savable`, "danger"],
    ["Revenue the agent can protect", fmtMoney(control.shortage_value ?? k.revenue_at_risk), `${k.p1_risks || 0} P1 production risks in play`, "danger"],
    ["Overstock positions", nf.format(control.excess_materials ?? 0), "Materials sitting above their plan target", ""],
    ["Cash parked in overstock", fmtMoney(control.excess_value ?? k.avoidable_commitment), "Releasable without breaching any target", ""],
    ["Cancellable purchase orders", nf.format(control.pos_to_cancel ?? 0), "Open POs no demand actually needs", ""],
    ["Spend the agent can recall", fmtMoney(control.pos_cancel_value ?? 0), "Committed money that can come back", ""],
  ].map(([label, value, note, tone]) => `<div class="risk-stat ${tone}"><small>${escapeHtml(label)} <b class="info-dot" title="${escapeHtml(note)}">i</b></small><strong>${escapeHtml(value)}</strong><span>${escapeHtml(note)}</span></div>`).join("");
  animateCounters("#network-metrics strong, #impact-metrics strong, #risk-summary strong");
  renderNetworkTable();
}

// count-up on first paint: numbers sweep from zero to their value so a fresh
// board reads as the agent "arriving" at its figures
let countersAnimated = false;
function animateCounters(selector) {
  if (countersAnimated || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  $$(selector).forEach((el) => {
    const final = el.textContent;
    const match = final.match(/[\d][\d,.]*/);
    if (!match) return;
    const target = Number(match[0].replaceAll(",", ""));
    if (!Number.isFinite(target) || target === 0) return;
    const decimals = (match[0].split(".")[1] || "").length;
    const t0 = performance.now(), dur = 650;
    const step = (t) => {
      const p = Math.min(1, (t - t0) / dur);
      const eased = 1 - Math.pow(1 - p, 3);
      const current = (target * eased).toLocaleString("en-IN", { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
      el.textContent = final.replace(match[0], current);
      if (p < 1) requestAnimationFrame(step); else el.textContent = final;
    };
    requestAnimationFrame(step);
  });
  countersAnimated = true;
}

function hasActiveFilters() {
  return Boolean(app.filterStatus || app.filterSupplier || app.filterLineStop
    || app.filterRevenue || app.abcFilter || app.networkRiskOnly);
}

function networkRows() {
  const query = $("#network-search")?.value.trim().toLowerCase() || "";
  return (app.data.inventory.rows || []).filter((row) => {
    const textMatch = !query || `${row.name} ${row.matnr} ${row.supplier || ""}`.toLowerCase().includes(query);
    const tabMatch = app.networkTab === "all"
      || (app.networkTab === "excess" && hasExcess(row))
      || (app.networkTab === "stockout" && ["critical", "below_safety"].includes(row.status))
      || app.networkTab === "supply";
    const abcMatch = !app.abcFilter || row.abc === app.abcFilter;
    const statusMatch = !app.filterStatus || row.status === app.filterStatus;
    const supplierMatch = !app.filterSupplier || row.supplier === app.filterSupplier;
    const lineStopMatch = !app.filterLineStop
      || (row.line_stop_days != null && row.line_stop_days <= Number(app.filterLineStop));
    const revenueMatch = app.filterRevenue !== "blocked" || (row.revenue_blocked || 0) > 0;
    return textMatch && tabMatch && abcMatch && statusMatch && supplierMatch
      && lineStopMatch && revenueMatch && (!app.networkRiskOnly || row.status !== "healthy");
  }).sort((a, b) => {
    // priority order: worst status first, then whoever hurts soonest (line
    // stop or coverage runway), then ABC class, then the money at stake
    const order = { critical: 0, below_safety: 1, supply_late: 2, excess: 3, healthy: 4 };
    const abc = { A: 0, B: 1, C: 2 };
    const pain = (r) => Math.min(r.line_stop_days ?? 9999, r.cover_days ?? 9999);
    return order[a.status] - order[b.status]
      || pain(a) - pain(b)
      || (abc[a.abc] ?? 3) - (abc[b.abc] ?? 3)
      || (b.revenue_blocked || 0) - (a.revenue_blocked || 0)
      || a.name.localeCompare(b.name);
  });
}

function openRecOf(row) {
  return (app.data.supply?.recs || []).find((r) => r.matnr === row.matnr && r.status === "open");
}

function hasExcess(row) {
  return row.status === "excess" || openRecOf(row)?.rtype === "reduce";
}

function recommendedAgent(row) {
  const rec = openRecOf(row);
  if (rec?.rtype === "transfer" || rec?.rtype === "reduce" || row.status === "excess") {
    return { route: "rebalance", label: rec?.rtype === "reduce" ? "Liquidate excess" : "Rebalance stock", rec };
  }
  return { route: "material", label: rec?.rtype === "buy" ? "Create PO plan" : "Manage material", rec };
}

function unitPrice(row) {
  return row.stock > 0 ? (row.value || 0) / row.stock : 0;
}

function excessInfo(row) {
  const rec = openRecOf(row)?.rtype === "reduce" ? openRecOf(row) : null;
  const target = rec?.target_qty ?? (row.safety ? 3 * row.safety : null);
  const qty = rec ? rec.qty : target != null ? Math.max(0, row.stock - target) : 0;
  const value = rec ? rec.value_inr : qty * unitPrice(row);
  const first = target != null ? (row.projection || []).find((p) => p.b > target) : null;
  return { qty, value, target, date: first?.d || app.data.inventory.as_of };
}

function stockoutInfo(row) {
  const firstShort = (row.projection || []).find((p) => p.b < 0);
  return { date: firstShort?.d || "", depth: row.min_projected, days: row.risk_shortfall_days };
}

function siteCell(name, werks) {
  return `<td><strong>${escapeHtml(name)}</strong><br><small>Plant ${escapeHtml(werks)}</small></td>`;
}

function materialCell(matnr, name, sub, abc) {
  const badge = abc ? `<i class="abc-badge abc-${abc}" title="Class ${abc} by consumption value">${abc}</i>` : "";
  return `<td><div class="material-cell"><span><strong>${escapeHtml(name)} ${badge}</strong><small>${escapeHtml(sub)}</small></span></div></td>`;
}

function agentCell(row) {
  if (row.asn_covered) {
    return `<td><button class="agent-link covered" data-agent-route="material" data-material="${escapeHtml(row.matnr)}" title="An in-transit shipment covers the projected dip">✓ Covered · track shipment</button></td>`;
  }
  const agent = recommendedAgent(row);
  return `<td><button class="agent-link" data-agent-route="${agent.route}" data-material="${escapeHtml(row.matnr)}">${escapeHtml(agent.label)} →</button></td>`;
}

function supplierCell(rowOrName, leadTime = null) {
  const name = typeof rowOrName === "string" ? rowOrName : rowOrName.supplier;
  const lt = leadTime || (typeof rowOrName === "object" ? rowOrName.lead_time : null);
  if (!name) return `<td><small>—</small></td>`;
  const sub = lt && lt.actual_days != null
    ? `${Math.round(lt.actual_days)}d actual · ${lt.on_time_rate == null ? "no" : `${Math.round(lt.on_time_rate)}%`} on-time`
    : "";
  const risky = lt && lt.status === "at_risk";
  return `<td><div class="supplier-cell ${risky ? "risky" : ""}"><strong>${escapeHtml(name)}</strong>${sub ? `<small>${risky ? "⚠ " : ""}${escapeHtml(sub)}</small>` : ""}</div></td>`;
}

function lineStopCell(row) {
  const days = row.line_stop_days;
  if (days == null) return `<td class="num"><small>—</small></td>`;
  const tone = days <= 3 ? "status-critical" : days <= 7 ? "status-below_safety" : "status-supply_late";
  return `<td class="num"><span class="status-pill ${tone}" title="First build line stops ${fmtDate(row.line_stop_date)}">${days === 0 ? "Today" : `${days}d`}</span></td>`;
}

function linesAffectedCell(row) {
  if (!row.lines_affected) return `<td class="num"><small>—</small></td>`;
  return `<td class="num"><strong>${nf.format(row.lines_affected)}</strong> <small>line${row.lines_affected === 1 ? "" : "s"}</small></td>`;
}

function revenueBlockedCell(row) {
  if (!(row.revenue_blocked > 0)) return `<td class="num"><small>—</small></td>`;
  return `<td class="num"><strong class="text-danger">${fmtMoney(row.revenue_blocked)}</strong></td>`;
}

function asnCell(row) {
  if (row.asn_cover) {
    return `<td><span class="asn-pill ok" title="Covers the projected shortage">▶ ${escapeHtml(row.asn_cover.asn_id)} · ${fmtDate(row.asn_cover.eta, true)} ✓</span></td>`;
  }
  if (row.asns?.length) {
    const a = row.asns[0];
    return `<td><span class="asn-pill" title="${escapeHtml(a.carrier)} · PO ${escapeHtml(a.ebeln)}">▶ ${nf.format(a.qty)} · ${fmtDate(a.eta, true)}</span></td>`;
  }
  return `<td><small>—</small></td>`;
}

const NETWORK_TABS = {
  all: {
    head: () => `<tr><th>Site</th><th>Material</th><th>Supplier</th><th>Status</th><th>Cover</th><th class="num">Line stop in</th><th class="num">Lines affected</th><th class="num">Revenue blocked</th><th>60-day health</th><th>Hand off to</th></tr>`,
    rows() {
      const query = $("#network-search")?.value.trim().toLowerCase() || "";
      const plantRows = networkRows().map((row) => `<tr>
        ${siteCell("Chakan vehicle plant", "1000")}
        ${materialCell(row.matnr, row.name, `${row.matnr} · ${row.meins}`, row.abc)}
        ${supplierCell(row)}
        <td><span class="status-pill status-${row.status}">${statusLabel[row.status] || row.status}</span></td>
        <td><strong>${row.cover_days == null ? "—" : `${row.cover_days} days`}</strong></td>
        ${lineStopCell(row)}
        ${linesAffectedCell(row)}
        ${revenueBlockedCell(row)}
        <td><div class="health-strip" title="Projected inventory health">${(row.buckets || []).map((b) => `<i class="health-block ${b.state}" title="${escapeHtml(b.label || "")}: min ${nf.format(b.min)}"></i>`).join("")}</div></td>
        ${agentCell(row)}
      </tr>`);
      const depotRows = hasActiveFilters() ? [] : (app.data.control?.depot_rows || [])
        .filter((r) => !query || `${r.name} ${r.matnr}`.toLowerCase().includes(query))
        .map((r) => `<tr>
          ${siteCell("Nashik plant depot", "1100")}
          ${materialCell(r.matnr, r.name, `${r.matnr} · ${r.meins}`)}
          ${supplierCell("Internal · Nashik depot")}
          <td><span class="status-pill status-excess">Donor stock</span></td>
          <td><strong>—</strong></td>
          <td class="num"><small>—</small></td>
          <td class="num"><small>—</small></td>
          <td class="num"><small>—</small></td>
          <td><small>${nf.format(r.qty)} ${escapeHtml(r.meins)} · ${fmtMoney(r.value)} held for transfer</small></td>
          <td><button class="agent-link" data-agent-route="rebalance" data-material="${escapeHtml(r.matnr)}">Rebalance stock →</button></td>
        </tr>`);
      return [...plantRows, ...depotRows];
    },
  },
  excess: {
    head: () => `<tr><th>Site</th><th>Material</th><th>Supplier</th><th class="num">On hand</th><th class="num">Above target by</th><th class="num">Cash trapped</th><th>Idle from</th><th>Hand off to</th></tr>`,
    rows: () => {
      const query = $("#network-search")?.value.trim().toLowerCase() || "";
      const excessRows = networkRows().map((row) => {
        const info = excessInfo(row);
        return `<tr>
          ${siteCell("Chakan vehicle plant", "1000")}
          ${materialCell(row.matnr, row.name, `${row.matnr} · ${row.meins}`, row.abc)}
          ${supplierCell(row)}
          <td class="num"><strong>${nf.format(row.stock)}</strong></td>
          <td class="num"><span class="status-pill status-excess">${nf.format(info.qty)} ${escapeHtml(row.meins)}</span></td>
          <td class="num"><strong>${fmtMoney(info.value)}</strong></td>
          <td>${fmtDate(info.date)}</td>
          ${agentCell(row)}
        </tr>`;
      });
      const deadRows = (app.data?.control?.slow_dead?.items || [])
        .filter((x) => (!query || `${x.name} ${x.matnr} ${x.vendor || ""}`.toLowerCase().includes(query))
          && (!app.abcFilter || x.abc === app.abcFilter)
          && (!app.filterSupplier || x.vendor === app.filterSupplier)
          && !app.filterStatus && !app.filterLineStop && !app.filterRevenue)
        .map((x) => `<tr>
          ${siteCell("Chakan vehicle plant", "1000")}
          ${materialCell(x.matnr, x.name, `${x.matnr} · ${x.meins}`, x.abc)}
          ${supplierCell(x.vendor || "")}
          <td class="num"><strong>${nf.format(x.stock)}</strong></td>
          <td class="num"><span class="status-pill ${x.cls === "dead" ? "status-short" : "status-buffer"}">${x.cls === "dead" ? "Dead stock" : `Slow · ${nf.format(x.cover_days)}d cover`}</span></td>
          <td class="num"><strong>${fmtMoney(x.tied_value)}</strong></td>
          <td>${x.last_receipt ? `${fmtDate(x.last_receipt)}<br><small>${x.age_days} days ago</small>` : "—"}</td>
          <td><button class="agent-link" data-agent-route="rebalance" data-material="${escapeHtml(x.matnr)}">${escapeHtml(x.rec_title)} →</button></td>
        </tr>`);
      return [...excessRows, ...deadRows];
    },
  },
  stockout: {
    head: () => `<tr><th>Site</th><th>Material</th><th>Supplier</th><th>Status</th><th>Runs out</th><th class="num">Deepest shortfall</th><th class="num">Days left</th><th>Inbound ASN</th><th>Hand off to</th></tr>`,
    rows: () => networkRows().map((row) => {
      const info = stockoutInfo(row);
      return `<tr class="${row.asn_covered ? "asn-covered" : ""}">
        ${siteCell("Chakan vehicle plant", "1000")}
        ${materialCell(row.matnr, row.name, `${row.matnr} · ${row.meins}`, row.abc)}
        ${supplierCell(row)}
        <td><span class="status-pill status-${row.status}">${statusLabel[row.status] || row.status}</span></td>
        <td><strong>${info.date ? fmtDate(info.date) : "—"}</strong></td>
        <td class="num"><span class="${(info.depth || 0) < 0 ? "status-pill status-short" : ""}">${nf.format(info.depth ?? 0)} ${escapeHtml(row.meins)}</span></td>
        <td class="num"><strong>${info.days == null ? "—" : info.days}</strong></td>
        ${asnCell(row)}
        ${agentCell(row)}
      </tr>`;
    }),
  },
  supply: {
    head: () => `<tr><th>Site</th><th>Material</th><th>Supplier</th><th class="num">On hand</th><th class="num">Daily burn</th><th class="num">Days of cover</th><th class="num">Safety · have / target</th><th class="num">Inbound · 60d</th><th>60-day health</th><th>Hand off to</th></tr>`,
    rows: () => networkRows().map((row) => {
      const daily = row.demand > 0 ? row.demand / 60 : 0;
      return `<tr>
        ${siteCell("Chakan vehicle plant", "1000")}
        ${materialCell(row.matnr, row.name, `${row.matnr} · ${row.meins}`, row.abc)}
        ${supplierCell(row)}
        <td class="num"><strong>${nf.format(row.stock)}</strong></td>
        <td class="num">${daily ? nf.format(Math.round(daily)) : "—"}</td>
        <td class="num"><strong class="${row.cover_days != null && row.cover_days < 7 ? "text-danger" : ""}">${row.cover_days == null ? "∞" : row.cover_days}</strong></td>
        <td class="num" title="${row.safety_stale ? "The maintained setting looks inflated — the planner recommends the 7-day-cover level instead" : "Maintained safety stock (EISBE) / what the 7-day-cover policy recommends"}"><strong class="${(row.safety || 0) < (row.safety_target ?? 0) ? "text-amber" : row.safety_stale ? "text-amber" : ""}">${nf.format(row.safety)}</strong><span class="safety-target"> / ${nf.format(row.safety_target ?? row.safety)}</span></td>
        <td class="num">${nf.format(row.horizon_totals?.["60"]?.incoming ?? row.incoming)}</td>
        <td><div class="health-strip">${(row.buckets || []).map((b) => `<i class="health-block ${b.state}"></i>`).join("")}</div></td>
        ${agentCell(row)}
      </tr>`;
    }),
  },
};

function renderAbcStrip() {
  const abc = app.data?.inventory?.abc;
  const host = $("#abc-strip");
  if (!host) return;
  if (!abc || app.networkTab === "map") { host.innerHTML = ""; return; }
  host.innerHTML = `<small>ABC risk · by consumption value</small>` + ["A", "B", "C"].map((cls) => {
    const c = abc[cls];
    const active = app.abcFilter === cls;
    return `<button class="abc-chip ${active ? "active" : ""} ${cls === "A" && c.at_risk ? "hot" : ""}" data-abc="${cls}" title="Stock value at risk: ${fmtMoney(c.value_at_risk)}">
      <i class="abc-badge abc-${cls}">${cls}</i> ${c.at_risk} of ${c.materials} at risk · ${fmtMoney(c.value_at_risk)}</button>`;
  }).join("") + (app.abcFilter ? `<button class="text-button" data-abc="">Clear filter ×</button>` : "");
  $$("[data-abc]", host).forEach((chip) => chip.addEventListener("click", () => {
    app.abcFilter = app.abcFilter === chip.dataset.abc ? "" : chip.dataset.abc;
    renderNetworkTable();
  }));
}

const NETWORK_TAB_CAPTIONS = {
  all: "Every material the agent tracks, ranked by priority — status, supplier reliability, days of cover, the projected line-stop date, build lines affected and the revenue blocked behind them. The last column names the agent that fixes it.",
  excess: "Materials sitting above their plan target — how many units are surplus, the cash trapped in them, and when they went idle. Hand-offs lead to the Rebalance Agent to move, trim or liquidate.",
  stockout: "Materials projected to run out — the run-out date, the deepest shortfall, days left to act, and whether an inbound shipment already covers the dip before anyone spends money.",
  supply: "The replenishment health of every material — on-hand stock against daily burn, days of cover, safety stock as have / target, and what's inbound over the next 60 days.",
  map: "The physical network on the map of India — plants, suppliers and dispatch yards, with supply lanes highlighted where a vendor is running late or revenue is at risk.",
};

function renderNetworkTable() {
  renderAbcStrip();
  const caption = $("#network-tab-caption");
  if (caption) caption.textContent = NETWORK_TAB_CAPTIONS[app.networkTab] || "";
  const isMap = app.networkTab === "map";
  $("#network-filterbar").hidden = isMap;
  $("#network-table-wrap").hidden = isMap;
  $("#network-map").hidden = !isMap;
  const abcSelect = $("#flt-abc");
  if (abcSelect) abcSelect.value = app.abcFilter;
  const clear = $("#flt-clear");
  if (clear) clear.hidden = !hasActiveFilters() && !($("#network-search")?.value || "");
  if (isMap) { renderNetworkMap(); return; }
  const tab = NETWORK_TABS[app.networkTab] || NETWORK_TABS.all;
  const rows = tab.rows();
  $("#network-head").innerHTML = tab.head();
  $("#network-body").innerHTML = rows.length ? rows.join("") : `<tr><td colspan="14"><div class="empty-state">No materials match this view.</div></td></tr>`;
  $$('[data-agent-route]', $("#network-body")).forEach((button) => button.addEventListener("click", () => gotoRoute(button.dataset.agentRoute, button.dataset.material)));
}

// simplified India coastline (lat, lon) — a soft geographic backdrop so the
// node positions read as places, not floating dots
const INDIA_OUTLINE = [
  [34.8, 74.5], [33.2, 73.9], [32.0, 74.8], [30.0, 73.3], [27.0, 70.7],
  [24.4, 69.0], [23.7, 68.2], [22.6, 68.9], [21.8, 69.3], [20.7, 70.9],
  [21.7, 72.5], [19.1, 72.8], [15.5, 73.8], [12.9, 74.8], [10.0, 76.1],
  [8.1, 77.4], [9.9, 78.9], [11.4, 79.8], [13.1, 80.3], [15.7, 80.2],
  [16.3, 81.7], [17.7, 83.3], [19.5, 85.1], [21.5, 87.1], [21.6, 88.6],
  [23.2, 88.9], [24.7, 88.2], [25.4, 89.9], [26.4, 89.6], [26.6, 92.1],
  [27.9, 96.3], [29.3, 95.0], [28.1, 88.9], [30.1, 81.0], [31.1, 79.0],
  [32.7, 78.6], [33.7, 78.9], [35.2, 77.3],
];

function renderNetworkMap() {
  const net = app.network;
  if (!net?.plant) { $("#network-map").innerHTML = `<div class="empty-state">Network map data is unavailable.</div>`; return; }
  const nodes = [
    { ...net.plant, tone: "plant" },
    { ...net.warehouse, tone: "warehouse" },
    ...(net.vendors || []).map((v) => ({ ...v, tone: "vendor" })),
    ...(net.customers || []).map((c) => ({ ...c, tone: "customer" })),
  ].filter((n) => Array.isArray(n.geo));
  const lats = nodes.map((n) => n.geo[0]), lons = nodes.map((n) => n.geo[1]);
  const [minLat, maxLat] = [Math.min(...lats), Math.max(...lats)];
  const [minLon, maxLon] = [Math.min(...lons), Math.max(...lons)];
  const W = 960, H = 620, PAD = 82;
  // equirectangular projection that keeps India's true aspect instead of
  // stretching 20° of latitude across a widescreen box
  const kx = Math.cos(((minLat + maxLat) / 2) * Math.PI / 180);
  const scale = Math.min((W - 2 * PAD) / Math.max(.001, (maxLon - minLon) * kx),
    (H - 2 * PAD) / Math.max(.001, maxLat - minLat));
  const projX = (lon) => W / 2 + (lon - (minLon + maxLon) / 2) * kx * scale;
  const projY = (lat) => H / 2 + ((minLat + maxLat) / 2 - lat) * scale;
  nodes.forEach((n) => { n.x = projX(n.geo[1]); n.y = projY(n.geo[0]); });
  // relax the Pune–Chakan–Nashik pile-up, keeping the plant pinned so
  // geography still anchors the picture. Collisions are elliptical in label
  // space: a caption needs far more horizontal clearance than vertical
  const AX = 190, AY = 66;
  const clamp = (n) => {
    n.x = Math.min(W - 100, Math.max(100, n.x));
    n.y = Math.min(H - 44, Math.max(48, n.y));
  };
  for (let iter = 0; iter < 240; iter += 1) {
    let moved = false;
    for (let i = 0; i < nodes.length; i += 1) {
      for (let j = i + 1; j < nodes.length; j += 1) {
        const a = nodes[i], b = nodes[j];
        const dx = (b.x - a.x) / AX, dy = (b.y - a.y) / AY;
        const dist = Math.hypot(dx, dy) || .01;
        if (dist >= 1) continue;
        const push = (1 - dist) / 2;
        const ux = (dx / dist) * AX * push, uy = (dy / dist) * AY * push;
        if (a.tone !== "plant") { a.x -= ux; a.y -= uy; clamp(a); moved = true; }
        if (b.tone !== "plant") { b.x += ux; b.y += uy; clamp(b); moved = true; }
      }
    }
    if (!moved) break;
  }

  const byId = Object.fromEntries(nodes.map((n) => [n.id, n]));
  const toneColor = { plant: "#e85a30", warehouse: "#27845b", vendor: "#2f66d0", customer: "#b86b14" };
  const outline = INDIA_OUTLINE.map(([lat, lon], i) => `${i ? "L" : "M"}${projX(lon).toFixed(1)} ${projY(lat).toFixed(1)}`).join(" ") + " Z";

  const lanePath = (a, b) => {
    const dx = b.x - a.x, dy = b.y - a.y;
    const cx = (a.x + b.x) / 2 - dy * .16, cy = (a.y + b.y) / 2 + dx * .16;
    return `M${a.x.toFixed(1)} ${a.y.toFixed(1)} Q${cx.toFixed(1)} ${cy.toFixed(1)} ${b.x.toFixed(1)} ${b.y.toFixed(1)}`;
  };
  const laneColor = { supply: "#2f66d0", sales: "#b86b14", sto: "#27845b" };
  const lanes = (net.lanes || []).map((lane) => {
    const a = byId[lane.frm], b = byId[lane.to];
    if (!a || !b) return "";
    const trouble = lane.late || lane.at_risk;
    const active = trouble || (lane.kind === "sto" && lane.active);
    const color = trouble ? "#cf3d3d" : laneColor[lane.kind] || "#c9c6c2";
    return `<path class="map-lane ${active ? "flow" : ""}" d="${lanePath(a, b)}" fill="none" stroke="${color}" stroke-width="${trouble ? 2.2 : 1.5}" stroke-linecap="round" stroke-dasharray="${active ? "7 6" : lane.kind === "sto" ? "2 5" : "none"}" opacity="${trouble ? ".9" : ".38"}"/>`;
  }).join("");

  const dots = nodes.map((n) => {
    const risky = (n.late_pos || 0) > 0 || (n.revenue_at_risk || 0) > 0 || (n.attention || 0) > 0;
    const sub = n.tone === "vendor" ? `${n.open_pos} open POs${n.late_pos ? ` · ${n.late_pos} late` : ""}`
      : n.tone === "customer" ? (n.revenue_at_risk ? `${fmtMoney(n.revenue_at_risk)} at risk` : `${n.orders_open} open orders`)
      : n.tone === "warehouse" ? `${(n.stock || []).length} transferable materials`
      : `${n.attention || 0} of ${n.total || 0} materials need attention`;
    const r = n.tone === "plant" ? 14 : n.tone === "warehouse" ? 11 : 8;
    return `<g class="map-node ${risky ? "risky" : ""}">
      <title>${escapeHtml(`${n.name} · ${n.city || ""}\n${sub}`)}</title>
      <circle class="node-halo" cx="${n.x}" cy="${n.y}" r="${r + 7}" fill="${toneColor[n.tone]}" opacity=".14"/>
      ${risky ? `<circle class="node-alert" cx="${n.x}" cy="${n.y}" r="${r + 5.5}" fill="none" stroke="#cf3d3d" stroke-width="1.6"/>` : ""}
      <circle class="node-dot" cx="${n.x}" cy="${n.y}" r="${r}" fill="${toneColor[n.tone]}" stroke="#ffffff" stroke-width="2.4"/>
      <text x="${n.x}" y="${n.y - r - 10}" text-anchor="middle" class="map-label">${escapeHtml(n.name)}</text>
      <text x="${n.x}" y="${n.y + r + 15}" text-anchor="middle" class="map-sub ${risky ? "danger" : ""}">${escapeHtml(sub)}</text>
    </g>`;
  }).join("");

  $("#network-map").innerHTML = `
    <div class="map-legend">
      <span><i style="background:#e85a30"></i>Vehicle plant</span>
      <span><i style="background:#27845b"></i>Depot</span>
      <span><i style="background:#2f66d0"></i>Vendor</span>
      <span><i style="background:#b86b14"></i>Region yard</span>
      <span><i class="lane-late"></i>Late / at-risk lane</span>
      <span class="legend-hint">Hover a node for detail</span>
    </div>
    <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Supply network map of plants, vendors, and region yards across India">
      <defs>
        <radialGradient id="map-vignette" cx="50%" cy="42%" r="75%">
          <stop offset="0%" stop-color="#ffffff" stop-opacity="0"/>
          <stop offset="100%" stop-color="#e8e2da" stop-opacity=".55"/>
        </radialGradient>
      </defs>
      <path d="${outline}" fill="#efe9e2" stroke="#ddd5cb" stroke-width="1.2" stroke-linejoin="round"/>
      <rect x="0" y="0" width="${W}" height="${H}" fill="url(#map-vignette)" pointer-events="none"/>
      ${lanes}${dots}
    </svg>`;
}

function renderMaterialOptions() {
  const select = $("#material-select");
  const rows = [...(app.data.inventory.rows || [])].sort((a, b) => a.name.localeCompare(b.name));
  select.innerHTML = rows.map((row) => `<option value="${escapeHtml(row.matnr)}">${escapeHtml(row.name)} · ${escapeHtml(row.matnr)}</option>`).join("");
  select.value = app.selectedMaterial;
}

function selectedInventoryRow() {
  const rows = app.data?.inventory?.rows || [];
  return rows.find((row) => row.matnr === app.selectedMaterial) || rows[0];
}

async function loadMaterial(matnr, quiet = false) {
  if (!matnr || !app.data) return;
  app.selectedMaterial = matnr;
  const select = $("#material-select");
  if (select) select.value = matnr;
  try {
    app.materialDetail = await request(`/api/md04/${encodeURIComponent(matnr)}?werks=1000`);
    renderMaterial();
  } catch (error) {
    app.materialDetail = null;
    renderMaterial();
    if (!quiet) toast(error.message, "Material");
  }
}

function renderMaterial() {
  const row = selectedInventoryRow();
  const md = app.materialDetail;
  if (!row) return;
  const plant = $("#plant-select").value;
  const donorQty = app.network?.warehouse?.stock?.find((s) => s.matnr === row.matnr)?.qty || 0;
  const displayedStock = plant === "1100" ? donorQty : row.stock;
  $("#material-code").textContent = `${row.matnr} · ${plantName[plant]} · ${row.mtart}`;
  $("#material-title").textContent = row.name;
  $("#material-subtitle").textContent = plant === "1100" ? "Donor-stock view for network transfer planning." : "Inventory, demand, supply and work-in-progress.";
  $("#material-status").className = `status-pill status-${row.status}`;
  $("#material-status").textContent = plant === "1100" && donorQty ? "Transferable stock" : statusLabel[row.status] || row.status;
  $("#scope-card").innerHTML = `<p>${plant === "1100" ? "Network donor scope" : "SAP MRP scope"}</p><div class="scope-row"><span>MRP controller</span><b>${escapeHtml(md?.header?.DISPO || "M01")}</b></div><div class="scope-row"><span>Unit</span><b>${escapeHtml(row.meins)}</b></div><div class="scope-row"><span>Planning horizon</span><b>60 days</b></div><div class="scope-row"><span>Safety stock</span><b>${nf.format(row.safety || 0)} ${escapeHtml(row.meins)}</b></div><div class="scope-row"><span>ABC class</span><b>${row.abc ? `<i class="abc-badge abc-${row.abc}">${row.abc}</i> by consumption value` : "—"}</b></div>`;

  const stats = md?.stats || {};
  const isDonor = plant === "1100";
  const coverage = isDonor ? (donorQty ? "Donor" : "0") : `${row.cover_days ?? "—"} days`;
  $("#material-metrics").innerHTML = [
    metric("", "Days of coverage", coverage, row.safety ? `Safety stock ${nf.format(row.safety)} ${row.meins}` : `Safety stock 0 ${row.meins} — none maintained`),
    metric("", "Days on hand", stats.days_on_hand == null || isDonor ? "—" : `${stats.days_on_hand} days`, `${nf.format(displayedStock)} ${row.meins} on hand at ${plantName[plant]}`),
    metric("", "Inbound transactions", nf.format(stats.inbound_tx ?? 0), `Δ to outbound = ${(stats.inbound_tx ?? 0) - (stats.outbound_tx ?? 0)} · ${nf.format(stats.inbound_units ?? 0)} ${row.meins} arriving`),
    metric("", "Outbound transactions", nf.format(stats.outbound_tx ?? 0), `${nf.format(stats.outbound_units ?? 0)} ${row.meins} planned consumption`),
    metric("", "Units on open POs", `${nf.format(stats.open_po_units ?? 0)} ${row.meins}`, `Across ${stats.open_po_count ?? 0} open purchase order${(stats.open_po_count ?? 0) === 1 ? "" : "s"}${md?.lead_time?.next_po ? ` · next ${md.lead_time.next_po}` : ""}`),
    metric("", "Average daily consumption", `${nf.format(stats.avg_daily_consumption ?? 0)} ${row.meins}`, row.min_projected < 0 ? `Minimum projected ${nf.format(row.min_projected)} — shortage in horizon` : `Minimum projected ${nf.format(row.min_projected)} stays above zero`),
  ].join("");

  const primaryRec = md?.recommendations?.[0];
  $("#material-ai-note").textContent = primaryRec?.title || "No immediate action is required for this material.";
  renderOtherLocations(row, md);
  renderAsnTracker(row, md);
  renderMaterialRecommendation(md);
  renderDaily(row, md);
  renderBomTab(row, md);
  renderPlanVsActual(row, md);
  renderPipeline(row, md);
  requestAnimationFrame(() => drawInventoryChart(row));
}

function renderOtherLocations(row, md) {
  const donor = app.network?.warehouse?.stock?.find((stock) => stock.matnr === row.matnr);
  const delivery = md?.lead_time;
  const locations = [];
  (md?.asns || []).forEach((asn) => locations.push({
    name: `In transit · ${asn.asn_id}`,
    sub: `${asn.carrier} · PO ${asn.ebeln} · ETA ${fmtDate(asn.eta)}${md?.asn_cover?.asn_id === asn.asn_id ? " · covers the projected dip ✓" : ""}`,
    qty: asn.qty, action: "ASN",
  }));
  if (donor) locations.push({ name: "Nashik plant depot", sub: "Plant 1100 · 3-day internal transit", qty: donor.qty, action: "Transfer" });
  if (delivery?.next_delivery_qty) locations.push({ name: delivery.supplier, sub: `PO ${delivery.next_po} · arrives ${fmtDate(delivery.next_delivery)}`, qty: delivery.next_delivery_qty, action: "Inbound" });
  $("#other-locations").innerHTML = locations.length ? locations.map((loc) => `<div class="location-row ${loc.action === "ASN" ? "asn" : ""}"><div><strong>${escapeHtml(loc.name)}</strong><small>${escapeHtml(loc.sub)}</small></div><b>${nf.format(loc.qty)} ${escapeHtml(row.meins)}</b><span class="status-pill ${loc.action === "ASN" ? "status-ok" : loc.action === "Transfer" ? "status-excess" : "status-healthy"}">${loc.action}</span></div>`).join("") : `<div class="empty-state">No transferable stock or confirmed inbound supply found.</div>`;
}

const datsDate = (d) => d && String(d).length === 8
  ? new Date(Date.UTC(+d.slice(0, 4), +d.slice(4, 6) - 1, +d.slice(6, 8))) : null;

function renderAsnTracker(row, md) {
  const asns = md?.asns || [];
  $("#asn-count").textContent = `${asns.length} in transit`;
  if (!asns.length) {
    $("#asn-tracker").innerHTML = `<div class="empty-state">No advance shipping notices are active for this material. New ASNs appear here the moment a supplier confirms dispatch.</div>`;
    return;
  }
  const today = datsDate(app.data?.inventory?.as_of) || new Date();
  $("#asn-tracker").innerHTML = asns.map((asn) => {
    const ordered = datsDate(asn.ordered), eta = datsDate(asn.eta);
    let pct = 50;
    if (ordered && eta && eta > ordered) {
      pct = Math.round(100 * (today - ordered) / (eta - ordered));
    }
    const arriving = eta && eta <= today;
    pct = arriving ? 97 : Math.min(92, Math.max(8, pct));
    const covers = md?.asn_cover?.asn_id === asn.asn_id;
    const chip = covers ? `<span class="status-pill status-ok">✓ Covers the projected dip</span>`
      : arriving ? `<span class="status-pill status-healthy">Arriving today</span>`
      : `<span class="status-pill status-supply_late" style="background:var(--blue-soft);color:var(--blue)">In transit</span>`;
    return `<div class="asn-row ${covers ? "covers" : ""}">
      <div class="asn-id"><strong>${escapeHtml(asn.asn_id)}</strong><small>${escapeHtml(asn.carrier)}${asn.supplier ? ` · ${escapeHtml(asn.supplier)}` : ""}</small><small>PO ${escapeHtml(asn.ebeln)}</small></div>
      <div class="asn-progress">
        <div class="asn-track"><i style="width:${pct}%"></i><span class="asn-truck" style="left:${pct}%">▶</span></div>
        <div class="asn-milestones"><span><b>Ordered</b>${asn.ordered ? fmtDate(asn.ordered, true) : "—"}</span><span><b>In transit</b>${pct}% of the way</span><span><b>ETA</b>${fmtDate(asn.eta, true)}</span></div>
      </div>
      <div class="asn-meta"><strong>${nf.format(asn.qty)} ${escapeHtml(row.meins)}</strong>${chip}</div>
    </div>`;
  }).join("");
}

function renderMaterialRecommendation(md) {
  const host = $("#material-recommendation");
  if (!md?.recommendations?.length) {
    host.innerHTML = `<div class="empty-state">No recommendation available.</div>`;
    return;
  }
  host.innerHTML = md.recommendations.slice(0, 2).map((rec) => `<article class="recommendation-card"><span class="priority-pill priority-${escapeHtml(rec.priority)}">${escapeHtml(rec.priority)} · ${escapeHtml(rec.source.replaceAll("_", " "))}</span><h4>${escapeHtml(rec.title)}</h4><p>${escapeHtml(rec.reason.split("\n")[0])}</p><div class="rec-meta"><span>${escapeHtml(rec.confidence)} confidence</span><span>Owner · ${escapeHtml(rec.owner)}</span></div></article>`).join("");
}

function renderDaily(row, md) {
  const daily = row.daily_7 || [];
  const firstShort = daily.find((point) => point.b < 0);
  $("#daily-brief-title").textContent = firstShort ? `Shortage active from ${fmtDate(firstShort.d)}` : "Today’s inventory plan is covered";
  $("#daily-brief-copy").textContent = firstShort
    ? `Planned demand pushes balance below zero. ${md?.recommendations?.[0]?.title || "Planner intervention is required."}`
    : `${nf.format(row.stock)} ${row.meins} on hand covers the near-term production plan; monitor confirmed receipts and WIP consumption.`;
  const elements = (md?.elements || []).filter((el) => el.DELKZ !== "SH");
  if (!elements.length) {
    $("#daily-head").innerHTML = "";
    $("#daily-body").innerHTML = `<tr><td><div class="empty-state">No MRP movements found for this selection.</div></td></tr>`;
    return;
  }
  // pivot: one column per plan date, one row per measure
  const dates = [];
  const byDate = new Map();
  elements.forEach((el) => {
    const d = el.DAT00;
    if (!byDate.has(d)) { byDate.set(d, { stock: null, receipts: 0, demand: 0, refs: [], srcs: [], balance: 0 }); dates.push(d); }
    const g = byDate.get(d);
    const qty = Number(el.MNG01) || 0;
    const label = elementLabel[el.DELKZ] || el.DELKZ_TEXT || el.DELKZ;
    if (el.DELKZ === "WB") g.stock = qty;
    else if (qty > 0) { g.receipts += qty; g.refs.push(`${label} ${el.DELNR || ""}: +${nf.format(qty)}`); }
    else if (qty < 0) { g.demand += qty; g.srcs.push(`${el.DEMAND_SOURCE || label}${el.DELNR ? ` (${el.DELNR})` : ""}: ${nf.format(qty)}`); }
    g.balance = Number(el.MNG02) || 0;   // last element of the day = end-of-day balance
  });
  $("#daily-head").innerHTML = `<tr><th class="measure">Plan measure</th>${dates.map((d) => `<th class="num">${fmtDate(d, true)}</th>`).join("")}</tr>`;
  const cells = (fn) => dates.map((d) => fn(byDate.get(d))).join("");
  $("#daily-body").innerHTML = [
    `<tr><td class="measure"><strong>Planned receipts</strong><br><small>POs, transfers &amp; production input</small></td>${cells((g) => `<td class="num" title="${escapeHtml(g.refs.join("\n") || (g.stock != null ? "Opening stock on hand" : "No receipts"))}">${g.stock != null ? `<span class="pivot-open">${nf.format(g.stock)} open</span>` : g.receipts ? `<strong class="pivot-in">+${nf.format(g.receipts)}</strong>` : "—"}</td>`)}</tr>`,
    `<tr><td class="measure"><strong>Consumption / WIP</strong><br><small>Production requirements per plan</small></td>${cells((g) => `<td class="num" title="${escapeHtml(g.srcs.join("\n") || "No planned consumption")}">${g.demand ? `<strong class="pivot-out">${nf.format(g.demand)}</strong>` : "—"}</td>`)}</tr>`,
    `<tr><td class="measure"><strong>Net movement</strong><br><small>Receipts minus consumption</small></td>${cells((g) => { const net = g.stock != null ? g.stock + g.receipts + g.demand : g.receipts + g.demand; return `<td class="num">${net > 0 ? "+" : ""}${nf.format(net)}</td>`; })}</tr>`,
    `<tr class="pivot-balance"><td class="measure"><strong>Projected balance</strong><br><small>End of day</small></td>${cells((g) => `<td class="num"><strong class="${g.balance < 0 ? "text-danger" : ""}">${nf.format(g.balance)}</strong></td>`)}</tr>`,
    `<tr><td class="measure"><strong>Status</strong><br><small>Against ${row.safety ? `safety stock ${nf.format(row.safety)}` : "zero"}</small></td>${cells((g) => `<td class="num"><span class="status-pill status-${g.balance < 0 ? "short" : row.safety && g.balance < row.safety ? "buffer" : "ok"}">${g.balance < 0 ? "Shortage" : row.safety && g.balance < row.safety ? "Buffer" : "Covered"}</span></td>`)}</tr>`,
  ].join("");
}

// ---------------------------------------------------------------- BOM explosion tab

const mtartLabel = { FERT: "Vehicle", HALB: "Assembly", ROH: "Bought-in" };
const trunc = (s, n) => (s.length > n ? s.slice(0, n - 1) + "…" : s);

function bomLink(matnr, name) {
  const known = (app.data?.inventory?.rows || []).some((r) => r.matnr === matnr);
  return known ? `<button class="bom-jump" data-bom-jump="${escapeHtml(matnr)}">${escapeHtml(name)}</button>` : escapeHtml(name);
}

const BOM_NODE_STYLE = {
  ROOT: { fill: "#fff0ea", stroke: "#e85a30" },
  HALB: { fill: "#f3efff", stroke: "#7356b7" },
  FERT: { fill: "#edf3ff", stroke: "#2f66d0" },
  ROH:  { fill: "#edf8f2", stroke: "#27845b" },
};

function bomGraphSvg(row, hierarchy, components) {
  // collect nodes and edges; components fan in from the left, vehicles always
  // land in the final column on the right
  const nodes = new Map();
  const edges = [];
  nodes.set(row.matnr, { matnr: row.matnr, name: row.name, mtart: row.mtart, col: 0, root: true });
  let maxMid = 0, maxDown = 0;
  const walk = (parentId, list, depth) => {
    list.forEach((n) => {
      if (!nodes.has(n.matnr)) {
        nodes.set(n.matnr, { matnr: n.matnr, name: n.name, mtart: n.mtart,
          col: n.mtart === "FERT" ? Infinity : depth, weekly: n.weekly_build || 0 });
        if (n.mtart !== "FERT") maxMid = Math.max(maxMid, depth);
      }
      edges.push({ from: parentId, to: n.matnr, qty: n.qty_per });
      walk(n.matnr, n.children || [], depth + 1);
    });
  };
  walk(row.matnr, hierarchy, 1);
  const walkDown = (parentId, list, depth) => {
    list.forEach((n) => {
      if (!nodes.has(n.matnr)) {
        nodes.set(n.matnr, { matnr: n.matnr, name: n.name, mtart: n.mtart,
          col: -depth, supplier: n.supplier || "" });
        maxDown = Math.max(maxDown, depth);
      }
      edges.push({ from: n.matnr, to: parentId, qty: n.qty_per });
      walkDown(n.matnr, n.children || [], depth + 1);
    });
  };
  walkDown(row.matnr, components || [], 1);
  const fertCol = maxMid + 1;
  nodes.forEach((n) => {
    if (n.col === Infinity) n.col = fertCol;
    n.col += maxDown;
  });

  // layout: fixed-width columns, nodes stacked per column
  const NW = 224, NH = 48, GX = 120, GY = 16, PAD = 8;
  const cols = [];
  nodes.forEach((n) => { (cols[n.col] ||= []).push(n); });
  const maxRows = Math.max(...cols.map((c) => (c || []).length));
  const height = PAD * 2 + maxRows * NH + (maxRows - 1) * GY;
  const width = PAD * 2 + cols.length * NW + (cols.length - 1) * GX;
  cols.forEach((list, ci) => {
    const colH = list.length * NH + (list.length - 1) * GY;
    list.forEach((n, i) => {
      n.x = PAD + ci * (NW + GX);
      n.y = PAD + (height - 2 * PAD - colH) / 2 + i * (NH + GY);
    });
  });

  const paths = edges.map((e) => {
    const a = nodes.get(e.from), b = nodes.get(e.to);
    const x1 = a.x + NW, y1 = a.y + NH / 2, x2 = b.x, y2 = b.y + NH / 2;
    const mx = (x1 + x2) / 2;
    const lx = x2 - 34, ly = y2 - (y2 >= y1 ? 8 : -14);
    return `<path d="M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}" fill="none" stroke="#c9c7c5" stroke-width="1.5"/>
      <circle cx="${x2}" cy="${y2}" r="3" fill="#c9c7c5"/>
      <g><rect x="${lx - 4}" y="${ly - 10}" width="34" height="14" rx="7" fill="#ffffff" stroke="#e6e5e5"/>
      <text x="${lx + 13}" y="${ly}" text-anchor="middle" font-size="9" font-weight="700" fill="#5e5d62">${nf.format(e.qty)}×</text></g>`;
  }).join("");

  const boxes = [...nodes.values()].map((n) => {
    const st = n.root ? BOM_NODE_STYLE.ROOT : (BOM_NODE_STYLE[n.mtart] || BOM_NODE_STYLE.ROH);
    const kind = n.root ? "This material" : mtartLabel[n.mtart] || n.mtart;
    const sub = n.mtart === "FERT" && n.weekly ? `${n.matnr} · ${nf.format(n.weekly)}/wk build`
      : n.supplier ? `${n.matnr} · ${trunc(n.supplier, 22)}` : n.matnr;
    const known = (app.data?.inventory?.rows || []).some((r) => r.matnr === n.matnr);
    return `<g ${known && !n.root ? `data-bom-jump="${escapeHtml(n.matnr)}" style="cursor:pointer"` : ""}>
      <title>${escapeHtml(n.name)} · ${escapeHtml(sub)}</title>
      <rect x="${n.x}" y="${n.y}" width="${NW}" height="${NH}" rx="10" fill="${st.fill}" stroke="${st.stroke}" stroke-width="${n.root ? 1.6 : 1.2}"/>
      <text x="${n.x + 12}" y="${n.y + 19}" font-size="11" font-weight="700" fill="#1d1d1f">${escapeHtml(trunc(n.name, 30))}</text>
      <text x="${n.x + 12}" y="${n.y + 35}" font-size="9" fill="#5e5d62">${escapeHtml(sub)}</text>
      <text x="${n.x + NW - 10}" y="${n.y + 19}" text-anchor="end" font-size="8" font-weight="800" letter-spacing=".06em" fill="${st.stroke}">${escapeHtml(kind.toUpperCase())}</text>
    </g>`;
  }).join("");

  return `<div class="bom-graph-wrap"><svg viewBox="0 0 ${width} ${height}" role="img"
    aria-label="Where-used graph for ${escapeHtml(row.name)}" style="width:100%;max-width:${width}px;display:block;margin:14px auto 4px;font-family:inherit">
    ${paths}${boxes}</svg>
    <p class="bom-graph-caption">Each edge reads left to right: <b>n×</b> is how many of this part one unit of the target needs. Click a node to open it.</p></div>`;
}

function renderBomTab(row, md) {
  const bom = md?.bom || { components: [], parents: [] };
  const models = md?.used_in_models || [];
  const weeklyReq = models.reduce((sum, m) => sum + (m.qty_per_vehicle || 0) * (m.weekly_build || 0), 0);
  const isVehicle = row.mtart === "FERT";
  const aggParents = bom.parents.filter((p) => p.mtart === "HALB");
  const fertParents = bom.parents.filter((p) => p.mtart === "FERT");

  $("#bom-chips").innerHTML = [
    metric("⛟", "Vehicle models fed", isVehicle ? "1" : nf.format(models.length),
      isVehicle ? "This material is a finished vehicle" : models.length ? `${models.slice(0, 2).map((m) => m.name).join(", ")}${models.length > 2 ? ` +${models.length - 2} more` : ""}` : "Not fitted in any current model"),
    metric("⚙", "Direct assemblies", nf.format(aggParents.length + fertParents.length),
      bom.parents.length ? bom.parents.slice(0, 2).map((p) => p.name).join(", ") + (bom.parents.length > 2 ? ` +${bom.parents.length - 2}` : "") : isVehicle ? "Top of the BOM — nothing builds on it" : "No parent BOM found"),
    metric("▦", "Weekly requirement", isVehicle ? `${nf.format(row.weekly_build || Math.round((md?.stats?.outbound_units || 0) / 8))} ${row.meins}` : `${nf.format(Math.round(weeklyReq))} ${row.meins}`,
      "Driven by the committed weekly build program"),
    metric("⌗", "Components below", nf.format(bom.components.length),
      bom.components.length ? "Direct BOM lines — full tree in the structure below" : "Purchased part — nothing below it"),
  ].join("");

  // full BOM graph: components fan in from the left, this material in the
  // middle, assemblies and vehicles on the right
  const hierarchy = bom.where_used || [];
  const countNodes = (nodes) => nodes.reduce((sum, n) => sum + 1 + countNodes(n.children || []), 0);
  const nUp = countNodes(hierarchy), nDown = countNodes(bom.components || []);
  $("#bom-hierarchy-count").textContent =
    `${nUp} parent${nUp === 1 ? "" : "s"} · ${nDown} component${nDown === 1 ? "" : "s"}`;
  $("#bom-hierarchy").innerHTML = hierarchy.length || bom.components.length
    ? bomGraphSvg(row, hierarchy, bom.components)
    : `<div class="empty-state">This material is not consumed by any current BOM — it does not feed a vehicle today. That idle status is exactly what the Rebalance Agent's dead-stock radar tracks.</div>`;

  // models table
  $("#bom-models-card").hidden = !models.length;
  $("#bom-models-count").textContent = `${models.length} model${models.length === 1 ? "" : "s"}`;
  if (models.length) {
    $("#bom-models-head").innerHTML = `<tr><th>Vehicle model</th><th class="num">Qty per vehicle</th><th>Assembly path</th><th class="num">Weekly build</th><th class="num">Weekly need of this part</th><th>Dispatch yards</th></tr>`;
    $("#bom-models-body").innerHTML = models.map((m) => `<tr>
      <td><strong>${bomLink(m.matnr, m.name)}</strong><br><small>${escapeHtml(m.matnr)}</small></td>
      <td class="num"><strong>${nf.format(m.qty_per_vehicle)}</strong> ${escapeHtml(row.meins)}</td>
      <td>${m.via?.length ? escapeHtml(m.via.join(" → ")) : `<span class="status-pill status-healthy">Direct fit</span>`}</td>
      <td class="num">${nf.format(m.weekly_build)} veh</td>
      <td class="num"><strong>${nf.format(Math.round((m.qty_per_vehicle || 0) * (m.weekly_build || 0)))}</strong> ${escapeHtml(row.meins)}</td>
      <td><small>${escapeHtml((m.customers || []).join(", ") || "—")}</small></td>
    </tr>`).join("");
  }

  // downward component structure (purchased parts have none — hide the card)
  const compCard = $("#bom-components-card");
  compCard.hidden = !bom.components.length;
  const renderNode = (n, depth) => `<div class="bom-node" style="--depth:${depth}">
      <span class="bom-qty">${nf.format(n.qty_per)}×</span>
      <div class="bom-node-copy"><strong>${bomLink(n.matnr, n.name)}</strong><small>${escapeHtml(n.matnr)}${n.supplier ? ` · ${escapeHtml(n.supplier)}` : ""}</small></div>
      <span class="mtart-badge mtart-${escapeHtml(n.mtart)}">${escapeHtml(mtartLabel[n.mtart] || n.mtart)}</span>
      <b class="bom-stock">${nf.format(n.stock)} ${escapeHtml(n.meins)} on hand</b>
    </div>${(n.children || []).map((c) => renderNode(c, depth + 1)).join("")}`;
  $("#bom-components").innerHTML = bom.components.length
    ? `<div class="bom-tree">${bom.components.map((c) => renderNode(c, 0)).join("")}</div>`
    : `<div class="empty-state">Purchased part — it arrives finished from the supplier, so there is no component structure below it.</div>`;

  $$('[data-bom-jump]', $("#page-material")).forEach((b) => b.addEventListener("click", () => {
    loadMaterial(b.dataset.bomJump);
  }));
}

// ---------------------------------------------------------------- planned vs actual tab

function varianceChip(delta) {
  if (delta == null) return `<span class="status-pill">—</span>`;
  if (delta < 0) return `<span class="status-pill status-ok">${nf.format(-delta)} d early</span>`;
  if (delta === 0) return `<span class="status-pill status-ok">On time</span>`;
  if (delta <= 2) return `<span class="status-pill status-buffer">+${nf.format(delta)} d late</span>`;
  return `<span class="status-pill status-short">+${nf.format(delta)} d late</span>`;
}

function renderPlanVsActual(row, md) {
  const pva = md?.plan_vs_actual;
  const s = pva?.summary || {};
  const production = pva?.mode === "production";
  $("#pva-score-title").textContent = production ? "Assembly line scorecard" : "Supplier scorecard";
  $("#pva-score-sub").textContent = production
    ? "Planned in-house cycle time versus what the shop floor actually achieves."
    : "Planned lead time in SAP versus what each supplier actually delivers.";
  $("#pva-hist-title").textContent = production ? "Completed production orders · plan vs actual" : "Receipt history · promise vs delivery";
  $("#pva-hist-sub").textContent = production
    ? "Each finished order against the completion date the plan promised."
    : "Each goods receipt against the schedule-line date the supplier committed to.";
  $("#pva-receipt-count").textContent = `${s.receipts || 0} ${production ? "orders" : "receipts"}`;
  $("#pva-chart-card").hidden = !s.receipts;
  $("#pva-chart-title").textContent = production ? "Cycle time · planned vs actual" : "Lead time · planned vs actual";
  $("#pva-chart-sub").textContent = production
    ? "Each completed order's start-to-finish days against the planned cycle."
    : "Each receipt's actual lead time against the planning value in SAP.";
  $("#pva-legend-actual").textContent = production ? "Actual cycle time" : "Actual lead time";
  $("#pva-legend-planned").textContent = production ? "Planned · DZEIT" : "Planned · PLIFZ";
  if (!s.receipts) {
    const note = s.beskz === "F"
      ? "No goods-receipt history yet for this material — the scorecard fills in as deliveries land."
      : "No completed production orders yet for this material — plan adherence fills in as the line delivers.";
    $("#pva-metrics").innerHTML = "";
    $("#pva-suppliers").innerHTML = `<div class="empty-state">${note}</div>`;
    $("#pva-head").innerHTML = "";
    $("#pva-body").innerHTML = `<tr><td><div class="empty-state">Nothing to compare yet.</div></td></tr>`;
    return;
  }
  const varNote = s.actual_days != null && s.planned_days
    ? (s.actual_days > s.planned_days ? `${nf.format(Math.round((s.actual_days - s.planned_days) * 10) / 10)} days slower than the master data plans` : production ? "Within the planned cycle" : "Within the planned lead time")
    : "";
  $("#pva-metrics").innerHTML = production ? [
    metric("◷", "Planned cycle time", `${nf.format(s.planned_days)} days`, "DZEIT — in-house production time in SAP"),
    metric("⚑", "Actual cycle time", s.actual_days == null ? "—" : `${nf.format(s.actual_days)} days`, `Median start→finish across ${s.receipts} completed orders${varNote ? ` · ${varNote}` : ""}`),
    metric("✓", "On-schedule finishes", s.on_time_pct == null ? "—" : `${s.on_time_pct}%`, "Finished on or before the planned order finish date"),
    metric("▤", "Quantity fill", s.fill_pct == null ? "—" : `${s.fill_pct}%`, `${nf.format(s.qty_received)} of ${nf.format(s.qty_planned)} ${row.meins} delivered to stock`),
  ].join("") : [
    metric("◷", "Planned lead time", `${nf.format(s.planned_days)} days`, "PLIFZ — what SAP plans purchases with"),
    metric("⚑", "Actual lead time", s.actual_days == null ? "—" : `${nf.format(s.actual_days)} days`, `Median across ${s.receipts} receipts${varNote ? ` · ${varNote}` : ""}`),
    metric("✓", "On-time delivery", s.on_time_pct == null ? "—" : `${s.on_time_pct}%`, "Received on or before the promised schedule-line date"),
    metric("▤", "Quantity fill", s.fill_pct == null ? "—" : `${s.fill_pct}%`, `${nf.format(s.qty_received)} of ${nf.format(s.qty_planned)} ${row.meins} received`),
  ].join("");

  const suppliers = pva.suppliers || [];
  const maxDays = Math.max(1, ...suppliers.flatMap((v) => [v.planned_days || 0, v.actual_days || 0]));
  $("#pva-suppliers").innerHTML = suppliers.map((v) => {
    const tone = v.on_time_pct == null ? "buffer" : v.on_time_pct >= 90 ? "ok" : v.on_time_pct >= 75 ? "buffer" : "short";
    const late = v.variance_days != null && v.variance_days > 2;
    return `<div class="pva-supplier">
      <div class="pva-supplier-id"><strong>${escapeHtml(v.supplier)}</strong><small>${production ? `Plant ${escapeHtml(v.lifnr)} · ${v.receipts} orders` : `${escapeHtml(v.lifnr)} · ${v.receipts} receipts`} · last ${fmtDate(v.last_receipt)}</small></div>
      <div class="pva-bars">
        <div class="pva-bar-row"><span>Planned</span><div class="pva-bar"><i class="planned" style="width:${Math.round(100 * (v.planned_days || 0) / maxDays)}%"></i></div><b>${nf.format(v.planned_days)} d</b></div>
        <div class="pva-bar-row"><span>Actual</span><div class="pva-bar"><i class="actual ${late ? "late" : ""}" style="width:${Math.round(100 * (v.actual_days || 0) / maxDays)}%"></i></div><b>${v.actual_days == null ? "—" : `${nf.format(v.actual_days)} d`}</b></div>
      </div>
      <div class="pva-supplier-meta">
        <span class="status-pill status-${tone}">${v.on_time_pct == null ? "No dated receipts" : `${v.on_time_pct}% on time`}</span>
        <small>${nf.format(v.qty_received)} of ${nf.format(v.qty_planned)} ${escapeHtml(row.meins)} delivered</small>
      </div>
    </div>`;
  }).join("");

  $("#pva-head").innerHTML = production
    ? `<tr><th>Production order</th><th>Line</th><th>Started</th><th>Planned finish</th><th>Finished</th><th>On schedule?</th><th class="num">Qty planned → delivered</th></tr>`
    : `<tr><th>Purchase order</th><th>Supplier</th><th>Ordered</th><th>Promised</th><th>Received</th><th>Promise kept?</th><th class="num">Qty ordered → received</th></tr>`;
  $("#pva-body").innerHTML = (pva.receipts || []).map((r) => `<tr>
    <td><strong>${escapeHtml(r.ebeln)}</strong></td>
    <td><small>${escapeHtml(r.supplier)}</small></td>
    <td>${r.ordered ? fmtDate(r.ordered) : "—"}</td>
    <td>${r.promised ? fmtDate(r.promised) : "—"}</td>
    <td><strong>${r.received ? fmtDate(r.received) : "—"}</strong></td>
    <td>${varianceChip(r.delta_days)}</td>
    <td class="num">${nf.format(r.qty_planned)} → <strong>${nf.format(r.qty_received)}</strong> ${escapeHtml(row.meins)}</td>
  </tr>`).join("");
  requestAnimationFrame(() => drawPvaChart(row, md));
}

function drawPvaChart(row, md, hoverIdx = null) {
  const canvas = $("#pva-chart");
  if (!canvas || !$("#material-pva").classList.contains("active")) return;
  const pva = md?.plan_vs_actual;
  const planned = pva?.summary?.planned_days || 0;
  const pts = [...(pva?.receipts || [])]
    .filter((r) => r.lead_days != null)
    .sort((a, b) => (a.ordered || "").localeCompare(b.ordered || ""));
  app._pvaMeta = { pts, planned, production: pva?.mode === "production" };
  const rect = canvas.getBoundingClientRect();
  if (!rect.width || !pts.length) return;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = rect.width * ratio;
  canvas.height = 220 * ratio;
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);
  const w = rect.width, h = 220, pad = { l: 40, r: 18, t: 16, b: 28 };
  const values = pts.map((p) => p.lead_days).concat(planned ? [planned] : []);
  let min = Math.min(...values, 0), max = Math.max(...values);
  const range = Math.max(1, max - min);
  min = Math.max(0, min - range * .15); max += range * .15;
  const x = (i) => pad.l + (pts.length === 1 ? .5 : i / (pts.length - 1)) * (w - pad.l - pad.r);
  const y = (v) => pad.t + (max - v) / (max - min) * (h - pad.t - pad.b);
  ctx.font = "9px Satoshi, sans-serif";
  ctx.fillStyle = "#929097"; ctx.strokeStyle = "#ecebeb"; ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const val = max - ((max - min) * i / 4);
    ctx.beginPath(); ctx.moveTo(pad.l, y(val)); ctx.lineTo(w - pad.r, y(val)); ctx.stroke();
    ctx.fillText(`${Math.round(val)}d`, 4, y(val) + 3);
  }
  if (planned) {
    ctx.strokeStyle = "#b86b14"; ctx.lineWidth = 2; ctx.setLineDash([5, 4]);
    ctx.beginPath(); ctx.moveTo(pad.l, y(planned)); ctx.lineTo(w - pad.r, y(planned)); ctx.stroke();
    ctx.setLineDash([]);
  }
  ctx.strokeStyle = "#2f66d0"; ctx.lineWidth = 2; ctx.lineJoin = "round"; ctx.lineCap = "round";
  ctx.beginPath();
  pts.forEach((p, i) => i ? ctx.lineTo(x(i), y(p.lead_days)) : ctx.moveTo(x(i), y(p.lead_days)));
  ctx.stroke();
  pts.forEach((p, i) => {
    ctx.fillStyle = "#2f66d0";
    ctx.beginPath(); ctx.arc(x(i), y(p.lead_days), 3.5, 0, Math.PI * 2); ctx.fill();
    ctx.strokeStyle = "#ffffff"; ctx.lineWidth = 1.5;
    ctx.beginPath(); ctx.arc(x(i), y(p.lead_days), 3.5, 0, Math.PI * 2); ctx.stroke();
  });
  // selective direct labels: only the worst receipt gets its number
  const worst = pts.reduce((a, b) => (b.lead_days > a.lead_days ? b : a), pts[0]);
  const wi = pts.indexOf(worst);
  ctx.fillStyle = "#1d1d1f"; ctx.textAlign = "center"; ctx.font = "700 9px Satoshi, sans-serif";
  ctx.fillText(`${worst.lead_days}d`, x(wi), y(worst.lead_days) - 8);
  ctx.font = "9px Satoshi, sans-serif"; ctx.fillStyle = "#929097";
  [...new Set([0, Math.floor((pts.length - 1) / 2), pts.length - 1])].forEach((i) =>
    ctx.fillText(fmtDate(pts[i].received || pts[i].ordered, true), x(i), h - 9));
  ctx.textAlign = "left";
  if (hoverIdx != null && pts[hoverIdx]) {
    const hx = x(hoverIdx), hy = y(pts[hoverIdx].lead_days);
    ctx.strokeStyle = "#5e5d62"; ctx.setLineDash([3, 3]); ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(hx, pad.t); ctx.lineTo(hx, h - pad.b); ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = "#2f66d0";
    ctx.beginPath(); ctx.arc(hx, hy, 5, 0, Math.PI * 2); ctx.fill();
    ctx.strokeStyle = "#ffffff"; ctx.lineWidth = 1.6;
    ctx.beginPath(); ctx.arc(hx, hy, 5, 0, Math.PI * 2); ctx.stroke();
  }
}

function pvaChartHover(evt) {
  const canvas = $("#pva-chart");
  const tip = $("#pva-chart-tip");
  const meta = app._pvaMeta;
  if (!canvas || !tip || !meta?.pts?.length) return;
  const rect = canvas.getBoundingClientRect();
  const padL = 40, padR = 18;
  const frac = (evt.clientX - rect.left - padL) / Math.max(1, rect.width - padL - padR);
  const idx = Math.max(0, Math.min(meta.pts.length - 1, Math.round(frac * (meta.pts.length - 1))));
  const p = meta.pts[idx];
  const d = p.delta_days;
  const kept = d == null ? "" : d < 0 ? `${nf.format(-d)} d early` : d === 0 ? "On time"
    : `${nf.format(d)} d late`;
  const keptCls = d == null || d <= 0 ? "pos" : d <= 2 ? "" : "neg";
  tip.innerHTML = `<b>${meta.production ? "Order" : "PO"} ${escapeHtml(p.ebeln)}</b>
    <span>${meta.production ? "Line" : "Supplier"} <i>${escapeHtml(trunc(p.supplier || "—", 20))}</i></span>
    <span>${meta.production ? "Started" : "Ordered"} <i>${p.ordered ? fmtDate(p.ordered, true) : "—"}</i></span>
    <span>${meta.production ? "Planned finish" : "Promised"} <i>${p.promised ? fmtDate(p.promised, true) : "—"}</i></span>
    <span>${meta.production ? "Finished" : "Received"} <i>${p.received ? fmtDate(p.received, true) : "—"}</i></span>
    <span>Actual ${meta.production ? "cycle" : "lead"} <i>${nf.format(p.lead_days)} d</i></span>
    <span>Planned <i>${nf.format(meta.planned)} d</i></span>
    ${kept ? `<span>Promise kept? <i class="${keptCls}">${kept}</i></span>` : ""}
    <span>Qty <i>${nf.format(p.qty_planned)} → ${nf.format(p.qty_received)}</i></span>`;
  const xpx = padL + (idx / Math.max(1, meta.pts.length - 1)) * (rect.width - padL - padR);
  const flip = xpx > rect.width - 200;
  tip.style.left = `${canvas.offsetLeft + xpx + (flip ? -12 : 12)}px`;
  tip.style.transform = flip ? "translateX(-100%)" : "";
  tip.style.top = `${canvas.offsetTop + 10}px`;
  tip.hidden = false;
  if (app._pvaHoverIdx !== idx) {
    app._pvaHoverIdx = idx;
    drawPvaChart(selectedInventoryRow(), app.materialDetail, idx);
  }
}

// ---------------------------------------------------------------- POs & in transit tab

function renderPipeline(row, md) {
  const pipe = md?.pipeline || { pos: [], orders: [] };
  const asns = md?.asns || [];
  const inTransit = asns.reduce((sum, a) => sum + (a.qty || 0), 0);
  const onOrder = pipe.pos.reduce((sum, p) => sum + p.remaining, 0);
  const overdue = pipe.pos.filter((p) => p.overdue && p.status !== "in_transit").length;
  const value = pipe.pos.reduce((sum, p) => sum + (p.value_inr || 0), 0);
  $("#pipeline-metrics").innerHTML = [
    metric("▤", "Open purchase orders", nf.format(pipe.pos.length), pipe.pos.length ? `${fmtMoney(value)} still to receive` : "Nothing on order from suppliers"),
    metric("⛟", "Units on order", `${nf.format(onOrder)} ${row.meins}`, "Across all open PO schedule lines"),
    metric("➤", "In transit now", `${nf.format(inTransit)} ${row.meins}`, `${asns.length} shipment${asns.length === 1 ? "" : "s"} with an active ASN`),
    metric("⚠", "Overdue POs", nf.format(overdue), overdue ? "Promised date already behind the MRP run" : "Everything inside its promised window"),
  ].join("");

  $("#pipeline-po-count").textContent = `${pipe.pos.length} open`;
  $("#pipeline-pos").innerHTML = pipe.pos.length ? pipe.pos.map((p) => {
    const pct = p.qty ? Math.min(100, Math.round(100 * p.received / p.qty)) : 0;
    const chip = p.status === "in_transit"
      ? `<span class="status-pill status-ok">In transit · ETA ${fmtDate(p.asn.eta, true)}</span>`
      : p.status === "overdue"
        ? `<span class="status-pill status-short">Overdue · was due ${fmtDate(p.next_due, true)}</span>`
        : `<span class="status-pill status-healthy">Scheduled · due ${p.next_due ? fmtDate(p.next_due, true) : "—"}</span>`;
    return `<div class="po-row ${p.status}">
      <div class="po-id"><strong>PO ${escapeHtml(p.ebeln)}</strong><small>${escapeHtml(p.supplier)}${p.sto ? " · stock transfer" : ""}</small><small>Ordered ${p.ordered ? fmtDate(p.ordered) : "—"}${p.asn ? ` · ${escapeHtml(p.asn.carrier)} ${escapeHtml(p.asn.asn_id)}` : ""}</small></div>
      <div class="po-progress">
        <div class="po-track"><i style="width:${pct}%"></i></div>
        <small>${nf.format(p.received)} of ${nf.format(p.qty)} ${escapeHtml(row.meins)} received · <strong>${nf.format(p.remaining)} open</strong>${p.lines.length > 1 ? ` · ${p.lines.length} schedule lines` : ""}</small>
      </div>
      <div class="po-meta"><strong>${fmtMoney(p.value_inr)}</strong>${chip}</div>
    </div>`;
  }).join("") : `<div class="empty-state">${row.mtart === "ROH" ? "No open purchase orders — new POs raised from the agent's call appear here the moment they are released." : "This material is built in-house — supply arrives from the production orders below, not from suppliers."}</div>`;

  const orders = pipe.orders || [];
  $("#pipeline-orders-card").hidden = !orders.length;
  if (orders.length) {
    $("#pipeline-orders-head").innerHTML = `<tr><th>Order</th><th>Type</th><th>Start</th><th>Finish</th><th class="num">Quantity</th><th>Status</th></tr>`;
    $("#pipeline-orders-body").innerHTML = orders.map((o) => `<tr>
      <td><strong>${escapeHtml(o.ref)}</strong></td>
      <td>${o.kind === "production" ? "Production order" : "Planned order"}</td>
      <td>${o.start ? fmtDate(o.start) : "—"}</td>
      <td><strong>${o.finish ? fmtDate(o.finish) : "—"}</strong></td>
      <td class="num"><strong>${nf.format(o.qty)}</strong> ${escapeHtml(row.meins)}</td>
      <td>${o.kind === "production"
        ? `<span class="status-pill status-ok">Firmed · on the shop floor</span>`
        : `<span class="status-pill status-buffer">MRP proposal · not yet firmed</span>`}</td>
    </tr>`).join("");
  }
}

function drawInventoryChart(row, hoverIdx = null) {
  const canvas = $("#inventory-chart");
  if (!row || !canvas || !$("#material-overview").classList.contains("active")) return;
  const points = row.projection || [];
  const rect = canvas.getBoundingClientRect();
  if (!rect.width || !points.length) return;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = rect.width * ratio;
  canvas.height = 240 * ratio;
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);
  const w = rect.width, h = 240, pad = { l: 46, r: 18, t: 15, b: 30 };
  const showOOS = $("#oos-toggle")?.checked !== false;
  const values = points.map((p) => p.b).concat([row.safety || 0]).concat(showOOS ? [0] : []);
  let min = Math.min(...values), max = Math.max(...values);
  const range = Math.max(1, max - min);
  min -= range * .12; max += range * .12;
  const x = (i) => pad.l + (i / Math.max(1, points.length - 1)) * (w - pad.l - pad.r);
  const y = (v) => pad.t + (max - v) / (max - min) * (h - pad.t - pad.b);
  const xOfDate = (d) => {
    let best = 0;
    points.forEach((p, i) => { if (p.d <= d) best = i; });
    return x(best);
  };
  ctx.font = "9px Satoshi, sans-serif";
  ctx.fillStyle = "#929097";
  ctx.strokeStyle = "#ecebeb";
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const val = max - ((max - min) * i / 4);
    const yy = y(val);
    ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(w - pad.r, yy); ctx.stroke();
    ctx.fillText(nf.format(Math.round(val)), 2, yy + 3);
  }
  // planned receipt markers: purchase orders / transfers in blue, production in green
  const isCurrent = app.materialDetail?.header?.MATNR === row.matnr;
  (isCurrent ? app.materialDetail.elements || [] : []).forEach((el) => {
    if ((el.MNG01 || 0) <= 0 || !["BE", "U1", "BA", "PA", "FE"].includes(el.DELKZ)) return;
    const xx = xOfDate(el.DAT00);
    ctx.strokeStyle = ["BE", "U1", "BA"].includes(el.DELKZ) ? "#2f66d0" : "#27845b";
    ctx.lineWidth = 2;
    ctx.beginPath(); ctx.moveTo(xx, pad.t + 4); ctx.lineTo(xx, h - pad.b); ctx.stroke();
    ctx.lineWidth = 1;
  });
  if (showOOS) {
    if (min < 0) {
      ctx.fillStyle = "rgba(207,61,61,.055)";
      ctx.fillRect(pad.l, y(0), w - pad.l - pad.r, h - pad.b - y(0));
    }
    ctx.strokeStyle = "#cf3d3d"; ctx.setLineDash([3, 3]);
    ctx.beginPath(); ctx.moveTo(pad.l, y(0)); ctx.lineTo(w - pad.r, y(0)); ctx.stroke(); ctx.setLineDash([]);
  }
  if (row.safety) {
    ctx.strokeStyle = "#b86b14"; ctx.setLineDash([5, 4]);
    ctx.beginPath(); ctx.moveTo(pad.l, y(row.safety)); ctx.lineTo(w - pad.r, y(row.safety)); ctx.stroke(); ctx.setLineDash([]);
  }
  ctx.strokeStyle = "#e85a30"; ctx.lineWidth = 2.2; ctx.lineJoin = "round"; ctx.lineCap = "round";
  ctx.beginPath(); points.forEach((p, i) => i ? ctx.lineTo(x(i), y(p.b)) : ctx.moveTo(x(i), y(p.b))); ctx.stroke();
  points.forEach((p, i) => { if (p.b < 0) { ctx.fillStyle = "#cf3d3d"; ctx.beginPath(); ctx.arc(x(i), y(p.b), 3, 0, Math.PI * 2); ctx.fill(); } });
  const labelIndexes = [...new Set([0, Math.floor((points.length - 1) / 2), points.length - 1])];
  ctx.fillStyle = "#929097"; ctx.textAlign = "center";
  labelIndexes.forEach((i) => ctx.fillText(fmtDate(points[i].d, true), x(i), h - 9));
  ctx.textAlign = "left";
  if (hoverIdx != null && points[hoverIdx]) {
    const hx = x(hoverIdx), hy = y(points[hoverIdx].b);
    ctx.strokeStyle = "#5e5d62"; ctx.setLineDash([3, 3]); ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(hx, pad.t); ctx.lineTo(hx, h - pad.b); ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = points[hoverIdx].b < 0 ? "#cf3d3d" : "#e85a30";
    ctx.beginPath(); ctx.arc(hx, hy, 4.5, 0, Math.PI * 2); ctx.fill();
    ctx.strokeStyle = "#ffffff"; ctx.lineWidth = 1.6;
    ctx.beginPath(); ctx.arc(hx, hy, 4.5, 0, Math.PI * 2); ctx.stroke();
  }
}

function invChartHover(evt) {
  const canvas = $("#inventory-chart");
  const tip = $("#inv-chart-tip");
  const row = selectedInventoryRow();
  const points = row?.projection || [];
  if (!canvas || !tip || !points.length) return;
  const rect = canvas.getBoundingClientRect();
  const padL = 46, padR = 18;
  const frac = (evt.clientX - rect.left - padL) / Math.max(1, rect.width - padL - padR);
  const idx = Math.max(0, Math.min(points.length - 1, Math.round(frac * (points.length - 1))));
  const p = points[idx];
  const dayEls = (app.materialDetail?.elements || []).filter(
    (el) => el.DAT00 === p.d && !["WB", "SH"].includes(el.DELKZ));
  const receipts = dayEls.reduce((sum, el) => sum + Math.max(0, el.MNG01 || 0), 0);
  const consumption = dayEls.reduce((sum, el) => sum + Math.min(0, el.MNG01 || 0), 0);
  tip.innerHTML = `<b>${fmtDate(p.d)}</b>
    <span>Projected balance <i class="${p.b < 0 ? "neg" : ""}">${nf.format(p.b)} ${escapeHtml(row.meins)}</i></span>
    ${receipts ? `<span>Planned receipts <i class="pos">+${nf.format(receipts)}</i></span>` : ""}
    ${consumption ? `<span>Planned consumption <i>${nf.format(consumption)}</i></span>` : ""}
    <span>Safety stock <i>${nf.format(row.safety || 0)}</i></span>
    ${p.b < 0 ? `<span class="tip-note">Below zero — build lines starve here</span>`
      : row.safety && p.b < row.safety ? `<span class="tip-note">Inside the safety buffer</span>` : ""}`;
  const xpx = padL + (idx / Math.max(1, points.length - 1)) * (rect.width - padL - padR);
  const flip = xpx > rect.width - 190;
  tip.style.left = `${canvas.offsetLeft + xpx + (flip ? -12 : 12)}px`;
  tip.style.transform = flip ? "translateX(-100%)" : "";
  tip.style.top = `${canvas.offsetTop + 14}px`;
  tip.hidden = false;
  if (app._invHoverIdx !== idx) {
    app._invHoverIdx = idx;
    drawInventoryChart(row, idx);
  }
}

function openRecs() {
  return (app.data.supply?.recs || []).filter((r) => r.status === "open");
}

function radarRows() {
  const invByMatnr = Object.fromEntries((app.data.inventory.rows || []).map((r) => [r.matnr, r]));
  const seen = new Set();
  const out = [];
  // 1. plant-to-plant moves: one site holds what another site needs
  (app.data.supply?.recs || []).filter((r) => r.status === "open" && r.rtype === "transfer").forEach((rec) => {
    seen.add(rec.matnr);
    out.push({ matnr: rec.matnr, name: rec.mat_name, meins: rec.meins,
      site: plantName[rec.from_werks] || "Nashik plant depot", werks: rec.from_werks || "1100",
      qty: rec.qty, value: rec.value_inr, date: rec.need_by, date_label: "Needed at Chakan by",
      action: "Rebalance", tone: "healthy", row: invByMatnr[rec.matnr] });
  });
  // 2. excess against the plan target: liquidation candidates
  (app.data.inventory.rows || []).filter(hasExcess).forEach((row) => {
    if (seen.has(row.matnr)) return;
    seen.add(row.matnr);
    const info = excessInfo(row);
    out.push({ matnr: row.matnr, name: row.name, meins: row.meins,
      site: "Chakan vehicle plant", werks: "1000",
      qty: info.qty, value: info.value, date: info.date, date_label: "Surplus builds from",
      action: "Liquidate", tone: "excess", row });
  });
  // 3. dead orphans & slow movers with their dispositions
  (app.data?.control?.slow_dead?.items || []).forEach((x) => {
    if (seen.has(x.matnr)) return;
    seen.add(x.matnr);
    out.push({ matnr: x.matnr, name: x.name, meins: x.meins,
      site: "Chakan vehicle plant", werks: "1000",
      qty: x.stock, value: x.tied_value, date: x.last_receipt, date_label: "Last goods receipt",
      action: x.cls === "dead" ? x.rec_title : "Optimize",
      tone: x.cls === "dead" ? "short" : "buffer", row: invByMatnr[x.matnr], dead: x });
  });
  return out.sort((a, b) => (b.value || 0) - (a.value || 0));
}

function renderExcessAlerts() {
  const alerts = radarRows();
  $("#excess-alert-count").textContent = `${alerts.length} position${alerts.length === 1 ? "" : "s"}`;
  if (!alerts.some((a) => a.matnr === app.selectedExcess)) app.selectedExcess = alerts[0]?.matnr || "";
  $("#excess-body").innerHTML = alerts.length ? alerts.map((a) => `
    <tr class="excess-row ${a.matnr === app.selectedExcess ? "active" : ""}" data-excess="${escapeHtml(a.matnr)}">
      <td><strong>${escapeHtml(a.site)}</strong><br><small>Plant ${escapeHtml(a.werks)}</small></td>
      <td><strong>${escapeHtml(a.name)}</strong><br><small>${escapeHtml(a.matnr)}</small></td>
      <td class="num"><strong>${nf.format(a.qty)} ${escapeHtml(a.meins)}</strong></td>
      <td class="num"><strong>${fmtMoney(a.value)}</strong></td>
      <td>${a.date ? `<small class="date-label">${escapeHtml(a.date_label || "")}</small><br><strong>${fmtDate(a.date)}</strong>` : "—"}</td>
      <td><span class="status-pill status-${a.tone}">${escapeHtml(a.action)}</span></td>
    </tr>`).join("") : `<tr><td colspan="6"><div class="empty-state">Nothing needs rebalancing, liquidation, or disposition right now.</div></td></tr>`;
  $$('[data-excess]', $("#excess-body")).forEach((tr) => tr.addEventListener("click", () => {
    app.selectedExcess = tr.dataset.excess;
    const rec = (app.data.supply?.recs || []).find((r) => r.matnr === tr.dataset.excess && r.status === "open" && r.rtype !== "buy");
    const dead = (app.data?.control?.slow_dead?.items || []).find((x) => x.matnr === tr.dataset.excess);
    if (rec) { app.rebalanceTab = rec.rtype === "reduce" ? "liquidate" : "moves"; app.selectedRec = rec.rec_id; }
    else if (dead) {
      app.rebalanceTab = dead.cls === "dead" ? "liquidate" : "dead";
      if (dead.cls === "dead") app.selectedRec = dead.matnr; else app.selectedDead = dead.matnr;
    }
    renderRebalance();
  }));
  const selected = alerts.find((a) => a.matnr === app.selectedExcess);
  const chartAlert = selected?.row ? { row: selected.row, info: excessInfo(selected.row) } : null;
  $("#excess-chart-title").textContent = selected ? `${selected.name} · planned inventory` : "Planned inventory";
  requestAnimationFrame(() => drawExcessChart(chartAlert));
}

function drawExcessChart(alert, hoverIdx = null) {
  const canvas = $("#excess-chart");
  app._excessAlert = alert;
  if (!canvas || !$("#page-rebalance").classList.contains("active")) return;
  const rect = canvas.getBoundingClientRect();
  if (!rect.width) return;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = rect.width * ratio;
  canvas.height = 230 * ratio;
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);
  const points = alert?.row.projection || [];
  if (!points.length) { ctx.font = "11px Satoshi, sans-serif"; ctx.fillStyle = "#929097"; ctx.fillText("Select an excess alert to see its projection.", 20, 40); return; }
  const { row, info } = alert;
  const w = rect.width, h = 230, pad = { l: 46, r: 14, t: 14, b: 26 };
  const values = points.map((p) => p.b).concat([info.target || 0, row.safety || 0, 0]);
  let min = Math.min(...values), max = Math.max(...values);
  const range = Math.max(1, max - min);
  min -= range * .1; max += range * .1;
  const x = (i) => pad.l + (i / Math.max(1, points.length - 1)) * (w - pad.l - pad.r);
  const y = (v) => pad.t + (max - v) / (max - min) * (h - pad.t - pad.b);
  ctx.font = "9px Satoshi, sans-serif"; ctx.fillStyle = "#929097"; ctx.strokeStyle = "#ecebeb"; ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const val = max - ((max - min) * i / 4);
    ctx.beginPath(); ctx.moveTo(pad.l, y(val)); ctx.lineTo(w - pad.r, y(val)); ctx.stroke();
    ctx.fillText(nf.format(Math.round(val)), 2, y(val) + 3);
  }
  if (info.target != null) {
    // shade the zone above target — that inventory is working capital asleep
    ctx.fillStyle = "rgba(184,107,20,.06)";
    ctx.fillRect(pad.l, y(max), w - pad.l - pad.r, y(info.target) - y(max));
    ctx.strokeStyle = "#b86b14"; ctx.setLineDash([5, 4]);
    ctx.beginPath(); ctx.moveTo(pad.l, y(info.target)); ctx.lineTo(w - pad.r, y(info.target)); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle = "#b86b14"; ctx.fillText("Excess target", w - pad.r - 62, y(info.target) - 4);
  }
  if (row.safety) {
    ctx.strokeStyle = "#c9c7c5"; ctx.setLineDash([3, 3]);
    ctx.beginPath(); ctx.moveTo(pad.l, y(row.safety)); ctx.lineTo(w - pad.r, y(row.safety)); ctx.stroke(); ctx.setLineDash([]);
  }
  ctx.strokeStyle = "#2f66d0"; ctx.lineWidth = 2.2; ctx.lineJoin = "round"; ctx.lineCap = "round";
  ctx.beginPath(); points.forEach((p, i) => i ? ctx.lineTo(x(i), y(p.b)) : ctx.moveTo(x(i), y(p.b))); ctx.stroke();
  const labels = [...new Set([0, Math.floor((points.length - 1) / 2), points.length - 1])];
  ctx.fillStyle = "#929097"; ctx.textAlign = "center";
  labels.forEach((i) => ctx.fillText(fmtDate(points[i].d, true), x(i), h - 8));
  ctx.textAlign = "left";
  if (hoverIdx != null && points[hoverIdx]) {
    const hx = x(hoverIdx), hy = y(points[hoverIdx].b);
    ctx.strokeStyle = "#5e5d62"; ctx.setLineDash([3, 3]); ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(hx, pad.t); ctx.lineTo(hx, h - pad.b); ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = "#2f66d0";
    ctx.beginPath(); ctx.arc(hx, hy, 4.5, 0, Math.PI * 2); ctx.fill();
    ctx.strokeStyle = "#ffffff"; ctx.lineWidth = 1.6;
    ctx.beginPath(); ctx.arc(hx, hy, 4.5, 0, Math.PI * 2); ctx.stroke();
  }
}

function excessChartHover(evt) {
  const canvas = $("#excess-chart");
  const tip = $("#excess-chart-tip");
  const alert = app._excessAlert;
  const points = alert?.row?.projection || [];
  if (!canvas || !tip || !points.length) return;
  const rect = canvas.getBoundingClientRect();
  const padL = 46, padR = 14;
  const frac = (evt.clientX - rect.left - padL) / Math.max(1, rect.width - padL - padR);
  const idx = Math.max(0, Math.min(points.length - 1, Math.round(frac * (points.length - 1))));
  const p = points[idx];
  const target = alert.info?.target;
  const over = target != null ? p.b - target : null;
  tip.innerHTML = `<b>${fmtDate(p.d)}</b>
    <span>Projected balance <i>${nf.format(p.b)} ${escapeHtml(alert.row.meins)}</i></span>
    ${target != null ? `<span>Plan target <i>${nf.format(target)}</i></span>` : ""}
    ${over != null && over > 0 ? `<span>Above target <i class="neg">+${nf.format(over)}</i></span><span class="tip-note">${fmtMoney(over * unitPrice(alert.row))} of capital asleep</span>`
      : over != null ? `<span>Within target <i class="pos">${nf.format(over)}</i></span>` : ""}`;
  const xpx = padL + (idx / Math.max(1, points.length - 1)) * (rect.width - padL - padR);
  const flip = xpx > rect.width - 180;
  tip.style.left = `${canvas.offsetLeft + xpx + (flip ? -12 : 12)}px`;
  tip.style.transform = flip ? "translateX(-100%)" : "";
  tip.style.top = `${canvas.offsetTop + 12}px`;
  tip.hidden = false;
  if (app._excessHoverIdx !== idx) {
    app._excessHoverIdx = idx;
    drawExcessChart(alert, idx);
  }
}

function renderRebalance() {
  renderExcessAlerts();
  const recs = openRecs();
  // moves are strictly plant-to-plant: stock one site holds that another needs
  const moves = recs.filter((r) => r.rtype === "transfer");
  const reduces = recs.filter((r) => r.rtype === "reduce");
  const slowDead = app.data?.control?.slow_dead || { items: [], capital: 0 };
  const orphans = slowDead.items.filter((x) => x.cls === "dead");
  const slows = slowDead.items.filter((x) => x.cls === "slow");
  const opportunity = reduces.reduce((sum, r) => sum + (r.value_inr || 0), 0) + (slowDead.capital || 0);
  $("#capital-opportunity").textContent = fmtMoney(opportunity);
  $("#move-tab-count").textContent = moves.length;
  $("#liquidate-tab-count").textContent = reduces.length + orphans.length;
  $("#dead-tab-count").textContent = slows.length;
  $("#move-tab-count").closest("button").classList.toggle("active", app.rebalanceTab === "moves");
  $("#liquidate-tab-count").closest("button").classList.toggle("active", app.rebalanceTab === "liquidate");
  $("#dead-tab-count").closest("button").classList.toggle("active", app.rebalanceTab === "dead");
  const query = $("#rebalance-search")?.value.trim().toLowerCase() || "";

  if (app.rebalanceTab === "dead") {
    const list = slows.filter((x) => `${x.name} ${x.matnr} ${x.rec_title}`.toLowerCase().includes(query));
    if (!list.some((x) => x.matnr === app.selectedDead)) app.selectedDead = list[0]?.matnr || "";
    $("#rebalance-list-title").textContent = "Slow movers to optimise";
    $("#rebalance-list").innerHTML = list.length ? list.map((x) => `<button class="opportunity-row ${x.matnr === app.selectedDead ? "active" : ""}" data-dead-id="${escapeHtml(x.matnr)}"><span class="opp-icon">◔</span><span><h4>${escapeHtml(x.name)} ${x.abc ? `<i class="abc-badge abc-${x.abc}">${x.abc}</i>` : ""}</h4><p>${nf.format(x.cover_days)} days of cover on hand${x.age_days != null ? ` · last receipt ${x.age_days} days ago` : ""}</p><span class="opp-meta">Slow mover · ${escapeHtml(x.rec_title)}</span></span><span class="opp-value"><strong>${nf.format(x.stock)} ${escapeHtml(x.meins)}</strong><small>${fmtMoney(x.tied_value)} tied up</small></span></button>`).join("") : `<div class="empty-state">No slow movers — every stocked SKU turns over inside ${60} days.</div>`;
    $$('[data-dead-id]', $("#rebalance-list")).forEach((button) => button.addEventListener("click", () => { app.selectedDead = button.dataset.deadId; renderRebalance(); }));
    renderSlowPanel(list.find((x) => x.matnr === app.selectedDead));
    return;
  }

  if (app.rebalanceTab === "liquidate") {
    // safe cancellations of open supply + orphan SKUs with no demand at all
    const items = [
      ...reduces.map((r) => ({ kind: "rec", id: r.rec_id, r })),
      ...orphans.map((x) => ({ kind: "orphan", id: x.matnr, x })),
    ].filter((it) => (it.kind === "rec"
      ? `${it.r.mat_name} ${it.r.matnr} ${it.r.rationale}`
      : `${it.x.name} ${it.x.matnr} ${it.x.rec_title}`).toLowerCase().includes(query));
    if (!items.some((it) => it.id === app.selectedRec)) app.selectedRec = items[0]?.id || "";
    $("#rebalance-list-title").textContent = "Excess & orphan stock to exit";
    $("#rebalance-list").innerHTML = items.length ? items.map((it) => it.kind === "rec"
      ? `<button class="opportunity-row ${it.id === app.selectedRec ? "active" : ""}" data-sel-id="${escapeHtml(it.id)}"><span class="opp-icon">↓</span><span><h4>${escapeHtml(it.r.mat_name)}</h4><p>${escapeHtml(it.r.rationale)}</p><span class="opp-meta">${escapeHtml(it.r.priority)} · Safe cancellation · ${escapeHtml(it.r.confidence)}</span></span><span class="opp-value"><strong>${nf.format(it.r.qty)} ${escapeHtml(it.r.meins)}</strong><small>${fmtMoney(it.r.value_inr)} released</small></span></button>`
      : `<button class="opportunity-row ${it.id === app.selectedRec ? "active" : ""}" data-sel-id="${escapeHtml(it.id)}"><span class="opp-icon">◼</span><span><h4>${escapeHtml(it.x.name)} ${it.x.abc ? `<i class="abc-badge abc-${it.x.abc}">${it.x.abc}</i>` : ""}</h4><p>Orphan SKU — no demand in the past or next 60 days${it.x.age_days != null ? ` · last receipt ${it.x.age_days} days ago` : ""}</p><span class="opp-meta">Dead stock · ${escapeHtml(it.x.rec_title)}</span></span><span class="opp-value"><strong>${nf.format(it.x.stock)} ${escapeHtml(it.x.meins)}</strong><small>${fmtMoney(it.x.tied_value)} tied up</small></span></button>`).join("")
      : `<div class="empty-state">No excess supply or orphan stock to exit.</div>`;
    $$('[data-sel-id]', $("#rebalance-list")).forEach((button) => button.addEventListener("click", () => { app.selectedRec = button.dataset.selId; renderRebalance(); }));
    const selected = items.find((it) => it.id === app.selectedRec);
    if (selected?.kind === "orphan") renderDeadPanel(selected.x);
    else renderRecommendationPanel(selected?.r);
    return;
  }

  const list = moves.filter((r) => `${r.mat_name} ${r.matnr} ${r.rationale}`.toLowerCase().includes(query));
  if (!list.some((r) => r.rec_id === app.selectedRec)) app.selectedRec = list[0]?.rec_id || "";
  $("#rebalance-list-title").textContent = "Plant-to-plant moves";
  $("#rebalance-list").innerHTML = list.length ? list.map((r) => `<button class="opportunity-row ${r.rec_id === app.selectedRec ? "active" : ""}" data-rec-id="${r.rec_id}" data-kind="${r.rtype}"><span class="opp-icon">⇄</span><span><h4>${escapeHtml(r.mat_name)}</h4><p>${escapeHtml(r.rationale)}</p><span class="opp-meta">${escapeHtml(r.priority)} · ${escapeHtml(plantName[r.from_werks] || "Sister plant")} → ${escapeHtml(plantName["1000"])} · ${escapeHtml(r.confidence)}</span></span><span class="opp-value"><strong>${nf.format(r.qty)} ${escapeHtml(r.meins)}</strong><small>${fmtMoney(r.value_inr)} protected</small></span></button>`).join("") : `<div class="empty-state">No plant currently holds stock another plant needs — the network is balanced.</div>`;
  $$('[data-rec-id]', $("#rebalance-list")).forEach((button) => button.addEventListener("click", () => { app.selectedRec = button.dataset.recId; renderRebalance(); }));
  renderRecommendationPanel(list.find((r) => r.rec_id === app.selectedRec));
}

function renderSlowPanel(item) {
  const host = $("#recommendation-panel");
  if (!item) { host.innerHTML = `<div class="empty-state">Select a slow mover to see the agent's optimisation plays.</div>`; return; }
  const aging = item.age_days != null ? `${item.age_days} days since last receipt` : "No receipts on record";
  host.innerHTML = `<div class="rec-panel-head"><div><span class="ai-badge">✦ AI optimisation plays</span><h3>${escapeHtml(item.rec_title)}</h3><p>${escapeHtml(item.name)} · ${escapeHtml(item.matnr)}</p></div><div class="confidence"><strong>Slow mover</strong>${escapeHtml(aging)}</div></div>
    <div class="impact-grid"><div class="impact-stat"><small>Days of cover</small><strong>${nf.format(item.cover_days)}</strong></div><div class="impact-stat"><small>Capital tied up</small><strong>${fmtMoney(item.tied_value)}</strong></div><div class="impact-stat"><small>On hand</small><strong>${nf.format(item.stock)} ${escapeHtml(item.meins)}</strong></div><div class="impact-stat"><small>Planned demand · 60d</small><strong>${nf.format(item.demand)} ${escapeHtml(item.meins)}</strong></div></div>
    <div class="why-box"><strong>✦ WHY THE AGENT FLAGS THIS</strong><p>${escapeHtml(item.rec_reason)}</p></div>
    <div class="plays-list">${(item.strategies || []).map((s, i) => `<div class="play-row"><span class="play-index">${i + 1}</span><div><strong>${escapeHtml(s.title)}</strong><p>${escapeHtml(s.note)}</p></div></div>`).join("") || `<div class="empty-state">No optimisation plays available.</div>`}</div>
    <div class="rec-actions"><button class="outline-button" data-dead-work="${escapeHtml(item.matnr)}">Assign to a peer</button><button class="primary-button" data-dead-open="${escapeHtml(item.matnr)}">Open in Material agent <span>→</span></button></div>`;
  $('[data-dead-work]', host).addEventListener("click", () => { gotoRoute("resolution", item.matnr); toast("Optimisation plan shared in the Resolution Hub.", "Assigned"); });
  $('[data-dead-open]', host).addEventListener("click", () => gotoRoute("material", item.matnr));
}

function renderDeadPanel(item) {
  const host = $("#recommendation-panel");
  if (!item) { host.innerHTML = `<div class="empty-state">Select a position to see the disposition review.</div>`; return; }
  const aging = item.age_days != null ? `${item.age_days} days since last receipt` : "No receipts on record";
  host.innerHTML = `<div class="rec-panel-head"><div><span class="ai-badge">✦ Disposition review</span><h3>${escapeHtml(item.rec_title)}</h3><p>${escapeHtml(item.name)} · ${escapeHtml(item.matnr)}</p></div><div class="confidence"><strong>${item.cls === "dead" ? "Dead stock" : "Slow mover"}</strong>${escapeHtml(aging)}</div></div>
    <div class="impact-grid"><div class="impact-stat"><small>Capital tied up</small><strong>${fmtMoney(item.tied_value)}</strong></div><div class="impact-stat"><small>On hand</small><strong>${nf.format(item.stock)} ${escapeHtml(item.meins)}</strong></div><div class="impact-stat"><small>${item.cls === "dead" ? "Planned demand · 60d" : "Days of cover"}</small><strong>${item.cls === "dead" ? "0" : nf.format(item.cover_days)}</strong></div><div class="impact-stat"><small>Inventory age</small><strong>${item.age_days != null ? `${item.age_days} days` : "Unknown"}</strong></div></div>
    ${item.vendor ? `<div class="move-flow"><div class="location-box"><small>Last supplier</small><strong>${escapeHtml(item.vendor)}</strong><span>Last receipt ${item.last_receipt ? fmtDate(item.last_receipt) : "—"}</span></div><div class="flow-arrow">→</div><div class="location-box"><small>Disposition</small><strong>${escapeHtml(item.rec_title)}</strong><span>Capital back to the plan</span></div></div>` : ""}
    <div class="why-box"><strong>✦ WHY THE AGENT FLAGS THIS</strong><p>${escapeHtml(item.rec_reason)}</p></div>
    <div class="rec-actions"><button class="outline-button" data-dead-work="${escapeHtml(item.matnr)}">Assign to a peer</button><button class="primary-button" data-dead-open="${escapeHtml(item.matnr)}">Open in Material agent <span>→</span></button></div>`;
  $('[data-dead-work]', host).addEventListener("click", () => { gotoRoute("resolution", item.matnr); toast("Disposition review shared in the Resolution Hub.", "Assigned"); });
  $('[data-dead-open]', host).addEventListener("click", () => gotoRoute("material", item.matnr));
}

function renderRecommendationPanel(rec) {
  const host = $("#recommendation-panel");
  if (!rec) { host.innerHTML = `<div class="empty-state">Select an opportunity to see the AI recommendation.</div>`; return; }
  const isTransfer = rec.rtype === "transfer";
  const isReduce = rec.rtype === "reduce";
  const source = isTransfer ? plantName[rec.from_werks] : isReduce ? "Open supply commitment" : rec.lifnr_name || "Preferred supplier";
  const target = isReduce ? "Working capital" : plantName["1000"];
  const primaryLabel = isReduce ? "Resolve & execute liquidation" : isTransfer ? "Resolve & execute transfer" : "Open in Material Management";
  host.innerHTML = `<div class="rec-panel-head"><div><span class="ai-badge">✦ AI recommendation</span><h3>${isReduce ? "Cancel" : isTransfer ? "Move" : "Cover"} ${nf.format(rec.qty)} ${escapeHtml(rec.meins)}</h3><p>${escapeHtml(rec.mat_name)} · ${escapeHtml(rec.matnr)}</p></div><div class="confidence"><strong>${escapeHtml(rec.confidence)} confidence</strong>Agent evidence verified</div></div>
    <div class="move-flow"><div class="location-box"><small>${isReduce ? "Release from" : "Source"}</small><strong>${escapeHtml(source)}</strong><span>${isTransfer ? `${nf.format(app.network?.warehouse?.stock?.find((s) => s.matnr === rec.matnr)?.qty || rec.qty)} units available` : isReduce ? `${rec.ops?.length || 1} supply document(s)` : `${rec.leadtime_days} day lead time`}</span></div><div class="flow-arrow">→</div><div class="location-box"><small>${isReduce ? "Benefit" : "Destination"}</small><strong>${escapeHtml(target)}</strong><span>${isReduce ? "Capital returned to plan" : `Need by ${fmtDate(rec.need_by)}`}</span></div></div>
    <div class="impact-grid"><div class="impact-stat"><small>${isReduce ? "Capital released" : "Value protected"}</small><strong>${fmtMoney(rec.value_inr)}</strong></div><div class="impact-stat"><small>${isTransfer ? "Transit" : isReduce ? "Demand coverage" : "Supplier lead time"}</small><strong>${isTransfer ? `${rec.leadtime_days} days` : isReduce ? "60 days checked" : `${rec.leadtime_days} days`}</strong></div><div class="impact-stat"><small>Quantity</small><strong>${nf.format(rec.qty)} ${escapeHtml(rec.meins)}</strong></div></div>
    <div class="why-box"><strong>✦ WHY AI CHOSE THIS</strong><p>${escapeHtml(rec.rationale)}</p></div>
    <div class="rec-actions"><button class="outline-button" data-rec-work="${rec.rec_id}">Assign to a peer</button><button class="outline-button sd-draft-btn" data-rec-draft="${rec.rec_id}">✦ ${isReduce ? "Draft liquidation review" : isTransfer ? "Draft transfer order" : "Draft purchase order"}</button><button class="primary-button" data-rec-primary="${rec.rec_id}">${primaryLabel} <span>→</span></button></div>`;
  $('[data-rec-work]', host).addEventListener("click", () => { gotoRoute("resolution", rec.matnr); toast("Recommendation opened in the Resolution Hub.", "Assigned"); });
  $('[data-rec-draft]', host).addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    const label = btn.textContent;
    btn.textContent = "✦ Compass is drafting…";
    try {
      const res = await request(`/api/supply/recs/${rec.rec_id}/draft-case`, { method: "POST" });
      app.supplier = res.state;
      app.sdTab = "radar";
      app.selectedCase = res.case_id;
      app.sdView = "studio";
      gotoRoute("supplier");
      toast("Draft opened in the Outreach Desk — every detail carried over from the recommendation.", "Compass");
    } catch (error) {
      toast(error.message, "Draft");
      btn.disabled = false;
      btn.textContent = label;
    }
  });
  $('[data-rec-primary]', host).addEventListener("click", () => rec.rtype === "buy" ? gotoRoute("material", rec.matnr) : openActionDialog(rec.rec_id));
}

// ==========================================================================
// Outreach Desk — outbound documents drafted by the agent, approved by you
// ==========================================================================

const sdSevRank = { P1: 0, P2: 1, P3: 2 };
const sdTypeLabel = {
  create_po: "Create purchase order", escalation: "Delivery escalation",
  quality_claim: "Quality claim / debit note", scorecard: "Supplier scorecard",
  rebalance_memo: "Rebalance instruction",
};
const sdTypeIcon = { create_po: "▤", escalation: "⚑", quality_claim: "◈", scorecard: "★", rebalance_memo: "⇄" };

// which Compass agent raised the situation — the Outreach Desk only drafts
const sdSourceAgent = {
  create_po: { name: "Inventory Management", icon: "⌁" },
  escalation: { name: "Material Management", icon: "▦" },
  quality_claim: { name: "Inventory Management", icon: "⌁" },
  scorecard: { name: "Material Management", icon: "▦" },
  rebalance_memo: { name: "Rebalance Agent", icon: "⇄" },
};
const AGENT_ICONS = { "Inventory Management": "⌁", "Material Management": "▦", "Rebalance Agent": "⇄" };

function sdRaisedBy(c) {
  const name = c.evidence?.raised_by || sdSourceAgent[c.ctype]?.name || "Inventory Management";
  return { name, icon: AGENT_ICONS[name] || "⌁" };
}

async function loadSupplierDesk(scan = false) {
  try {
    app.supplier = scan
      ? await request("/api/supplier-desk/scan", { method: "POST" })
      : await request("/api/supplier-desk/state");
    if (scan) {
      const n = app.supplier.kpis.open_cases;
      toast(`${n} situation${n === 1 ? "" : "s"} detected across your supplier network.`, "Outreach Desk");
    }
  } catch (error) { toast(error.message, "Outreach Desk"); return; }
  renderSupplierDesk();
}

function sdIsDate(value) { return typeof value === "string" && /^\d{8}$/.test(value); }

function sdFieldValue(f) {
  if (sdIsDate(f.value)) return fmtDate(f.value);
  if (typeof f.value === "number") return nf.format(f.value);
  return String(f.value);
}

function sdField(label, f, path, display = "") {
  if (!f || typeof f !== "object" || !("confidence" in f)) return "";
  if (f.confidence !== "review") {
    return `<div class="draft-field"><small>${escapeHtml(label)}</small><strong>${escapeHtml(display || sdFieldValue(f))}</strong>${f.note ? `<em class="field-note">${escapeHtml(f.note)}</em>` : ""}</div>`;
  }
  const confirmed = !!f.confirmed;
  const inputValue = sdIsDate(f.value)
    ? `${f.value.slice(0, 4)}-${f.value.slice(4, 6)}-${f.value.slice(6, 8)}`
    : f.value;
  const inputType = sdIsDate(f.value) ? "date" : (typeof f.value === "number" ? "number" : "text");
  return `<div class="draft-field review ${confirmed ? "confirmed" : ""}" data-field-path="${escapeHtml(path)}">
    <small>${escapeHtml(label)}</small>
    <span class="field-main"><input type="${inputType}" value="${escapeHtml(inputValue)}" ${confirmed ? "disabled" : ""}>
    ${f.note ? `<em class="field-note">${escapeHtml(f.note)}</em>` : ""}</span>
    ${confirmed ? `<span class="confirm-done">✓ Confirmed</span>` : `<button class="confirm-btn" type="button">Confirm</button>`}
  </div>`;
}

function sdResolvePath(draft, path) {
  // "lines[2].qty" -> the field object inside the case draft
  let node = draft;
  for (const part of path.split(".")) {
    const m = part.match(/^([^\[]+)(?:\[(\d+)\])?$/);
    node = node[m[1]];
    if (m[2] !== undefined) node = node[Number(m[2])];
  }
  return node;
}

function sdSelectedCase() {
  return (app.supplier?.cases || []).find((c) => c.case_id === app.selectedCase);
}

function renderSupplierDesk() {
  const st = app.supplier;
  if (!st || app.route !== "supplier") { if (st) $("#nav-case-count").textContent = st.kpis.open_cases || "—"; return; }
  $("#nav-case-count").textContent = st.kpis.open_cases || "—";
  $("#sd-open-count").textContent = st.kpis.open_cases;
  $("#sd-open-note").textContent = `${st.kpis.p1} P1 · ${st.kpis.review_fields} field${st.kpis.review_fields === 1 ? "" : "s"} need your review`;
  $("#sd-outbox-count").textContent = st.outbox.length;
  $$("[data-sd-tab]").forEach((b) => b.classList.toggle("active", b.dataset.sdTab === app.sdTab));
  const studioCase = app.sdView === "studio" ? sdSelectedCase() : null;
  const inStudio = app.sdTab === "radar" && !!studioCase && studioCase.status === "detected";
  if (!inStudio) app.sdView = "list";
  $("#sd-radar").hidden = app.sdTab !== "radar" || inStudio;
  $("#sd-studio").hidden = !inStudio;
  $("#sd-outbox").hidden = app.sdTab !== "outbox";
  if (app.sdTab === "outbox") { renderSdOutbox(); return; }
  if (inStudio) { renderSdStudio(studioCase); return; }
  const caseValue = (c) => c.draft.total_value ?? c.evidence.total_value ?? c.draft.claim_amount?.value ?? 0;
  const cases = [...st.cases].sort((a, b) =>
    sdSevRank[a.severity] - sdSevRank[b.severity] || caseValue(b) - caseValue(a));
  if (!cases.some((c) => c.case_id === app.selectedCase)) app.selectedCase = cases[0]?.case_id || "";
  $("#sd-case-list").innerHTML = cases.length ? cases.map((c) => {
    const src = sdRaisedBy(c);
    return `
    <button class="opportunity-row ${c.case_id === app.selectedCase ? "active" : ""}" data-case-id="${c.case_id}">
      <span class="opp-icon">${sdTypeIcon[c.ctype] || "✉"}</span>
      <span><h4>${escapeHtml(c.lifnr_name || sdTypeLabel[c.ctype])}</h4>
      <p>${escapeHtml(c.title)}</p>
      <span class="opp-meta"><b class="sd-src-chip">${src.icon} ${escapeHtml(src.name)}</b> · ${escapeHtml(c.severity)} · ${sdTypeLabel[c.ctype]}${c.review_count ? ` · <b class="sd-review-mark">${c.review_count} need${c.review_count === 1 ? "s" : ""} your review</b>` : " · ready to dispatch"}</span></span>
      <span class="opp-value"><strong>${c.ctype === "scorecard" ? escapeHtml(c.draft.grade?.value || "—") : fmtMoney(caseValue(c))}</strong><small>${c.ctype === "scorecard" ? "proposed grade" : "at stake"}</small></span>
    </button>`;
  }).join("") : `<div class="empty-state">Nothing detected — run a scan to sweep the supplier network.</div>`;
  $$("[data-case-id]", $("#sd-case-list")).forEach((b) => b.addEventListener("click", () => {
    app.selectedCase = b.dataset.caseId;
    app.sdView = "list";
    renderSupplierDesk();
  }));
  renderSdCasePanel(sdSelectedCase());
}

function sdEvidenceBlock(c) {
  const ev = c.evidence;
  if (c.ctype === "create_po") {
    const rows = ev.situations.map((s) => `<tr><td>${escapeHtml(s.mat_name)}</td><td class="num">${nf.format(s.min_bal)}</td><td class="num">${nf.format(s.target)}</td><td>${fmtDate(s.need_by)}</td></tr>`).join("");
    const vh = ev.vendor_history;
    return `<div class="impact-grid"><div class="impact-stat"><small>Order value</small><strong>${fmtMoney(c.draft.total_value)}</strong></div><div class="impact-stat"><small>Lines</small><strong>${c.draft.lines.length}</strong></div><div class="impact-stat"><small>Vendor on-time</small><strong>${vh ? `${Math.round(vh.otd * 100)}%` : "No history"}</strong></div><div class="impact-stat"><small>Actual lead time</small><strong>${vh ? `${vh.median_days} days` : "—"}</strong></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th>Material</th><th class="num">Bottoms out</th><th class="num">Target</th><th>Need by</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }
  if (c.ctype === "escalation") {
    const rows = ev.past_due.map((l) => `<tr><td>${escapeHtml(l.ebeln)}/${escapeHtml(l.ebelp)}</td><td>${escapeHtml(l.mat_name)}</td><td class="num">${nf.format(l.open_qty)}</td><td class="num">${l.days_late}d late</td><td class="num">${fmtMoney(l.value_inr)}</td></tr>`).join("");
    const drift = ev.drift.length ? `<div class="why-box"><strong>⚠ LEAD-TIME DRIFT</strong><p>${ev.drift.map((d) => `${escapeHtml(d.mat_name)}: master data says ${d.plifz} days, deliveries take ~${d.actual}`).join(" · ")}</p></div>` : "";
    return `<div class="impact-grid"><div class="impact-stat"><small>Past-due lines</small><strong>${ev.past_due.length}</strong></div><div class="impact-stat"><small>Open value</small><strong>${fmtMoney(ev.total_value)}</strong></div><div class="impact-stat"><small>Worst delay</small><strong>${Math.max(...ev.past_due.map((l) => l.days_late))} days</strong></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th>PO line</th><th>Material</th><th class="num">Open qty</th><th class="num">Delay</th><th class="num">Value</th></tr></thead><tbody>${rows}</tbody></table></div>${drift}`;
  }
  if (c.ctype === "quality_claim") {
    const refs = ev.gr_refs.map((g) => `${escapeHtml(g.BELNR)} · ${fmtDate(g.BUDAT)} · ${nf.format(g.MENGE)} received`).join("<br>");
    const rets = ev.returns.map((g) => `${escapeHtml(g.BELNR)} · ${fmtDate(g.BUDAT)} · ${nf.format(g.MENGE)} returned`).join("<br>") || "None yet — material still blocked on site";
    return `<div class="impact-grid"><div class="impact-stat"><small>Blocked on site</small><strong>${nf.format(ev.blocked_qty)}</strong></div><div class="impact-stat"><small>Unit price</small><strong>${fmtMoney(ev.unit_price)}</strong></div><div class="impact-stat"><small>Returned (122)</small><strong>${nf.format(ev.returns.reduce((s, r) => s + r.MENGE, 0))}</strong></div></div>
      <div class="two-col-note"><div><small>GOODS-RECEIPT REFERENCES</small><p>${refs}</p></div><div><small>RETURN MOVEMENTS</small><p>${rets}</p></div></div>`;
  }
  if (c.ctype === "rebalance_memo") {
    const isTransfer = c.draft.memo_kind === "transfer";
    return `<div class="impact-grid"><div class="impact-stat"><small>${isTransfer ? "Move" : "Trim"}</small><strong>${nf.format(ev.qty)} ${escapeHtml(ev.meins || "ST")}</strong></div><div class="impact-stat"><small>Value</small><strong>${fmtMoney(ev.value_inr)}</strong></div><div class="impact-stat"><small>${isTransfer ? "Lane" : "Plan target"}</small><strong>${isTransfer ? `${escapeHtml(ev.from_name)} → Chakan` : nf.format(ev.target_qty)}</strong></div><div class="impact-stat"><small>Need by</small><strong>${fmtDate(ev.need_by)}</strong></div></div>
      <div class="why-box"><strong>✦ WHY AI CHOSE THIS</strong><p>${escapeHtml(ev.rationale)}</p></div>`;
  }
  return `<div class="impact-grid"><div class="impact-stat"><small>On-time delivery</small><strong>${Math.round(c.evidence.otd * 100)}%</strong></div><div class="impact-stat"><small>Quality</small><strong>${nf.format(c.evidence.ppm)} PPM</strong></div><div class="impact-stat"><small>Receipts</small><strong>${c.evidence.receipts}</strong></div><div class="impact-stat"><small>Spend</small><strong>${fmtMoney(c.evidence.spend)}</strong></div></div>`;
}

function sdDraftBlock(c) {
  const d = c.draft;
  if (c.ctype === "create_po") {
    const lines = d.lines.map((l, i) => `<div class="sd-line"><div class="sd-line-head"><strong>${escapeHtml(l.mat_name)}</strong><span>${escapeHtml(l.matnr)} · ${fmtMoney(l.unit_price)}/unit · arrives ${fmtDate(l.eindt)}</span></div>${sdField("Quantity", l.qty, `lines[${i}].qty`)}</div>`).join("");
    return sdField("Vendor", d.vendor, "vendor", c.lifnr_name ? `${c.lifnr_name} · ${d.vendor.value}` : "") + sdField("Payment terms", d.payment_terms, "payment_terms") + lines;
  }
  if (c.ctype === "escalation") {
    const dates = d.requested_dates.map((r, i) => `<div class="sd-line"><div class="sd-line-head"><strong>${escapeHtml(r.ebeln)}/${escapeHtml(r.ebelp)}</strong><span>${escapeHtml(r.matnr)}</span></div>${sdField("Recovery date", r.new_date, `requested_dates[${i}].new_date`)}</div>`).join("");
    return sdField("To", d.to, "to") + sdField("Subject", d.subject, "subject") + sdField("Message", d.message, "message") + dates;
  }
  if (c.ctype === "quality_claim") {
    return sdField("Reason", d.reason, "reason") + sdField("Claim quantity", d.claim_qty, "claim_qty") + sdField("Claim amount (₹)", d.claim_amount, "claim_amount") + sdField("8D response due", d.eight_d_due, "eight_d_due");
  }
  if (c.ctype === "rebalance_memo") {
    return sdField("Quantity", d.qty, "qty") + sdField("Need by", d.need_by, "need_by") + sdField("Instruction", d.instruction, "instruction");
  }
  return sdField("Grade", d.grade, "grade") + sdField("Responsiveness", d.responsiveness, "responsiveness") + sdField("Collaboration", d.collaboration, "collaboration") + sdField("Summary", d.summary, "summary");
}

function sdRecommendation(c) {
  const ev = c.evidence;
  if (c.ctype === "create_po") {
    return `Projected stock breaks the plan target and no sister plant can cover it. The agent drafted a ${c.draft.lines.length}-line order on ${c.lifnr_name} worth ${fmtMoney(c.draft.total_value)} — vendor picked by delivery reliability, quantities sized to restore the buffer.`;
  }
  if (c.ctype === "escalation") {
    return `${ev.past_due.length} PO line${ev.past_due.length === 1 ? " is" : "s are"} past the confirmed date with ${fmtMoney(ev.total_value)} of supply still open. The agent assembled the evidence pack and drafted the recovery letter — the requested dates wait for your call.`;
  }
  if (c.ctype === "quality_claim") {
    return `${nf.format(ev.blocked_qty)} units sit in blocked stock traced to this vendor's receipts. The agent drafted a debit note for ${fmtMoney(c.draft.claim_amount.value)} with the GR references attached — confirm the amount before it becomes a financial claim.`;
  }
  if (c.ctype === "rebalance_memo") return ev.rationale || "Drafted from the Rebalance Agent's open recommendation.";
  return `${ev.receipts} receipts over the last ${ev.period_days} days: ${Math.round(ev.otd * 100)}% on time, ${nf.format(ev.ppm)} PPM. The agent proposes grade ${c.draft.grade.value} — the subjective ratings are yours to set before this goes to the supplier.`;
}

const sdStudioMeta = {
  create_po: { title: "Draft purchase order", open: "Create purchase order", cta: "★ Create purchase order", output: "PO document · A4", outputNote: "plus simulated ERP write", toast: "created and verified against a fresh plan run" },
  escalation: { title: "Draft delivery escalation", open: "Draft escalation", cta: "✉ Dispatch escalation", output: "Escalation letter · A4", outputNote: "with the past-due evidence pack", toast: "dispatched to the supplier — it's in your outbox" },
  quality_claim: { title: "Draft debit note", open: "Draft debit note", cta: "◈ Send debit note", output: "Debit note · A4", outputNote: "with GR references attached", toast: "sent to the supplier — it's in your outbox" },
  scorecard: { title: "Draft supplier scorecard", open: "Draft scorecard", cta: "★ Publish scorecard", output: "Scorecard · A4", outputNote: "for the periodic review", toast: "published to the supplier — it's in your outbox" },
  rebalance_memo: { title: "Draft rebalance instruction", open: "Generate instruction", cta: "⇄ Generate instruction", output: "Rebalance memo · A4", outputNote: "internal logistics instruction", toast: "generated — it's in your outbox" },
};

const sdChecklists = {
  escalation: [
    "Swept open PO schedule lines for deliveries past their confirmed date…",
    "Priced the open exposure at PO net price…",
    "Compared actual lead times against the purchasing master data…",
    "Drafted recovery dates — they wait for your call…",
  ],
  quality_claim: [
    "Traced blocked stock back to this vendor's goods receipts…",
    "Collected the return movements (122) already posted…",
    "Valued the claim at moving-average price…",
    "Drafted the 8D request with a 14-day response window…",
  ],
  rebalance_memo: [
    "Read the 60-day plan on both sides of the network…",
    "Checked transit time, safety stock and cash impact…",
    "Sized the move to restore the plan target — nothing more…",
    "Drafted the instruction for your sign-off…",
  ],
  scorecard: [
    "Read every goods receipt from the review period…",
    "Scored on-time delivery against confirmed dates…",
    "Computed PPM from rejected vs received quantities…",
    "Proposed a grade — the subjective ratings wait for you…",
  ],
};

function renderSdCasePanel(c) {
  const host = $("#sd-case-panel");
  if (!c) { host.innerHTML = `<div class="empty-state">Select a situation to see what the agent suggests.</div>`; return; }
  const meta = sdStudioMeta[c.ctype];
  const reviewLeft = c.review_count;
  host.innerHTML = `
    <div class="rec-panel-head"><div><span class="ai-badge">✦ ${sdTypeLabel[c.ctype]}</span><h3>${escapeHtml(c.lifnr_name || c.title)}</h3><p>${escapeHtml(c.title)}</p></div><div class="confidence"><strong>${escapeHtml(c.severity)}</strong>${reviewLeft ? `${reviewLeft} field${reviewLeft === 1 ? "" : "s"} to review` : "Ready to go"}</div></div>
    ${sdEvidenceBlock(c)}
    <div class="why-box"><strong>✦ WHAT THE AGENT SUGGESTS</strong><p>${escapeHtml(sdRecommendation(c))}</p></div>
    <div class="rec-actions">
      <button class="outline-button" id="sd-preview-list">Preview draft</button>
      <button class="primary-button" id="sd-open-studio">${escapeHtml(meta.open)} <span>→</span></button>
    </div>
    <p class="sd-governance">Nothing is sent from here — the next screen is where you review, approve and generate.</p>`;
  on("#sd-preview-list", "click", () => sdOpenDoc(c));
  on("#sd-open-studio", "click", () => { app.sdView = "studio"; renderSupplierDesk(); });
}

// ==========================================================================
// The studio: full-page review → approve → generate, for every case type
// ==========================================================================

const sdTermsLabel = { N030: "Net 30 days", N045: "Net 45 days" };
const SD_QUICK_ADDS = [
  "Mark urgent — line-down risk",
  "Ask for order confirmation within 24h",
  "Add delivery instructions for Gate 4",
  "Request price revalidation vs contract",
];

function sdInitials(name) {
  return (name || "??").split(/\s+/).slice(0, 2).map((w) => w[0]).join("").toUpperCase();
}

function sdStepChip(state) {
  if (state === "review") return `<span class="sd-chip amber">Needs review</span>`;
  if (state === "ready") return `<span class="sd-chip green">Ready</span>`;
  if (state === "added") return `<span class="sd-chip green">Added</span>`;
  if (state === "optional") return `<span class="sd-chip gray">Optional</span>`;
  return `<span class="sd-chip green">${escapeHtml(state)}</span>`;
}

function sdTopValue(c) {
  const d = c.draft, ev = c.evidence;
  if (c.ctype === "create_po") return `${d.lines.length} line${d.lines.length === 1 ? "" : "s"} · ${fmtMoney(d.total_value)}`;
  if (c.ctype === "escalation") return `${ev.past_due.length} past-due · ${fmtMoney(ev.total_value)}`;
  if (c.ctype === "quality_claim") return `claim ${fmtMoney(d.claim_amount.value)}`;
  if (c.ctype === "rebalance_memo") return `${nf.format(d.qty.value)} ${ev.meins || "ST"} · ${fmtMoney(d.total_value)}`;
  return `proposed grade ${d.grade.value}`;
}

function sdRailRows(c) {
  const d = c.draft, ev = c.evidence;
  if (c.ctype === "create_po") {
    const vh = ev.vendor_history;
    const latest = d.lines.reduce((max, l) => (l.eindt > max ? l.eindt : max), d.lines[0].eindt);
    return [
      ["Supplier", escapeHtml(c.lifnr_name), `${escapeHtml(c.lifnr)}${vh ? ` · ${Math.round(vh.otd * 100)}% on-time` : ""}`],
      ["Lines", `${d.lines.length} material${d.lines.length === 1 ? "" : "s"}`, d.lines.map((l) => escapeHtml(l.mat_name)).join(" · ")],
      ["Order value", fmtMoney(d.total_value), "at moving-average price"],
      ["Terms", escapeHtml(sdTermsLabel[d.payment_terms.value] || d.payment_terms.value), "FOR · Chakan vehicle plant"],
      ["Arrives by", fmtDate(latest), "from real lead-time evidence"],
    ];
  }
  if (c.ctype === "escalation") {
    return [
      ["Supplier", escapeHtml(c.lifnr_name), escapeHtml(c.lifnr)],
      ["Past due", `${ev.past_due.length} line${ev.past_due.length === 1 ? "" : "s"}`, `worst ${Math.max(...ev.past_due.map((l) => l.days_late))} days late`],
      ["Open value", fmtMoney(ev.total_value), "at PO net price"],
      ["Asking for", "48h confirmation", "of the recovery dates"],
    ];
  }
  if (c.ctype === "quality_claim") {
    return [
      ["Supplier", escapeHtml(c.lifnr_name), escapeHtml(c.lifnr)],
      ["Blocked", nf.format(ev.blocked_qty), "units in quality stock"],
      ["Claim", fmtMoney(d.claim_amount.value), `${nf.format(d.claim_qty.value)} units at ${fmtMoney(ev.unit_price)}`],
      ["8D due", fmtDate(d.eight_d_due.value), "response window"],
    ];
  }
  if (c.ctype === "rebalance_memo") {
    const isTransfer = c.draft.memo_kind === "transfer";
    return [
      ["Recipient", escapeHtml(c.lifnr_name), "internal · Sahyadri Motors network"],
      [isTransfer ? "Move" : "Trim", `${nf.format(c.draft.qty.value)} ${escapeHtml(ev.meins || "ST")}`, escapeHtml(ev.mat_name)],
      ["Value", fmtMoney(ev.value_inr), isTransfer ? "stock put back to work" : "working capital released"],
      ["Need by", fmtDate(c.draft.need_by.value), isTransfer ? `${nf.format(ev.leadtime_days)}-day internal transit` : "before the surplus deepens"],
      ...(isTransfer ? [["Lane", `${escapeHtml(ev.from_name)} → Chakan`, "stock transport order · UB"]] : []),
    ];
  }
  return [
    ["Supplier", escapeHtml(c.lifnr_name), escapeHtml(c.lifnr)],
    ["Period", `${ev.period_days} days`, `${ev.receipts} receipts`],
    ["On-time", `${Math.round(ev.otd * 100)}%`, `${nf.format(ev.ppm)} PPM`],
    ["Spend", fmtMoney(ev.spend), "goods receipts valued"],
  ];
}

function renderSdStudio(c) {
  const host = $("#sd-studio");
  const d = c.draft;
  const ev = c.evidence;
  const vh = ev.vendor_history;
  const meta = sdStudioMeta[c.ctype];
  const reviewLeft = sdCountReview(d);
  const vendorReview = sdCountReview(d.vendor || {});
  const others = (app.supplier.cases || []).filter((x) => x.ctype === c.ctype && x.case_id !== c.case_id);
  const canGo = reviewLeft === 0;
  c._note = c._note || "";

  const supplierMetaLine = c.ctype === "create_po" && vh
    ? ` · <b>${Math.round(vh.otd * 100)}% on-time</b> · ~${vh.median_days} day actual lead time · ${vh.n} receipts`
    : "";

  let middleSteps;
  if (c.ctype === "create_po") {
    middleSteps = `
      <section class="sd-step">
        <header class="sd-step-head"><span class="sd-step-num">2</span><div><h3>Why this order</h3><p>What the agent checked before drafting.</p></div>${sdStepChip("Detected")}</header>
        <div class="sd-step-body">
          <ul class="sd-agent-steps">
            <li>Read the 60-day plan for ${ev.situations.length} material${ev.situations.length === 1 ? "" : "s"} at Chakan…</li>
            <li>Checked sister-plant stock — no transfer covers this gap…</li>
            <li>Picked the vendor by delivery reliability, not recency…</li>
            <li>Sized each line to restore the plan target…</li>
          </ul>
          <div class="sd-situations">${ev.situations.map((s) => `<div class="sd-situation"><strong>${escapeHtml(s.mat_name)}</strong><p>Bottoms out at <b>${nf.format(s.min_bal)}</b> against a target of ${nf.format(s.target)}</p><span>Need by ${fmtDate(s.need_by)}</span></div>`).join("")}</div>
        </div>
      </section>
      <section class="sd-step">
        <header class="sd-step-head"><span class="sd-step-num">3</span><div><h3>Order lines</h3><p>Quantities the agent drafted from the shortfall.</p></div>${sdCountReview(d.lines) ? sdStepChip("review") : sdStepChip("ready")}</header>
        <div class="sd-step-body">
          ${d.lines.map((l, i) => `<div class="sd-line"><div class="sd-line-head"><strong>${escapeHtml(l.mat_name)}</strong><span>${escapeHtml(l.matnr)} · ${fmtMoney(l.unit_price)}/unit · arrives ${fmtDate(l.eindt)} · ${fmtMoney(l.value_inr)}</span></div>${sdField("Quantity", l.qty, `lines[${i}].qty`)}</div>`).join("")}
        </div>
      </section>
      <section class="sd-step">
        <header class="sd-step-head"><span class="sd-step-num">4</span><div><h3>Delivery &amp; terms</h3><p>Prefilled from the purchasing master data.</p></div>${sdStepChip("Prefilled")}</header>
        <div class="sd-step-body">
          ${sdField("Payment terms", d.payment_terms, "payment_terms", sdTermsLabel[d.payment_terms.value] || "")}
          <div class="draft-field"><small>Ship to</small><strong>Chakan vehicle plant · 1000 · Gate 4, MIDC Phase II</strong></div>
        </div>
      </section>`;
  } else {
    middleSteps = `
      <section class="sd-step">
        <header class="sd-step-head"><span class="sd-step-num">2</span><div><h3>What the agent found</h3><p>The evidence behind this draft.</p></div>${sdStepChip("Detected")}</header>
        <div class="sd-step-body">
          <ul class="sd-agent-steps">${(sdChecklists[c.ctype] || []).map((s) => `<li>${escapeHtml(s)}</li>`).join("")}</ul>
          ${sdEvidenceBlock(c)}
        </div>
      </section>
      <section class="sd-step">
        <header class="sd-step-head"><span class="sd-step-num">3</span><div><h3>The draft</h3><p>High-confidence fields are pre-filled — amber ones wait for you.</p></div>${reviewLeft ? sdStepChip("review") : sdStepChip("ready")}</header>
        <div class="sd-step-body">${sdDraftBlock(c)}</div>
      </section>`;
  }
  const noteStepNo = c.ctype === "create_po" ? 5 : 4;

  host.innerHTML = `
  <div class="sd-studio-top section-card">
    <button class="text-button" id="sd-back">‹ Back to situations</button>
    <div class="sd-studio-title"><strong>${escapeHtml(meta.title)}</strong><p>${escapeHtml(c.lifnr_name)} · the agent gathered every field from live SAP data — confirm the amber ones and generate.</p></div>
    <div class="sd-studio-meta">${sdTopValue(c)}${reviewLeft ? ` · <b class="sd-review-mark">${reviewLeft} need${reviewLeft === 1 ? "s" : ""} review</b>` : " · ready"}</div>
  </div>
  <div class="sd-studio-grid">
    <div class="sd-steps">
      <section class="sd-step">
        <header class="sd-step-head"><span class="sd-step-num">1</span><div><h3>${c.ctype === "rebalance_memo" ? "Recipient" : "Supplier"}</h3><p>${(d.vendor_options?.length || 0) > 1 ? "Compass scored every sourcing option — its pick is preselected." : "Who is this going to?"}</p></div>${vendorReview ? sdStepChip("review") : sdStepChip("Selected")}</header>
        <div class="sd-step-body">
          <div class="sd-partner">
            <span class="sd-avatar">${escapeHtml(sdInitials(c.lifnr_name))}</span>
            <div><strong>${escapeHtml(c.lifnr_name)}</strong><p>${c.ctype === "rebalance_memo" ? "Internal · Sahyadri Motors network" : escapeHtml(c.lifnr)}${supplierMetaLine}</p></div>
            ${others.length ? `<button class="sd-link" id="sd-change-supplier">Change</button>` : ""}
          </div>
          ${(d.vendor_options?.length || 0) > 1 ? `
          <div class="sd-vendor-opts">${d.vendor_options.map((o) => `
            <button class="sd-vendor-opt ${o.lifnr === d.vendor.value ? "active" : ""}" data-vendor-opt="${escapeHtml(o.lifnr)}">
              ${o.recommended ? `<span class="sd-reco">✦ Recommended by Compass</span>` : ""}
              <strong>${escapeHtml(o.name)}</strong>
              <small>${o.receipts ? `${o.otd_pct}% on-time · ~${nf.format(o.median_days)}d actual lead · ${o.receipts} receipts` : "No receipt history yet"}</small>
              ${o.lifnr === d.vendor.value ? `<span class="sd-opt-check">✓ Selected</span>` : ""}
            </button>`).join("")}
          </div>
          ${d.vendor_reason ? `<p class="sd-vendor-reason">✦ ${escapeHtml(d.vendor_reason)}</p>` : ""}` : ""}
          ${vendorReview ? sdField("Vendor", d.vendor, "vendor", `${c.lifnr_name} · ${d.vendor.value}`) : ""}
        </div>
      </section>
      ${middleSteps}
      <section class="sd-step">
        <header class="sd-step-head"><span class="sd-step-num">${noteStepNo}</span><div><h3>Customization</h3><p>Anything this document should say to the supplier?</p></div>${c._note ? sdStepChip("added") : sdStepChip("optional")}</header>
        <div class="sd-step-body">
          <textarea class="sd-note" id="sd-custom-note" placeholder="e.g. Mark urgent — feeds the Trekker TRX line">${escapeHtml(c._note)}</textarea>
          <div class="sd-quick"><small>QUICK ADD</small>${SD_QUICK_ADDS.map((q, i) => `<button class="sd-quick-chip" data-quick="${i}">${escapeHtml(q)}</button>`).join("")}</div>
        </div>
      </section>
    </div>

    <aside class="sd-rail">
      <div class="sd-rail-card">
        <header><strong>${escapeHtml(sdTypeLabel[c.ctype])}</strong><span>${escapeHtml(c.case_id)}</span></header>
        ${sdRailRows(c).map(([k, v, s]) => `<div class="sd-rail-row"><small>${escapeHtml(k)}</small><div><strong>${v}</strong><p>${s}</p></div></div>`).join("")}
        <div class="sd-rail-row"><small>Review</small><div><strong class="${reviewLeft ? "sd-review-mark" : "sd-ok-mark"}">${reviewLeft ? `${reviewLeft} field${reviewLeft === 1 ? "" : "s"} need${reviewLeft === 1 ? "s" : ""} your review` : "All fields confirmed"}</strong><p>${reviewLeft ? "confirm the amber fields to unlock" : "ready to generate"}</p></div></div>
        <div class="sd-rail-row"><small>Output</small><div><strong>${escapeHtml(meta.output)}</strong><p>${escapeHtml(meta.outputNote)}</p></div></div>
        <div class="sd-rail-src"><b>Source:</b> live SAP tables — plan from the MRP run, prices from MBEW, lead times and receipts from goods-receipt history · every dispatch is logged under your name.</div>
      </div>
      <button class="primary-button sd-create-btn" id="sd-create" ${canGo ? "" : "disabled"}>${escapeHtml(meta.cta)}</button>
      <button class="outline-button sd-preview-btn" id="sd-preview">Preview draft document</button>
      <button class="outline-button sd-preview-btn" id="sd-studio-reject">Reject with reason</button>
      <p class="sd-rail-note">${c.ctype === "create_po" ? "Creates in ~2 seconds · undoable from the outbox" : "Dispatch is final — sent documents stay on the record"}</p>
    </aside>
  </div>`;

  $$("[data-field-path]", host).forEach((row) => {
    const btn = $(".confirm-btn", row);
    if (!btn) return;
    btn.addEventListener("click", () => {
      const f = sdResolvePath(c.draft, row.dataset.fieldPath);
      const input = $("input", row);
      let value = input.value;
      if (input.type === "date") value = value.replaceAll("-", "");
      else if (input.type === "number") value = Number(value) || f.value;
      f.value = value;
      f.confirmed = true;
      c.review_count = sdCountReview(c.draft);
      renderSdStudio(c);
    });
  });
  on("#sd-back", "click", () => { app.sdView = "list"; renderSupplierDesk(); });
  on("#sd-change-supplier", "click", () => { app.selectedCase = others[0].case_id; renderSdStudio(others[0]); });
  $$("[data-vendor-opt]", host).forEach((b) => b.addEventListener("click", () => {
    const o = (d.vendor_options || []).find((x) => x.lifnr === b.dataset.vendorOpt);
    if (!o || o.lifnr === d.vendor.value) return;
    d.vendor.value = o.lifnr;
    d.vendor.confirmed = true;
    c.lifnr = o.lifnr;
    c.lifnr_name = o.name;
    if (o.receipts) ev.vendor_history = { n: o.receipts, otd: (o.otd_pct || 0) / 100, median_days: o.median_days };
    c.review_count = sdCountReview(c.draft);
    renderSdStudio(c);
  }));
  on("#sd-custom-note", "input", (e) => { c._note = e.target.value; });
  $$("[data-quick]", host).forEach((b) => b.addEventListener("click", () => {
    const text = SD_QUICK_ADDS[Number(b.dataset.quick)];
    c._note = c._note ? `${c._note}\n${text}` : text;
    $("#sd-custom-note").value = c._note;
    renderSdStudio(c);
  }));
  on("#sd-preview", "click", () => sdOpenDoc(c));
  on("#sd-studio-reject", "click", () => openSdRejectDialog(c));
  const create = async () => {
    const buttons = [$("#sd-create")].filter(Boolean);
    buttons.forEach((b) => { b.disabled = true; b.textContent = "Working…"; });
    try {
      c.draft.buyer_note = c._note || "";
      const res = await request(`/api/supplier-desk/cases/${c.case_id}/approve`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ actor: "Aarav Patel", draft: c.draft }),
      });
      app.supplier = res;
      app.sdView = "list";
      const sent = res.outbox.find((x) => x.case_id === c.case_id);
      const docName = c.ctype === "create_po" ? res.result.docs.join(", ") : sdTypeLabel[c.ctype];
      toast(`${docName} ${sdStudioMeta[c.ctype].toast}.`, "Approved");
      renderSupplierDesk();
      if (sent) sdOpenDoc(sent);
    } catch (error) {
      toast(error.message, "Not sent");
      renderSdStudio(c);
    }
  };
  on("#sd-create", "click", create);
}

// ==========================================================================
// The documents: letterhead sheets for every case type, with PDF download
// ==========================================================================

function sdStamp(c) {
  if (c.status === "undone") return `<span class="po-stamp undone">UNDONE</span>`;
  if (c.status === "approved") {
    const label = c.ctype === "create_po" ? "RELEASED" : c.ctype === "scorecard" ? "PUBLISHED" : "DISPATCHED";
    return `<span class="po-stamp">${label}</span>`;
  }
  return `<span class="po-stamp draft">DRAFT</span>`;
}

function sdDocHead(c, docTitle, docNo) {
  const today = new Date();
  const docDate = new Intl.DateTimeFormat("en-IN", { day: "2-digit", month: "short", year: "numeric" }).format(today);
  return `<div class="po-head">
    <div class="po-brand"><span class="po-mark">C</span><div><strong>Compass Motors Ltd</strong><p>Chakan vehicle plant · Plot 12, MIDC Phase II<br>Chakan, Pune 410501, Maharashtra, India<br>GSTIN 27AACCM0000A1Z5 · EKORG 1000</p></div></div>
    <div class="po-title"><h4>${escapeHtml(docTitle)}</h4><strong>${escapeHtml(docNo)}</strong><p>Document date ${docDate} · Currency INR</p>${sdStamp(c)}</div>
  </div>`;
}

function sdDocNote(c) {
  const note = c.draft.buyer_note || c._note || "";
  return note ? `<div class="po-note"><small>Notes to supplier</small><p>${escapeHtml(note).replaceAll("\n", "<br>")}</p></div>` : "";
}

function sdDocFoot(c, awaiting) {
  const created = c.status === "approved" || c.status === "undone";
  return `<div class="po-foot">Drafted by Compass Outreach Desk from live SAP data · ${created ? `Approved by ${escapeHtml(c.actor || "Aarav Patel")} (Material planner)` : awaiting} · Simulated document, demo dataset</div>`;
}

function sdDocument(c) {
  const d = c.draft, ev = c.evidence;
  const created = c.status === "approved" || c.status === "undone";
  if (c.ctype === "create_po") {
    const poNo = created && c.doc ? c.doc : "DRAFT · number assigned on create";
    const total = d.lines.reduce((s, l) => s + (Number(l.qty.value) || 0) * l.unit_price, 0);
    const rows = d.lines.map((l, i) => `<tr><td>${i + 1}0</td><td><b>${escapeHtml(l.matnr)}</b><br>${escapeHtml(l.mat_name)}</td><td class="num">${nf.format(Number(l.qty.value) || 0)}</td><td>${escapeHtml(l.meins || "ST")}</td><td class="num">${nf.format(l.unit_price)}</td><td>${fmtDate(l.eindt)}</td><td class="num">${nf.format((Number(l.qty.value) || 0) * l.unit_price)}</td></tr>`).join("");
    return `<div class="po-sheet">
      ${sdDocHead(c, "Purchase order", poNo)}
      <div class="po-parties">
        <div><small>Supplier</small><strong>${escapeHtml(c.lifnr_name)}</strong><p>Vendor code ${escapeHtml(c.lifnr)} · account group KRED<br>Registered supplier · approved source</p></div>
        <div><small>Ship to</small><strong>Chakan vehicle plant · 1000</strong><p>Inbound Gate 4, MIDC Phase II, Chakan<br>Storage location 0001 · MRP controller M01</p></div>
      </div>
      <table class="po-table"><thead><tr><th>Item</th><th>Material</th><th class="num">Qty</th><th>UoM</th><th class="num">Unit price (₹)</th><th>Delivery</th><th class="num">Value (₹)</th></tr></thead>
      <tbody>${rows}</tbody>
      <tfoot><tr><td colspan="6">Total order value</td><td class="num"><b>₹${nf.format(total)}</b></td></tr></tfoot></table>
      <div class="po-terms">
        <div><small>Payment terms</small><strong>${escapeHtml(sdTermsLabel[d.payment_terms.value] || d.payment_terms.value)}</strong></div>
        <div><small>Delivery terms</small><strong>FOR · Chakan vehicle plant</strong></div>
        <div><small>Confirmation</small><strong>Order acknowledgement within 24h</strong></div>
      </div>
      ${sdDocNote(c)}
      ${sdDocFoot(c, "Awaiting approval — nothing is sent until a named buyer approves")}
    </div>`;
  }
  if (c.ctype === "escalation") {
    const rows = ev.past_due.map((l, i) => `<tr><td>${escapeHtml(l.ebeln)}/${escapeHtml(l.ebelp)}</td><td><b>${escapeHtml(l.matnr)}</b><br>${escapeHtml(l.mat_name)}</td><td class="num">${nf.format(l.open_qty)}</td><td>${fmtDate(l.eindt)}</td><td class="num">${l.days_late}d</td><td>${fmtDate(d.requested_dates[i]?.new_date.value)}</td><td class="num">${nf.format(l.value_inr)}</td></tr>`).join("");
    return `<div class="po-sheet">
      ${sdDocHead(c, "Delivery escalation", created && c.doc ? c.doc : `DRAFT · ${c.case_id}`)}
      <div class="po-parties">
        <div><small>To</small><strong>${escapeHtml(d.to.value)}</strong><p>Vendor code ${escapeHtml(c.lifnr)}</p></div>
        <div><small>From</small><strong>Compass buying team · Chakan</strong><p>Response requested within 48 hours</p></div>
      </div>
      <div class="po-subject"><small>Subject</small><strong>${escapeHtml(d.subject.value)}</strong></div>
      <p class="po-message">${escapeHtml(d.message.value)}</p>
      <table class="po-table"><thead><tr><th>PO line</th><th>Material</th><th class="num">Open qty</th><th>Confirmed</th><th class="num">Late</th><th>Requested</th><th class="num">Value (₹)</th></tr></thead>
      <tbody>${rows}</tbody>
      <tfoot><tr><td colspan="6">Open value past due</td><td class="num"><b>₹${nf.format(ev.total_value)}</b></td></tr></tfoot></table>
      ${ev.drift.length ? `<div class="po-note"><small>Lead-time drift on record</small><p>${ev.drift.map((x) => `${escapeHtml(x.mat_name)}: master data says ${x.plifz} days, deliveries take ~${x.actual}`).join("<br>")}</p></div>` : ""}
      ${sdDocNote(c)}
      ${sdDocFoot(c, "Awaiting approval — the letter is sent only when a named buyer approves")}
    </div>`;
  }
  if (c.ctype === "quality_claim") {
    const refs = ev.gr_refs.map((g) => `${escapeHtml(g.BELNR)} · ${fmtDate(g.BUDAT)} · ${nf.format(g.MENGE)} received`).join("<br>");
    const rets = ev.returns.map((g) => `${escapeHtml(g.BELNR)} · ${fmtDate(g.BUDAT)} · ${nf.format(g.MENGE)} returned`).join("<br>") || "None yet — material blocked on site";
    return `<div class="po-sheet">
      ${sdDocHead(c, "Debit note", created && c.doc ? c.doc : `DRAFT · ${c.case_id}`)}
      <div class="po-parties">
        <div><small>Supplier</small><strong>${escapeHtml(c.lifnr_name)}</strong><p>Vendor code ${escapeHtml(c.lifnr)} · account group KRED</p></div>
        <div><small>Issued by</small><strong>Compass quality &amp; buying · Chakan</strong><p>8D response due ${fmtDate(d.eight_d_due.value)}</p></div>
      </div>
      <div class="po-subject"><small>Reason</small><strong>${escapeHtml(d.reason.value)}</strong></div>
      <table class="po-table"><tbody>
        <tr><td>Rejected quantity</td><td class="num"><b>${nf.format(d.claim_qty.value)}</b> units</td></tr>
        <tr><td>Unit valuation</td><td class="num">₹${nf.format(ev.unit_price)}</td></tr>
        <tr><td><b>Debit amount</b></td><td class="num"><b>₹${nf.format(d.claim_amount.value)}</b></td></tr>
      </tbody></table>
      <div class="po-parties">
        <div><small>Goods-receipt references</small><p>${refs}</p></div>
        <div><small>Return movements (122)</small><p>${rets}</p></div>
      </div>
      ${sdDocNote(c)}
      ${sdDocFoot(c, "Awaiting approval — the claim is raised only when a named approver signs off")}
    </div>`;
  }
  if (c.ctype === "rebalance_memo") {
    const isTransfer = d.memo_kind === "transfer";
    return `<div class="po-sheet">
      ${sdDocHead(c, isTransfer ? "Stock transfer order" : "Liquidation review", created && c.doc ? c.doc : `DRAFT · ${c.case_id}`)}
      <div class="po-parties">
        <div><small>To</small><strong>${escapeHtml(c.lifnr_name)}</strong><p>Internal · Sahyadri Motors network</p></div>
        <div><small>From</small><strong>Compass supply planning · Chakan</strong><p>Raised from the Rebalance Agent's verified recommendation</p></div>
      </div>
      <table class="po-table"><thead><tr><th>Material</th><th class="num">Quantity</th>${isTransfer ? `<th>From</th><th>To</th>` : `<th class="num">Plan target</th>`}<th>Need by</th><th class="num">Value (₹)</th></tr></thead>
      <tbody><tr><td><b>${escapeHtml(ev.matnr)}</b><br>${escapeHtml(ev.mat_name)}</td><td class="num">${nf.format(Number(d.qty.value) || 0)} ${escapeHtml(ev.meins || "ST")}</td>${isTransfer ? `<td>${escapeHtml(ev.from_name)}</td><td>Chakan vehicle plant · 1000</td>` : `<td class="num">${nf.format(ev.target_qty)}</td>`}<td>${fmtDate(d.need_by.value)}</td><td class="num">${nf.format(ev.value_inr)}</td></tr></tbody></table>
      <div class="po-subject"><small>Instruction</small></div>
      <p class="po-message">${escapeHtml(d.instruction.value)}</p>
      <div class="po-note"><small>Why Compass raised this</small><p>${escapeHtml(ev.rationale)}</p></div>
      ${sdDocNote(c)}
      ${sdDocFoot(c, "Awaiting approval — the instruction is issued only when a named planner approves")}
    </div>`;
  }
  const grades = { A: "Preferred partner", B: "On track", C: "Improvement needed", D: "Escalation level" };
  return `<div class="po-sheet">
    ${sdDocHead(c, "Supplier scorecard", created && c.doc ? c.doc : `DRAFT · ${c.case_id}`)}
    <div class="po-parties">
      <div><small>Supplier</small><strong>${escapeHtml(c.lifnr_name)}</strong><p>Vendor code ${escapeHtml(c.lifnr)}</p></div>
      <div><small>Review period</small><strong>Last ${ev.period_days} days</strong><p>${ev.receipts} goods receipts evaluated</p></div>
    </div>
    <div class="po-grade-row">
      <div class="po-grade">${escapeHtml(d.grade.value)}</div>
      <div class="po-grade-copy"><strong>${escapeHtml(grades[d.grade.value] || "Rated")}</strong><p>${escapeHtml(d.grade.note || "")}</p></div>
    </div>
    <div class="po-terms">
      <div><small>On-time delivery</small><strong>${Math.round(ev.otd * 100)}%</strong></div>
      <div><small>Quality</small><strong>${nf.format(ev.ppm)} PPM</strong></div>
      <div><small>Spend</small><strong>${fmtMoney(ev.spend)}</strong></div>
    </div>
    <table class="po-table"><tbody>
      <tr><td>Responsiveness</td><td class="num">${escapeHtml(d.responsiveness.value)}</td></tr>
      <tr><td>Collaboration</td><td class="num">${escapeHtml(d.collaboration.value)}</td></tr>
      <tr><td>Summary</td><td class="num">${escapeHtml(d.summary.value)}</td></tr>
    </tbody></table>
    ${sdDocNote(c)}
    ${sdDocFoot(c, "Awaiting approval — published to the supplier only when a named buyer approves")}
  </div>`;
}

const SD_DOC_CSS = `
  body { font: 13px/1.45 "Satoshi","Segoe UI",system-ui,sans-serif; color: #1d1d1f; margin: 24px; background: #fff; }
  .po-sheet { max-width: 740px; margin: 0 auto; font-size: 12.5px; }
  .po-head { display: flex; justify-content: space-between; gap: 18px; border-bottom: 2px solid #1d1d1f; padding-bottom: 16px; }
  .po-brand { display: flex; gap: 11px; }
  .po-mark { width: 34px; height: 34px; border-radius: 9px; background: #e85a30; color: #fff; display: grid; place-items: center; font-weight: 800; font-size: 16px; }
  .po-brand p { margin: 3px 0 0; color: #5e5d62; font-size: 11px; line-height: 1.5; }
  .po-title { text-align: right; }
  .po-title h4 { margin: 0; text-transform: uppercase; letter-spacing: .14em; font-size: 12px; color: #5e5d62; }
  .po-title strong { font-size: 15px; }
  .po-title p { margin: 3px 0 6px; color: #929097; font-size: 11px; }
  .po-stamp { display: inline-block; border: 2px solid #27845b; color: #27845b; border-radius: 6px; padding: 2px 10px; font-size: 10.5px; font-weight: 800; letter-spacing: .1em; transform: rotate(-2deg); }
  .po-stamp.draft { border-color: #b86b14; color: #b86b14; }
  .po-stamp.undone { border-color: #929097; color: #929097; text-decoration: line-through; }
  .po-parties { display: grid; grid-template-columns: 1fr 1fr; gap: 18px; padding: 15px 0; }
  .po-parties small, .po-terms small, .po-note small, .po-subject small { display: block; color: #929097; font-size: 9.5px; font-weight: 800; letter-spacing: .08em; text-transform: uppercase; margin-bottom: 3px; }
  .po-parties p { margin: 3px 0 0; color: #5e5d62; font-size: 11.5px; line-height: 1.5; }
  .po-subject { margin-bottom: 10px; }
  .po-message { color: #1d1d1f; margin: 0 0 14px; }
  .po-table { width: 100%; border-collapse: collapse; margin: 4px 0 14px; }
  .po-table th { text-align: left; font-size: 10px; text-transform: uppercase; letter-spacing: .05em; color: #929097; border-bottom: 1.5px solid #1d1d1f; padding: 7px 8px; }
  .po-table td { padding: 9px 8px; border-bottom: 1px solid #e6e5e5; vertical-align: top; }
  .po-table .num { text-align: right; }
  .po-table tfoot td { border-bottom: none; border-top: 1.5px solid #1d1d1f; font-weight: 700; }
  .po-terms { display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; padding: 4px 0 12px; }
  .po-note { border: 1px dashed #d8d6d4; border-radius: 8px; padding: 10px 13px; margin-bottom: 12px; background: #fff7e7; }
  .po-note p { margin: 0; font-size: 11.5px; }
  .po-grade-row { display: flex; align-items: center; gap: 16px; padding: 6px 0 14px; }
  .po-grade { width: 64px; height: 64px; border-radius: 50%; border: 3px solid #27845b; color: #27845b; display: grid; place-items: center; font-size: 30px; font-weight: 800; }
  .po-grade-copy p { margin: 2px 0 0; color: #5e5d62; font-size: 11.5px; }
  .po-foot { border-top: 1px solid #e6e5e5; padding-top: 11px; color: #929097; font-size: 10.5px; line-height: 1.5; }
  @media print { body { margin: 0; } }
`;

function sdDocTitle(c) {
  const created = c.status === "approved" || c.status === "undone";
  return created && c.doc ? c.doc : `${sdTypeLabel[c.ctype]} draft · ${c.case_id}`;
}

function sdDownloadDoc(c) {
  const w = window.open("", "_blank");
  if (!w) { toast("Allow pop-ups for this site to download the document.", "Download"); return; }
  w.document.write(`<!doctype html><html><head><meta charset="utf-8"><title>${escapeHtml(sdDocTitle(c))}</title><style>${SD_DOC_CSS}</style></head><body>${sdDocument(c)}</body></html>`);
  w.document.close();
  w.focus();
  setTimeout(() => w.print(), 400);
}

function sdOpenDoc(c) {
  const dialog = $("#action-dialog");
  $("#dialog-content").innerHTML = `<div class="dialog-body po-body">
    <div class="po-dialog-bar"><span class="ai-badge">▤ ${sdTypeLabel[c.ctype]}</span><button class="outline-button" id="sd-doc-download">⤓ Download PDF</button></div>
    ${sdDocument(c)}</div>`;
  dialog.classList.add("wide");
  dialog.addEventListener("close", () => dialog.classList.remove("wide"), { once: true });
  $("#sd-doc-download").addEventListener("click", () => sdDownloadDoc(c));
  dialog.showModal();
}

function sdCountReview(node) {
  if (Array.isArray(node)) return node.reduce((s, v) => s + sdCountReview(v), 0);
  if (node && typeof node === "object") {
    const self = node.confidence === "review" && !node.confirmed ? 1 : 0;
    return self + Object.values(node).reduce((s, v) => s + sdCountReview(v), 0);
  }
  return 0;
}

function openSdRejectDialog(c) {
  $("#dialog-content").innerHTML = `<div class="dialog-body">
    <span class="ai-badge">✕ Reject case</span>
    <h2>Why isn't this the right call?</h2>
    <p>${escapeHtml(c.title)} — the reason goes on the audit trail and helps the agent learn what not to raise.</p>
    <label class="field-label">Reason<input id="sd-reject-reason" placeholder="e.g. handled by phone, supplier already confirmed recovery"></label>
    <div class="dialog-actions"><button class="outline-button" id="dialog-cancel">Cancel</button><button class="primary-button" id="dialog-confirm">Reject case</button></div>
  </div>`;
  const dialog = $("#action-dialog");
  dialog.showModal();
  $("#dialog-cancel").addEventListener("click", () => dialog.close());
  $("#dialog-confirm").addEventListener("click", async () => {
    const reason = $("#sd-reject-reason").value.trim();
    if (!reason) { toast("A reason is required to reject.", "Outreach Desk"); return; }
    try {
      app.supplier = await request(`/api/supplier-desk/cases/${c.case_id}/reject`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ actor: "Aarav Patel", reason }),
      });
      dialog.close();
      toast("Case rejected — kept on the audit trail.", "Outreach Desk");
      renderSupplierDesk();
    } catch (error) { toast(error.message, "Outreach Desk"); }
  });
}

function renderSdOutbox() {
  const host = $("#sd-outbox");
  const items = app.supplier?.outbox || [];
  host.innerHTML = items.length ? items.map((c) => `
    <article class="section-card sd-sent">
      <div class="sd-sent-head">
        <div><span class="ai-badge">${sdTypeIcon[c.ctype] || "✉"} ${sdTypeLabel[c.ctype]}</span><h3>${escapeHtml(c.lifnr_name || c.title)}</h3><p>${escapeHtml(c.title)}</p></div>
        <div class="sd-sent-meta"><strong>${escapeHtml(c.doc || "—")}</strong><small>${c.status === "undone" ? "Undone" : `Approved by ${escapeHtml(c.actor)}`} · ${escapeHtml((c.updated_at || "").slice(0, 16).replace("T", " "))}</small>${c.verify_note ? `<em>${escapeHtml(c.verify_note)}</em>` : ""}</div>
      </div>
      <div class="rec-actions">
        <button class="outline-button" data-sd-view="${c.case_id}">View document</button>
        ${c.ctype === "create_po" && c.status === "approved" ? `<button class="outline-button" data-sd-undo="${c.case_id}">Undo PO creation</button>` : ""}
      </div>
    </article>`).join("") : `<div class="empty-state">Nothing dispatched yet — approve a case and it lands here with its full paper trail.</div>`;
  $$("[data-sd-view]", host).forEach((b) => b.addEventListener("click", () => {
    const c = items.find((x) => x.case_id === b.dataset.sdView);
    if (c) sdOpenDoc(c);
  }));
  $$("[data-sd-undo]", host).forEach((b) => b.addEventListener("click", async () => {
    try {
      app.supplier = await request(`/api/supplier-desk/cases/${b.dataset.sdUndo}/undo`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ actor: "Aarav Patel" }),
      });
      toast("PO creation reversed from its before-image — the plan is re-verified.", "Undone");
      renderSupplierDesk();
    } catch (error) { toast(error.message, "Outreach Desk"); }
  }));
}

function workMatches(item) {
  const query = $("#work-search")?.value.trim().toLowerCase() || "";
  const queryMatch = !query || `${item.title} ${item.material_name} ${item.source} ${item.assignee}`.toLowerCase().includes(query);
  const filterMatch = app.workFilter === "all" || item.priority === app.workFilter
    || (app.workFilter === "mine" && item.assignee === "Aarav Patel")
    || (app.workFilter === "ai" && item.ai_flagged);
  return queryMatch && filterMatch;
}

function renderWorkflow() {
  const columns = [
    ["awaiting", "Awaiting action"], ["in_progress", "In progress"],
    ["review", "Peer review"], ["resolved", "Resolved"],
  ];
  const open = app.workflow.filter((item) => item.status !== "resolved");
  const withSolution = open.filter((item) => item.ai_flagged);
  const linkedValue = open.reduce((sum, item) => sum + (item.value_inr || 0), 0);
  const assigned = open.filter((item) => item.assignee && item.assignee !== "Unassigned");
  $("#resolution-stats").innerHTML = [
    ["⚠", "Open alerts", nf.format(open.length), `${app.workflow.length - open.length} resolved`, "danger"],
    ["✦", "Alerts with AI solutions", nf.format(withSolution.length), `${open.length ? Math.round(100 * withSolution.length / open.length) : 0}% of open alerts`, "ai"],
    ["₹", "Linked plan value", fmtMoney(linkedValue), "Order & supply value tied to this work", "value"],
    ["◔", "Assigned to peers", nf.format(assigned.length), `${open.length - assigned.length} still unassigned`, ""],
  ].map(([icon, label, value, note, tone]) => `<div class="stat-tile ${tone}"><span class="stat-icon">${icon}</span><div><small>${escapeHtml(label)}</small><strong>${escapeHtml(value)}</strong><em>${escapeHtml(note)}</em></div></div>`).join("");
  const filtered = app.workflow.filter(workMatches);
  $("#kanban").innerHTML = columns.map(([status, label]) => {
    const items = filtered.filter((item) => item.status === status);
    return `<section class="kanban-column" data-column="${status}"><div class="column-head"><h3>${label}</h3><span>${items.length}</span></div>${items.map(workCard).join("")}${items.length ? "" : `<div class="empty-state">No work here.</div>`}</section>`;
  }).join("");
  $$(".assignee-select", $("#kanban")).forEach((select) => select.addEventListener("change", () => updateWorkflow(select.dataset.itemId, { assignee: select.value })));
  $$('[data-work-open]', $("#kanban")).forEach((button) => button.addEventListener("click", () => openWorkflowItem(button.dataset.workOpen)));
  $$('[data-work-advance]', $("#kanban")).forEach((button) => button.addEventListener("click", () => advanceWorkflow(button.dataset.workAdvance)));
  renderChrome();
}

function workCard(item) {
  const nextLabel = { awaiting: "Start", in_progress: "Send to review", review: "Resolve", resolved: "Reopen" }[item.status];
  return `<article class="work-card"><div class="work-top"><span class="source-tag">${escapeHtml(item.source)}</span><span class="priority-pill priority-${escapeHtml(item.priority)}">${escapeHtml(item.priority)}</span></div><h4>${escapeHtml(item.title)}</h4><p class="work-material">${escapeHtml(item.material_name)}${item.material ? ` · ${escapeHtml(item.material)}` : ""}</p>${item.ai_flagged ? `<div class="ai-flag"><b>✦ AI flagged</b><br>${escapeHtml(String(item.ai_note || "").slice(0, 150))}${String(item.ai_note || "").length > 150 ? "…" : ""}</div>` : ""}<div class="work-footer"><select class="assignee-select" data-item-id="${item.item_id}" aria-label="Assign ${escapeHtml(item.title)}"><option${item.assignee === "Unassigned" ? " selected" : ""}>Unassigned</option><option${item.assignee === "Aarav Patel" ? " selected" : ""}>Aarav Patel</option><option${item.assignee === "Neha Kulkarni" ? " selected" : ""}>Neha Kulkarni</option><option${item.assignee === "Sameer Mehta" ? " selected" : ""}>Sameer Mehta</option><option${item.assignee === "Priya Shah" ? " selected" : ""}>Priya Shah</option></select><span><button class="outline-button" data-work-open="${item.item_id}">Open</button> <button class="advance-button" data-work-advance="${item.item_id}">${nextLabel} →</button></span></div></article>`;
}

async function updateWorkflow(itemId, payload) {
  const current = app.workflow.find((item) => item.item_id === itemId);
  if (current) Object.assign(current, payload);
  renderWorkflow();
  try {
    const result = await request(`/api/workflow/${encodeURIComponent(itemId)}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    app.workflow = result.items;
    renderWorkflow();
    toast("Ownership and workflow state saved for the team.", "Updated");
  } catch {
    toast("Saved for this session; shared sync will resume when available.", "Offline");
  }
}

function advanceWorkflow(itemId) {
  const item = app.workflow.find((x) => x.item_id === itemId);
  if (!item) return;
  const next = { awaiting: "in_progress", in_progress: "review", review: "resolved", resolved: "in_progress" }[item.status];
  updateWorkflow(itemId, { status: next, assignee: item.assignee === "Unassigned" ? "Aarav Patel" : item.assignee });
}

function openWorkflowItem(itemId) {
  const item = app.workflow.find((x) => x.item_id === itemId);
  if (!item) return;
  const hasExecutable = (app.data.supply?.recs || []).some((r) => r.rec_id === item.source_id) || (app.data.queue || []).some((q) => q.action_id === item.source_id);
  if (hasExecutable) openActionDialog(item.source_id);
  else if (item.kind === "buy") gotoRoute("material", item.material);
  else gotoRoute("rebalance", item.material);
}

function openActionDialog(sourceId) {
  const rec = (app.data.supply?.recs || []).find((r) => r.rec_id === sourceId);
  const action = (app.data.queue || []).find((q) => q.action_id === sourceId);
  if (!rec && !action) return;
  const isAction = Boolean(action);
  const title = isAction ? action.title : `${rec.rtype === "buy" ? "Create PO" : rec.rtype === "transfer" ? "Release stock transfer" : "Cancel excess supply"}`;
  const description = isAction ? action.tradeoffs : rec.rationale;
  const owner = isAction ? action.approver : rec.approver;
  const value = isAction ? action.value_inr : rec.value_inr;
  $("#dialog-content").innerHTML = `<div class="dialog-body"><span class="ai-badge">✦ AI prepared action</span><h2>${escapeHtml(title)}</h2><p>${escapeHtml(description)}</p><div class="dialog-summary"><div><span>Material</span><b>${escapeHtml(rec?.mat_name || "Multiple materials")}</b></div>${rec ? `<div><span>Quantity</span><b>${nf.format(rec.qty)} ${escapeHtml(rec.meins)}</b></div>` : ""}<div><span>Financial impact</span><b>${fmtMoney(value)}</b></div><div><span>Named approver</span><b>${escapeHtml(owner || "Planner")}</b></div><div><span>Governance</span><b>Human approval required</b></div></div><div class="dialog-actions"><button class="outline-button" id="dialog-cancel">Cancel</button><button class="primary-button" id="dialog-confirm">${isAction ? "Approve action" : rec.rtype === "buy" ? "Create purchase order" : rec.rtype === "transfer" ? "Release transfer" : "Confirm cancellation"}</button></div></div>`;
  const dialog = $("#action-dialog");
  dialog.showModal();
  $("#dialog-cancel").addEventListener("click", () => dialog.close());
  $("#dialog-confirm").addEventListener("click", () => executeAction({ rec, action, button: $("#dialog-confirm") }));
}

async function executeAction({ rec, action, button }) {
  button.disabled = true;
  button.textContent = "Executing…";
  try {
    if (rec) {
      await request(`/api/supply/recs/${encodeURIComponent(rec.rec_id)}/release`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ actor: rec.approver || "Material planner", qty: rec.qty }) });
    } else {
      await request(`/api/actions/${encodeURIComponent(action.action_id)}/approve`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ actor: action.approver || "Material planner" }) });
    }
    $("#action-dialog").close();
    toast("Action executed and verified against the refreshed plan.", "Verified");
    await boot({ quiet: true });
  } catch (error) {
    toast(error.message, "Action failed");
    button.disabled = false;
    button.textContent = "Try again";
  }
}

const dats2iso = (d) => d && String(d).length === 8 ? `${d.slice(0, 4)}-${d.slice(4, 6)}-${d.slice(6, 8)}` : "";
const iso2dats = (iso) => (iso || "").replaceAll("-", "");

const PO_STAGES = ["✦ Reading the 60-day plan…", "✦ Scoring suppliers on delivery record…", "✦ Sizing the order to the target…", "✦ Pricing & scheduling delivery…"];

async function openPoDraftDialog() {
  const button = $("#ai-po-btn");
  button.disabled = true;
  let stage = 0;
  button.textContent = PO_STAGES[0];
  const stager = setInterval(() => { button.textContent = PO_STAGES[Math.min(++stage, PO_STAGES.length - 1)]; }, 650);
  tickerFlash("Drafting a purchase order…");
  try {
    const draft = await request(`/api/materials/${encodeURIComponent(app.selectedMaterial)}/po-draft`);
    clearInterval(stager);
    const dialog = $("#action-dialog");
    $("#dialog-content").innerHTML = `<div class="dialog-body">
      <span class="ai-badge">✦ AI-drafted purchase order${draft.source === "supply_planner" ? " · from today’s plan" : ""}</span>
      <h2>Purchase order · ${escapeHtml(draft.mat_name)}</h2>
      <p>${escapeHtml(draft.rationale)}</p>
      ${draft.leadtime_note ? `<p class="dialog-note">${escapeHtml(draft.leadtime_note)}</p>` : ""}
      <div class="dialog-summary">
        <div><span>Supplier</span><b>${escapeHtml(draft.lifnr_name || "No vendor on record")}</b></div>
        <div><span>Lead time</span><b>${nf.format(draft.leadtime_days)} days (from receipt history)</b></div>
        <div><span>Unit price</span><b>${fmtMoney(draft.unit_price)}</b></div>
        <div><span>Plan target</span><b>${nf.format(draft.target_qty)} ${escapeHtml(draft.meins)}</b></div>
      </div>
      <div class="po-form">
        <label class="field-label">Quantity (${escapeHtml(draft.meins)})<input type="number" id="po-qty" min="1" step="1" value="${Math.round(draft.qty)}"></label>
        <label class="field-label">Delivery date<input type="date" id="po-date" value="${dats2iso(draft.eindt)}"></label>
        <div class="po-total"><span>Order value</span><b id="po-total">${fmtMoney(draft.value_inr)}</b></div>
      </div>
      <div class="dialog-actions"><button class="outline-button" id="dialog-cancel">Cancel</button><button class="primary-button" id="dialog-confirm">Create purchase order</button></div>
    </div>`;
    dialog.showModal();
    $("#po-qty").addEventListener("input", () => {
      $("#po-total").textContent = fmtMoney((Number($("#po-qty").value) || 0) * draft.unit_price);
    });
    $("#dialog-cancel").addEventListener("click", () => dialog.close());
    $("#dialog-confirm").addEventListener("click", async () => {
      const qty = Number($("#po-qty").value);
      if (!qty || qty <= 0) { toast("Enter a positive quantity.", "Check the draft"); return; }
      const confirm = $("#dialog-confirm");
      confirm.disabled = true;
      confirm.textContent = "Creating PO…";
      try {
        const response = await request(`/api/materials/${encodeURIComponent(app.selectedMaterial)}/po-create`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ actor: "Material planner", qty, eindt: iso2dats($("#po-date").value) || null }),
        });
        dialog.close();
        toast(`${response.result.docs?.join(", ") || "Purchase order"} created — ${response.result.note}`, "PO created");
        await boot({ quiet: true });
      } catch (error) {
        toast(error.message, "PO failed");
        confirm.disabled = false;
        confirm.textContent = "Try again";
      }
    });
  } catch (error) {
    toast(error.message, "Cannot draft PO");
  } finally {
    clearInterval(stager);
    button.disabled = false;
    button.textContent = "✦ Draft purchase order (AI)";
  }
}

async function runDailyReview() {
  const button = $("#daily-review");
  button.disabled = true;
  button.innerHTML = "AI reviewing…";
  try {
    const response = await fetch("/api/agent/scan", { method: "POST" });
    if (!response.ok) throw new Error("The daily review could not be completed.");
    await response.text();
    await boot({ quiet: true });
    toast("All materials reviewed; priorities and actions are current.", "AI review complete");
  } catch (error) {
    toast(error.message, "Review failed");
  } finally {
    button.disabled = false;
    button.innerHTML = "Run AI review <span>↗</span>";
  }
}

// ---------------------------------------------------------------- daily digest

async function loadDigest(force = false) {
  if (app.digest && !force) { renderDigest(); return; }
  $("#digest-stories").innerHTML = `<div class="skeleton-tile"><i></i><i class="wide"></i><i></i></div>`.repeat(3);
  try {
    app.digest = await request("/api/digest");
    renderDigest();
  } catch (error) {
    $("#digest-stories").innerHTML = `<div class="empty-state">The briefing could not be written: ${escapeHtml(error.message)}</div>`;
  }
}

// ---------------------------------------------------------------- dataset page

const DATASET_TABLE_NOTES = {
  MARA: "Master list of every part and vehicle",
  MAKT: "Plain-language name for each part",
  MARC: "Planning rules per plant — safety stock, lead time, who plans it",
  MARD: "What's on the shelf right now, per storage location",
  MBEW: "What each part is worth, in ₹",
  MAST: "Links a product to its recipe",
  STKO: "Recipe header — base quantity and status",
  STPO: "Recipe lines — which parts go in, and how many",
  VBAK: "Build-program order — model, volume and value committed",
  VBAP: "Program lines — which vehicle, how many, at what value",
  VBEP: "Weekly build targets, week by week",
  KNA1: "Where finished vehicles go — the company's regional yards",
  PLAF: "Planned orders — what MRP intends to build or buy",
  AFKO: "Live production orders — dates and quantities",
  AFPO: "What each production order delivers",
  RESB: "Parts each order will pull from stock",
  EBAN: "Purchase requests waiting to become orders",
  EKKO: "Purchase order header — supplier, date, payment terms",
  EKPO: "Purchase order lines — part, quantity, price",
  EKET: "Supplier delivery promises, date by date",
  EKBE: "Goods-receipt history — what actually arrived, and when",
  LFA1: "Supplier directory — the Tier-1 vendors",
  MDKP: "One planning file per part — header of the day-by-day view",
  MDTB: "The day-by-day stock projection, with warning flags",
  T458A: "Dictionary of the warning messages",
  ZCAUSE: "Problems the agent found, with diagnosis and impact",
  ZACTION: "Fixes the agent proposed — approved, rejected or executed",
  ZSPLAN: "Supply plans — buy, transfer or reduce recommendations",
  ZLOG: "Audit trail of everything the agent and users did",
  ZCONFIG: "Agent settings — approval rules and limits",
};

const DATASET_MODULES = [
  { name: "The build program", tag: "SAP SD · Demand", icon: "◈",
    blurb: "Head office commits weekly build targets per model, dispatched to the company's regional vehicle yards. These are the goals the plants must hit — everything else works back from them.",
    tables: ["VBAK", "VBAP", "VBEP", "KNA1"] },
  { name: "Product recipes", tag: "SAP PP · Bills of material", icon: "☰",
    blurb: "Every vehicle is assembled from in-house aggregates (engines, gearboxes, battery packs), and every aggregate from bought-in parts — a two-level recipe.",
    tables: ["MAST", "STKO", "STPO"] },
  { name: "Making", tag: "SAP PP · Production", icon: "⚙",
    blurb: "Production orders build the vehicles and aggregates. Each order reserves exactly the parts it will consume, so shortages can be traced to a specific build.",
    tables: ["AFKO", "AFPO", "PLAF", "RESB"] },
  { name: "Buying", tag: "SAP MM · Purchasing", icon: "⇣",
    blurb: "Open purchase orders with promised delivery dates, plus months of receipt history — so you can see which suppliers actually deliver on time.",
    tables: ["EBAN", "EKKO", "EKPO", "EKET", "EKBE", "LFA1"] },
  { name: "Parts catalogue & stock", tag: "SAP MM · Materials", icon: "▦",
    blurb: "Who every part is: its name, its planning rules at each plant, how many sit on the shelf today, and what they are worth.",
    tables: ["MARA", "MAKT", "MARC", "MARD", "MBEW"] },
  { name: "The daily plan", tag: "SAP PP · MRP results", icon: "◷",
    blurb: "SAP's stock/requirements view (the MD04 screen): a day-by-day balance for every part, with a warning message wherever something will go wrong.",
    tables: ["MDKP", "MDTB", "T458A"] },
  { name: "Compass workspace", tag: "Custom Z-tables", icon: "✦",
    blurb: "Not standard SAP — this is where Compass keeps its own findings, proposed fixes and audit trail. Real SAP projects name their custom tables Z* too.",
    tables: ["ZCAUSE", "ZACTION", "ZSPLAN", "ZLOG", "ZCONFIG"] },
];

const DATASET_STORYLINES = [
  ["Supplier running late", "Dashboard mouldings, door trims and bumpers from one supplier arrive two weeks after the line needs them."],
  ["Lead time on paper is wrong", "Castings supposedly take 7 days; receipt history shows about 24. Orders raised on the paper number are already overdue."],
  ["Out-of-date safety stock", "A fastener kit carries a safety cushion five times its real usage, setting off phantom shortage alarms."],
  ["Bought too much", "That inflated cushion also triggered an oil-filter order nobody actually needs."],
  ["Stock in the wrong plant", "Chakan is short of engine ECUs while the Nashik depot holds plenty — a transfer beats a new buy."],
  ["Planned order stuck in the past", "A purchase plan for hose clamps slipped past its start date and nobody converted it into a real order."],
  ["Good stock stuck in quality", "Seat sets failed incoming inspection and sit blocked in the warehouse while the line runs dry."],
  ["Gap below the minimum order", "The battery-cell shortfall is smaller than the supplier's minimum order quantity — someone has to decide."],
  ["Two suppliers, one reliable", "Tyre history alternates between a chronically late main supplier and a punctual alternate."],
  ["A program got scrapped", "CNG kits were bought for a planned production increase that head office later cancelled — the stock is now surplus."],
  ["Dead stock from old models", "Halogen lamps and CD head units from discontinued variants: stocked, valued, never used."],
  ["Most parts just behave", "The majority of materials run smoothly, so the troubled ones stand out — like real life."],
];

const DATASET_USES_LIVE = [
  ["Spot problems before the line stops", "The control tower reads the day-by-day plan and flags run-out risk, late supply and excess for every part."],
  ["Explain why, not just what", "The agent walks orders, receipts and planning rules to say “this PO lands two weeks late” or “this safety stock is stale”."],
  ["Propose fixes a person approves", "Resolution Hub: expedite an order, transfer from Nashik, fix a lead time, release blocked stock — every action approved, logged and undoable."],
  ["Plan 60 days ahead per material", "The material workbench charts the projected balance from stock, incoming orders and planned consumption."],
  ["Check suppliers against reality", "Promised lead times are compared with actual receipt history to show who really delivers on time."],
  ["Move stock where it works harder", "Rebalance weighs both plants' stock and demand, values each move, and lines up liquidation for excess and slow movers."],
  ["Draft purchase orders", "The AI drafts a purchase order with supplier, quantity and price pre-filled from the data, for a person to confirm."],
  ["Brief the team every morning", "The Daily Digest and the copilot answer questions from the same tables — one source of truth."],
];

const DATASET_SCM_DOMAINS = [
  { name: "Plan — the build program", icon: "◔", copy: "Everything starts with the weekly targets per model and when each batch is due.",
    items: [
      ["Sense program shifts early", "Target history per model shows which vehicles are ramping up and which are winding down.", ["VBAK", "VBEP"]],
      ["Target vs. confirmed", "Where confirmed weekly output falls short of the target — goal risk visible before month-end.", ["VBEP"]],
      ["One production & supply plan", "Balance the six-week build schedule against factory output and vendor deliveries in a single view.", ["VBEP", "AFKO", "EKET"]],
      ["Scrapped-program ripple", "When head office pulls a program, trace which purchases and builds instantly became surplus.", ["VBAP", "EKPO"]],
    ] },
  { name: "Inventory", icon: "▦", copy: "The classic questions: how much to hold, where to hold it, and what it costs to be wrong.",
    items: [
      ["Right-size every safety stock", "Use service levels and real demand swings to set the cushion per part — not just fix the one that's obviously stale.", ["MARC", "RESB"]],
      ["ABC / XYZ segmentation", "Split parts by value and by demand steadiness, then give each class its own stocking rule.", ["MBEW", "RESB"]],
      ["Days-of-cover heatmap", "One glance across every part and both plants: where stock is fat, where it's thin, and when it flips.", ["MDTB", "MARD"]],
      ["Cash in quality limbo", "Age and value of stock blocked in inspection, by supplier — money parked in the warehouse.", ["MARD", "LFA1"]],
      ["Where to hold the buffer", "Line-side at Chakan or pooled at the Nashik depot — a two-plant stocking strategy per part.", ["MARD", "MARC"]],
    ] },
  { name: "Source — buying & suppliers", icon: "⇣", copy: "Whom to buy from, how much at a time, and what it does to cash.",
    items: [
      ["Supplier scorecards", "An on-time-delivery league table across all vendors, from promise vs. receipt — to guide who gets the next contract.", ["EKET", "EKBE"]],
      ["Split the business two ways", "Set dual-sourcing shares from measured reliability, not gut feel — the tyre history is already in there.", ["EKBE", "LFA1"]],
      ["MOQ & lot-size tuning", "Weigh supplier minimum-order rules against the cost of holding stock you don't need yet.", ["MARC", "MBEW"]],
      ["Price-variance watch", "Spot purchase prices drifting away from each part's standard cost before the month-end surprise.", ["EKPO", "MBEW"]],
    ] },
  { name: "Make — production", icon: "⚙", copy: "Turning parts into vehicles — and knowing exactly what stops when a part is missing.",
    items: [
      ["Line-stoppage countdown", "Trace each missing part to the exact builds and vehicle orders it stops, and the revenue behind them.", ["RESB", "STPO", "VBAP"]],
      ["Which build slips, and why", "Pegging links every shortage to specific program commitments — so allocation can follow priority, not chance.", ["RESB", "VBAK"]],
      ["Slipped-order monitor", "Planned orders that drifted past their start date, aging day by day until someone converts or kills them.", ["PLAF"]],
      ["Program-pegged EV builds", "The EV models are built to order — follow each committed vehicle from program line to production order.", ["AFPO", "VBAK"]],
    ] },
  { name: "Deliver — logistics", icon: "⇄", copy: "Trucks in, trucks out, and trucks between the two plants.",
    items: [
      ["Inbound control tower", "Every shipment in transit against its promised date — late trucks flagged before they reach the gate.", ["EKET", "EKBE"]],
      ["Truck vs. new order", "When a plant-to-plant transfer from Nashik beats buying again: transit time against supplier lead time.", ["MARD", "EKKO"]],
      ["Dispatch readiness", "This week's dispatch targets against finished vehicles actually on hand — catch the miss on Monday, not Friday.", ["VBEP", "MARD"]],
      ["Milk-run consolidation", "Group buys from vendors in the same city into shared truck routes and fewer part-empty trips.", ["LFA1", "EKET"]],
      ["On-time by region", "Promised vs. likely handover per region yard — see which goal slips before it slips.", ["VBEP", "MDTB"]],
    ] },
  { name: "Money & what-if", icon: "₹", copy: "The same tables read as rupees instead of quantities.",
    items: [
      ["What a vehicle really costs", "Roll the recipe against part prices and compare with the selling price for a live margin per model.", ["STPO", "MBEW", "VBAP"]],
      ["Working-capital dashboard", "Stock value, days of inventory and avoidable spend in one place — the CFO view of the warehouse.", ["MBEW", "MARD"]],
      ["Cash-flow forecast", "Open order values plus payment terms show when money actually leaves the bank.", ["EKKO", "EKET"]],
      ["What-if simulations", "Re-run the planning engine with changed lead times, dates or demand and compare outcomes before committing.", ["MDTB"]],
    ] },
];

async function loadDataset(force = false) {
  if (app.dataset && !force) { renderDataset(); return; }
  try {
    app.dataset = await request("/api/dataset");
    renderDataset();
  } catch (error) {
    $("#dataset-root").innerHTML = `<div class="empty-state">The dataset overview could not be loaded: ${escapeHtml(error.message)}</div>`;
  }
}

function renderDataset() {
  const ds = app.dataset;
  const f = ds.facts;
  const maxRows = Math.max(...Object.values(ds.tables).map((t) => t.rows), 1);
  const bar = (rows) => rows ? Math.max(4, Math.round(96 * Math.log(rows + 1) / Math.log(maxRows + 1))) : 0;
  const zTables = Object.keys(ds.tables).filter((n) => n.startsWith("Z")).length;

  const moduleCard = (m) => `
    <article class="ds-module">
      <header><span class="ds-module-icon">${m.icon}</span><div><h3>${escapeHtml(m.name)}</h3><small>${escapeHtml(m.tag)}</small></div></header>
      <p>${escapeHtml(m.blurb)}</p>
      <div class="ds-table-list">
        ${m.tables.map((t) => `
          <div class="ds-table-row" title="${escapeHtml(DATASET_TABLE_NOTES[t] || "")}">
            <code>${t}</code>
            <span class="ds-table-note">${escapeHtml(DATASET_TABLE_NOTES[t] || "")}</span>
            <span class="ds-table-cols">${ds.tables[t].cols} cols</span>
            <span class="ds-table-count"><i style="width:${bar(ds.tables[t].rows)}px"></i><b>${nf.format(ds.tables[t].rows)}</b></span>
          </div>`).join("")}
      </div>
    </article>`;

  const domainCard = (dom) => `
    <article class="ds-domain">
      <header><span class="ds-module-icon">${dom.icon}</span><div><h3>${escapeHtml(dom.name)}</h3><small>${escapeHtml(dom.copy)}</small></div></header>
      ${dom.items.map(([title, copy, refs]) => `
        <div class="ds-scn">
          <div class="ds-scn-head"><strong>${escapeHtml(title)}</strong><span>${(refs || []).map((r) => `<code>${r}</code>`).join("")}</span></div>
          <p>${escapeHtml(copy)}</p>
        </div>`).join("")}
    </article>`;

  $("#dataset-root").innerHTML = `
    <div class="ds-hero">
      <div>
        <span class="ai-badge inverse">▤ Reference · the synthetic dataset</span>
        <h2>A fictional carmaker. Real SAP shape.</h2>
        <p>Every screen in Compass runs on a synthetic copy of the SAP tables a vehicle manufacturer would use. The company — <b>Sahyadri Motors</b> — is invented: it simply has to build vehicles to a weekly program set by head office. Assembly lines at the Chakan plant do the work, the Nashik depot backs it up, and vendors supply the parts. The table names, fields, keys and business logic are the real thing. No actual company data anywhere.</p>
      </div>
      <div class="hero-stat"><small>Data in the system</small><strong>${nf.format(ds.total_rows)} rows</strong><span>across ${ds.total_tables} tables · ${nf.format(ds.total_cols)} columns</span></div>
    </div>

    <div class="metric-grid ds-metrics">
      ${metric("▤", "SAP tables", `${ds.total_tables - zTables} + ${zTables}`, `${ds.total_tables - zTables} standard SAP · ${zTables} custom Z-tables`)}
      ${metric("▦", "Materials", nf.format(f.materials), `${f.vehicles} vehicles · ${f.aggregates} aggregates · ${f.purchased} bought-in parts`)}
      ${metric("⚑", "Supply network", `${f.vendors + f.customers + f.plants}`, `${f.plants} plants · ${f.vendors} vendors · ${f.customers} region yards`)}
      ${metric("◷", "Purchase history", `${nf.format(f.receipts)} receipts`, `~${Math.round(f.history_days / 30)} months of delivery track record`)}
    </div>

    <section class="section-card">
      <div class="section-heading">
        <div><span class="section-index">▤</span><div><h2>How the data hangs together</h2><p>Seven groups of tables, one story: a build target becomes a production order, a build consumes parts, parts get bought from vendors — and the plan watches every day.</p></div></div>
      </div>
      <div class="ds-flow" aria-hidden="true">
        <span>Targets set per model</span><b>→</b><span>Recipes say what's needed</span><b>→</b><span>Assembly lines build</span><b>→</b><span>Vendors fill the gaps</span><b>→</b><span>The plan flags trouble</span><b>→</b><span>Compass acts</span>
      </div>
      <div class="ds-modules">${DATASET_MODULES.map(moduleCard).join("")}</div>
    </section>

    <section class="section-card">
      <div class="section-heading">
        <div><span class="section-index">≋</span><div><h2>How real does it feel?</h2><p>Real enough to demo every planner workflow — and honest about what's simplified.</p></div></div>
      </div>
      <div class="ds-real-grid">
        <div class="ds-real">
          <h3><span class="ds-tick">✓</span> True to real SAP</h3>
          <ul>
            <li>Real table and field names — MATNR is the part number, WERKS the plant — with the same keys real SAP uses.</li>
            <li>Document numbers in genuine SAP ranges: sales orders 9,000,xxx · purchase orders 45,000,001xx · production orders 1,000,1xx.</li>
            <li>The standard MRP warning codes (05, 07, 10, 15, 20, 96…) grouped exactly as SAP's exception monitor shows them.</li>
            <li>A consistent multi-level supply chain: ${f.vehicles} vehicles built from ${f.aggregates} aggregates and ${f.purchased} bought-in parts via ${nf.format(f.bom_links)} recipe lines — every day's balance adds up.</li>
            <li>~${Math.round(f.history_days / 30)} months of receipt history, so supplier reliability is measured, not asserted.</li>
            <li>Business texture: ₹ prices (${fmtMoney(f.stock_value)} of stock on hand), Indian vendors and plant cities, payment terms, a scrapped build program, quality-blocked lots, leftovers from discontinued models.</li>
          </ul>
        </div>
        <div class="ds-real">
          <h3><span class="ds-tick soft">◦</span> Kept simple on purpose</h3>
          <ul>
            <li>Each table carries the commonly used columns; real SAP tables drag along hundreds we don't need.</li>
            <li>The warning number is stored on the plan line itself — real SAP derives it on screen at display time.</li>
            <li>It lives in a small local database file, not a real SAP system: no user management, one currency, no change documents.</li>
            <li>No factory capacity, batches or serial numbers — the focus is material flow, not shop-floor scheduling.</li>
            <li>Regenerated on demand from a fixed seed: dates always look current, and every rebuild gives identical data.</li>
          </ul>
        </div>
      </div>
    </section>

    <section class="section-card">
      <div class="section-heading">
        <div><span class="section-index danger">⚠</span><div><h2>Twelve storylines are seeded in</h2><p>The data isn't uniformly tidy — it hides the real messes a supply-chain team deals with, so Compass has something worth finding.</p></div></div>
      </div>
      <div class="ds-story-grid">
        ${DATASET_STORYLINES.map(([t, c], i) => `<div class="ds-story"><b>${String(i + 1).padStart(2, "0")}</b><div><strong>${escapeHtml(t)}</strong><p>${escapeHtml(c)}</p></div></div>`).join("")}
      </div>
    </section>

    <section class="section-card">
      <div class="section-heading">
        <div><span class="section-index dark">↳</span><div><h2>Working in Compass today</h2><p>Every use case below is already running against these tables — click through the app and you'll walk each one.</p></div></div>
      </div>
      <div class="ds-live-grid">
        ${DATASET_USES_LIVE.map(([title, copy]) => `
          <div class="ds-use live"><strong>${escapeHtml(title)}</strong><p>${escapeHtml(copy)}</p></div>`).join("")}
      </div>
    </section>

    <section class="section-card">
      <div class="section-heading">
        <div><span class="section-index">✚</span><div><h2>The wider SCM playbook</h2><p>Scenarios the same tables can power next — no new data needed — grouped the way supply-chain teams work: plan, stock, buy, build, move, and count the money.</p></div></div>
      </div>
      <div class="ds-domains">${DATASET_SCM_DOMAINS.map(domainCard).join("")}</div>
    </section>`;
}

function digestChartSvg(chart) {
  if (!chart) return "";
  const tones = { ok: "#27845b", warn: "#b86b14", danger: "#cf3d3d", "": "#2f66d0" };
  const fmt = (v) => chart.format === "money" ? fmtMoney(v) : chart.format === "pct" ? `${nf.format(v)}%` : nf.format(v);
  if (chart.type === "donut") {
    const total = chart.items.reduce((s, i) => s + (i.value || 0), 0) || 1;
    const R = 46, C = 2 * Math.PI * R;
    let offset = 0;
    const segs = chart.items.map((item) => {
      const frac = (item.value || 0) / total;
      const seg = `<circle cx="60" cy="60" r="${R}" fill="none" stroke="${tones[item.tone || ""]}" stroke-width="15" stroke-dasharray="${(frac * C).toFixed(1)} ${C.toFixed(1)}" stroke-dashoffset="${(-offset * C).toFixed(1)}" transform="rotate(-90 60 60)"/>`;
      offset += frac;
      return seg;
    }).join("");
    const legend = chart.items.map((item) => `<div class="donut-leg"><i style="background:${tones[item.tone || ""]}"></i><span>${escapeHtml(item.label)}</span><b>${fmt(item.value)}</b></div>`).join("");
    return `<div class="digest-donut"><svg viewBox="0 0 120 120" role="img" aria-label="${escapeHtml(chart.title)}">${segs}<text x="60" y="57" text-anchor="middle" class="donut-big">${nf.format(total)}</text><text x="60" y="72" text-anchor="middle" class="donut-small">materials</text></svg><div>${legend}</div></div>`;
  }
  if (chart.type === "stack") {
    const max = Math.max(...chart.items.map((i) => (i.ok || 0) + (i.risk || 0)), 1);
    return chart.items.map((item) => {
      const total = (item.ok || 0) + (item.risk || 0);
      return `<div class="viz-bar-row"><small>${escapeHtml(item.label)}</small><div class="viz-bar stacked" style="width:${Math.max(8, 100 * total / max)}%"><i class="ok" style="width:${total ? 100 * (item.ok || 0) / total : 0}%"></i><i class="danger" style="width:${total ? 100 * (item.risk || 0) / total : 0}%"></i></div><b>${item.ok}/${total}</b></div>`;
    }).join("") + `<div class="stack-leg"><span><i style="background:#27845b"></i>Covered</span><span><i style="background:#cf3d3d"></i>Flagged</span></div>`;
  }
  const max = Math.max(...chart.items.map((i) => i.value || 0), 1);
  return chart.items.map((item) => `<div class="viz-bar-row"><small title="${escapeHtml(item.label)}">${escapeHtml(item.label)}</small><div class="viz-bar"><i class="${item.tone || ""}" style="width:${Math.max(3, 100 * (item.value || 0) / max)}%"></i></div><b>${fmt(item.value)}</b></div>`).join("");
}

function renderDigest() {
  const digest = app.digest;
  if (!digest) return;
  $("#digest-date").textContent = digest.date;
  $("#digest-generated").textContent = `Written by the agents · plan of ${fmtDate(digest.as_of)}`;
  const audiences = digest.audiences;
  $("#digest-tabs").innerHTML = Object.entries(audiences).map(([key, a]) =>
    `<button class="digest-tab ${key === app.digestAudience ? "active" : ""}" data-audience="${key}" role="tab">${escapeHtml(a.label)}</button>`).join("");
  $$("[data-audience]").forEach((tab) => tab.addEventListener("click", () => { app.digestAudience = tab.dataset.audience; renderDigest(); }));
  const stories = audiences[app.digestAudience]?.stories || [];
  $("#digest-strapline").textContent = {
    leader: "The three numbers that matter before the 9am stand-up — health, capital, and control.",
    buyer: "What to order, who to chase, and what's already on a truck.",
    planner: "Where the plan breaks, where it's already saved, and what to move.",
  }[app.digestAudience] || "";
  $("#digest-stories").innerHTML = stories.map((s, i) => `
    <article class="digest-story">
      <div class="digest-story-copy">
        <span class="digest-tag">${escapeHtml(s.tag)}</span>
        <h3>${escapeHtml(s.headline)}</h3>
        <ul class="digest-bullets">${s.bullets.map((b) => `<li>${escapeHtml(b)}</li>`).join("")}</ul>
        <p class="digest-body">${escapeHtml(s.body)}</p>
        <button class="digest-explore" data-digest-route="${escapeHtml(s.route)}">${escapeHtml(s.cta)} <span>→</span></button>
      </div>
      ${s.chart ? `<div class="digest-chart"><small>${escapeHtml(s.chart.title)}</small>${digestChartSvg(s.chart)}</div>` : `<div class="digest-chart quiet"><span class="digest-quiet-glyph">✦</span><small>Governed by design — every agent action is logged, verified, and undoable.</small></div>`}
    </article>`).join("");
  $$("[data-digest-route]").forEach((button) => button.addEventListener("click", () => gotoRoute(button.dataset.digestRoute)));
}

// ---------------------------------------------------------------- copilot chat

const COPILOT_CHIPS = [
  ["Status", "status"], ["Shortages", "shortages"], ["Idle stock", "excess"],
  ["Dead stock", "dead stock"], ["ABC risk", "abc"], ["Inbound ASNs", "asn"],
  ["Run review", "scan"],
];
let copilotGreeted = false;

function toggleCopilot(open) {
  const drawer = $("#copilot-drawer");
  const show = open ?? drawer.hidden;
  drawer.hidden = !show;
  $("#copilot-fab").classList.toggle("hidden", show);
  if (show) {
    $("#copilot-status").textContent = `Online · watching ${app.data?.inventory?.total ?? "the"} materials`;
    $("#copilot-chips").innerHTML = COPILOT_CHIPS.map(([label, cmd]) => `<button class="chip" data-chip="${escapeHtml(cmd)}">${escapeHtml(label)}</button>`).join("");
    $$("[data-chip]").forEach((chip) => chip.addEventListener("click", () => sendCopilot(chip.dataset.chip)));
    if (!copilotGreeted) {
      copilotGreeted = true;
      copilotMessage("agent", "I'm across the whole plan — every material, PO, and build target. Ask me anything, or tap a shortcut below.");
    }
    $("#copilot-text").focus();
  }
}

function copilotMessage(role, text, route, matnr, viz) {
  const host = $("#copilot-messages");
  const el = document.createElement("div");
  el.className = `msg ${role}`;
  host.append(el);
  const finish = () => { appendViz(el, viz); appendRouteChip(el, route, matnr); host.scrollTop = host.scrollHeight; };
  if (role === "agent" && !window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    // typewriter reveal, then the chart and the optional deep-link chip
    let i = 0;
    const type = () => {
      i = Math.min(text.length, i + 3);
      el.textContent = text.slice(0, i);
      host.scrollTop = host.scrollHeight;
      if (i < text.length) setTimeout(type, 14);
      else finish();
    };
    type();
  } else {
    el.textContent = text;
    if (role === "agent") finish();
  }
  host.scrollTop = host.scrollHeight;
}

function appendViz(el, viz) {
  if (!viz) return;
  const wrap = document.createElement("div");
  wrap.className = "copilot-viz";
  if (viz.title) {
    const cap = document.createElement("small");
    cap.textContent = viz.title;
    wrap.append(cap);
  }
  if (viz.type === "bars" && viz.items?.length) {
    const max = Math.max(...viz.items.map((item) => item.value || 0), 1);
    viz.items.forEach((item) => {
      const rowEl = document.createElement("div");
      rowEl.className = "viz-bar-row";
      const value = viz.format === "money" ? fmtMoney(item.value) : nf.format(item.value);
      rowEl.innerHTML = `<small title="${escapeHtml(item.label)}">${escapeHtml(item.label)}</small><div class="viz-bar"><i class="${item.tone || ""}" style="width:${Math.max(3, 100 * (item.value || 0) / max)}%"></i></div><b>${escapeHtml(value)}</b>`;
      wrap.append(rowEl);
    });
  } else if (viz.type === "spark" && viz.points?.length) {
    const points = viz.points;
    const W = 250, H = 76, PAD = 6;
    const values = points.map((p) => p.b).concat([viz.safety || 0, 0]);
    const min = Math.min(...values), max = Math.max(...values);
    const x = (i) => PAD + (i / Math.max(1, points.length - 1)) * (W - 2 * PAD);
    const y = (v) => PAD + ((max - v) / Math.max(1, max - min)) * (H - 2 * PAD);
    const path = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.b).toFixed(1)}`).join(" ");
    const zero = y(0);
    const safety = viz.safety ? y(viz.safety) : null;
    wrap.innerHTML += `<svg viewBox="0 0 ${W} ${H}" class="viz-spark" role="img" aria-label="${escapeHtml(viz.title || "projection")}">
      ${min < 0 ? `<rect x="${PAD}" y="${zero}" width="${W - 2 * PAD}" height="${H - PAD - zero}" fill="rgba(207,61,61,.08)"/>` : ""}
      <line x1="${PAD}" y1="${zero}" x2="${W - PAD}" y2="${zero}" stroke="#cf3d3d" stroke-dasharray="3 3" stroke-width="1"/>
      ${safety != null ? `<line x1="${PAD}" y1="${safety}" x2="${W - PAD}" y2="${safety}" stroke="#c9c7c5" stroke-dasharray="2 3" stroke-width="1"/>` : ""}
      <path d="${path}" fill="none" stroke="#2f66d0" stroke-width="1.8" stroke-linejoin="round"/>
    </svg>
    <div class="viz-axis"><span>${fmtDate(points[0].d, true)}</span><span>${fmtDate(points[points.length - 1].d, true)}</span></div>`;
  }
  el.append(wrap);
}

function appendRouteChip(el, route, matnr) {
  if (!route) return;
  const btn = document.createElement("button");
  btn.className = "chip jump";
  btn.textContent = route === "material" ? "Open in Material agent →" : route === "rebalance" ? "Open Rebalance agent →" : "Open →";
  btn.addEventListener("click", () => { toggleCopilot(false); gotoRoute(route, matnr); });
  el.append(btn);
}

async function sendCopilot(text) {
  const value = (text || $("#copilot-text").value).trim();
  if (!value) return;
  $("#copilot-text").value = "";
  copilotMessage("user", value);
  const host = $("#copilot-messages");
  const typing = document.createElement("div");
  typing.className = "msg agent typing";
  typing.innerHTML = "<span></span><span></span><span></span>";
  host.append(typing);
  host.scrollTop = host.scrollHeight;
  try {
    const response = await request("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: value }) });
    typing.remove();
    copilotMessage("agent", response.reply, response.route, response.matnr, response.viz);
    if (response.trigger_scan) runDailyReview();
  } catch (error) {
    typing.remove();
    copilotMessage("agent", `Something went wrong: ${error.message}`);
  }
}

// ---------------------------------------------------------------- autopilot panel

const AUTOPILOT_TYPES = [
  ["expedite_po", "Expedite purchase orders", "Pull in a confirmed receipt when the plan needs it sooner"],
  ["create_sto", "Create stock transfers", "Move stock from the depot when it beats buying"],
  ["fix_safety_stock", "Correct safety-stock settings", "Fix master-data buffers the plan has outgrown"],
  ["fix_leadtime", "Correct planning lead times", "Align SAP lead times with what suppliers actually do"],
  ["convert_planned_to_pr", "Convert planned orders", "Turn planned orders into requisitions on schedule"],
];

function renderAutopilotState() {
  const cfg = app.data?.config || {};
  const el = $("#autopilot-state");
  if (el) el.textContent = cfg.auto_execute_enabled ? `On · ≤${fmtMoney(cfg.max_auto_value_inr)}` : "Off";
}

function openAutopilotDialog() {
  const cfg = app.data?.config || {};
  const autos = app.data?.kpis?.auto_executed || 0;
  $("#dialog-content").innerHTML = `<div class="dialog-body">
    <span class="ai-badge">⚙ Autopilot governance</span>
    <h2>What may the agent do on its own?</h2>
    <p>Autopilot lets the agent execute <b>low-risk</b> actions below your value limit without waiting for approval. Everything it does is logged, verified against a fresh plan run, and undoable. High-risk or high-value actions always wait for their named approver.</p>
    <label class="switch-row"><input type="checkbox" id="ap-enabled" ${cfg.auto_execute_enabled ? "checked" : ""}><span><strong>Enable autopilot</strong><small>${autos} action${autos === 1 ? "" : "s"} executed autonomously so far</small></span></label>
    <label class="field-label">Value limit per action (₹)<input type="number" id="ap-max" min="0" step="5000" value="${cfg.max_auto_value_inr ?? 50000}"></label>
    <div class="ap-types">${AUTOPILOT_TYPES.map(([key, label, note]) => `<label class="switch-row small"><input type="checkbox" data-ap-type="${key}" ${(cfg.auto_allowed_types || []).includes(key) ? "checked" : ""}><span><strong>${escapeHtml(label)}</strong><small>${escapeHtml(note)}</small></span></label>`).join("")}</div>
    <div class="dialog-actions"><button class="outline-button" id="dialog-cancel">Cancel</button><button class="primary-button" id="dialog-confirm">Save autopilot rules</button></div>
  </div>`;
  const dialog = $("#action-dialog");
  dialog.showModal();
  $("#dialog-cancel").addEventListener("click", () => dialog.close());
  $("#dialog-confirm").addEventListener("click", async () => {
    const button = $("#dialog-confirm");
    button.disabled = true;
    button.textContent = "Saving…";
    try {
      await request("/api/config", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({
        auto_execute_enabled: $("#ap-enabled").checked,
        max_auto_value_inr: Number($("#ap-max").value) || 0,
        auto_allowed_types: $$("[data-ap-type]").filter((x) => x.checked).map((x) => x.dataset.apType),
      }) });
      dialog.close();
      toast($("#ap-enabled").checked ? "Autopilot is on — the agent will handle low-risk actions inside your limits." : "Autopilot is off — every action now waits for approval.", "Governance updated");
      await boot({ quiet: true });
    } catch (error) {
      toast(error.message, "Could not save");
      button.disabled = false;
      button.textContent = "Save autopilot rules";
    }
  });
}

// null-safe binding: a missing node skips its handler instead of throwing,
// so one absent element can never halt the script before boot()
function on(selector, event, handler) {
  const el = $(selector);
  if (el) el.addEventListener(event, handler);
  else console.warn(`bindEvents: ${selector} not found`);
}

function bindEvents() {
  $$('[data-route]').forEach((button) => button.addEventListener("click", () => gotoRoute(button.dataset.route)));
  on("#mobile-menu", "click", () => {
    // on desktop this button only appears while the panel is closed — reopen it;
    // on mobile it keeps driving the slide-in drawer
    if (document.body.classList.contains("sidebar-collapsed") && window.innerWidth > 900) {
      document.body.classList.remove("sidebar-collapsed");
      try { localStorage.setItem("compass-sidebar", "open"); } catch {}
    } else {
      document.body.classList.toggle("nav-open");
    }
  });
  on("#sidebar-collapse", "click", () => {
    document.body.classList.add("sidebar-collapsed");
    try { localStorage.setItem("compass-sidebar", "closed"); } catch {}
  });
  try {
    if (localStorage.getItem("compass-sidebar") === "closed" && window.innerWidth > 900) {
      document.body.classList.add("sidebar-collapsed");
    }
  } catch {}
  on("#daily-review", "click", runDailyReview);
  on("#network-search", "input", renderNetworkTable);
  on("#network-filter", "click", () => { app.networkRiskOnly = !app.networkRiskOnly; $("#network-filter").style.background = app.networkRiskOnly ? "var(--accent-soft)" : ""; renderNetworkTable(); });
  on("#flt-status", "change", (e) => { app.filterStatus = e.target.value; renderNetworkTable(); });
  on("#flt-supplier", "change", (e) => { app.filterSupplier = e.target.value; renderNetworkTable(); });
  on("#flt-abc", "change", (e) => { app.abcFilter = e.target.value; renderNetworkTable(); });
  on("#flt-linestop", "change", (e) => { app.filterLineStop = e.target.value; renderNetworkTable(); });
  on("#flt-revenue", "change", (e) => { app.filterRevenue = e.target.value; renderNetworkTable(); });
  on("#flt-clear", "click", () => {
    app.filterStatus = app.filterSupplier = app.filterLineStop = app.filterRevenue = app.abcFilter = "";
    app.networkRiskOnly = false;
    $("#network-filter").style.background = "";
    const search = $("#network-search");
    if (search) search.value = "";
    ["#flt-status", "#flt-supplier", "#flt-abc", "#flt-linestop", "#flt-revenue"]
      .forEach((id) => { const el = $(id); if (el) el.value = ""; });
    renderNetworkTable();
  });
  $$('[data-network-tab]').forEach((button) => button.addEventListener("click", () => { app.networkTab = button.dataset.networkTab; $$('[data-network-tab]').forEach((x) => x.classList.toggle("active", x === button)); renderNetworkTable(); }));
  on("#material-select", "change", (event) => loadMaterial(event.target.value));
  on("#plant-select", "change", renderMaterial);
  $$('[data-material-tab]').forEach((button) => button.addEventListener("click", () => {
    app.materialTab = button.dataset.materialTab;
    $$('[data-material-tab]').forEach((x) => x.classList.toggle("active", x === button));
    ["overview", "daily", "bom", "pva", "pipeline"].forEach((tab) =>
      $(`#material-${tab}`).classList.toggle("active", app.materialTab === tab));
    if (app.materialTab === "overview") requestAnimationFrame(() => drawInventoryChart(selectedInventoryRow()));
    if (app.materialTab === "pva") requestAnimationFrame(() => drawPvaChart(selectedInventoryRow(), app.materialDetail));
  }));
  on("#ai-po-btn", "click", async () => {
    const btn = $("#ai-po-btn");
    btn.disabled = true;
    const label = btn.textContent;
    btn.textContent = "✦ Compass is drafting…";
    try {
      const res = await request(`/api/materials/${encodeURIComponent(app.selectedMaterial)}/po-case`, { method: "POST" });
      app.supplier = res.state;
      app.sdTab = "radar";
      app.selectedCase = res.case_id;
      app.sdView = "studio";
      gotoRoute("supplier");
      toast("Draft PO opened in the Outreach Desk — every field prefilled from the live plan.", "Compass");
    } catch (error) {
      toast(error.message, "Draft PO");
    } finally {
      btn.disabled = false;
      btn.textContent = label;
    }
  });
  on("#send-to-resolution", "click", () => { gotoRoute("resolution"); toast("Material actions are filtered into the shared workspace.", "Resolution Hub"); });
  on("#daily-action", "click", () => {
    const rec = openRecs().find((r) => r.matnr === app.selectedMaterial);
    if (rec) openActionDialog(rec.rec_id); else gotoRoute("resolution");
  });
  on("#oos-toggle", "change", () => drawInventoryChart(selectedInventoryRow()));
  on("#inventory-chart", "mousemove", invChartHover);
  on("#inventory-chart", "mouseleave", () => {
    const tip = $("#inv-chart-tip");
    if (tip) tip.hidden = true;
    app._invHoverIdx = null;
    drawInventoryChart(selectedInventoryRow());
  });
  on("#pva-chart", "mousemove", pvaChartHover);
  on("#pva-chart", "mouseleave", () => {
    const tip = $("#pva-chart-tip");
    if (tip) tip.hidden = true;
    app._pvaHoverIdx = null;
    drawPvaChart(selectedInventoryRow(), app.materialDetail);
  });
  on("#excess-chart", "mousemove", excessChartHover);
  on("#excess-chart", "mouseleave", () => {
    const tip = $("#excess-chart-tip");
    if (tip) tip.hidden = true;
    app._excessHoverIdx = null;
    drawExcessChart(app._excessAlert);
  });
  $$('[data-rebalance-tab]').forEach((button) => button.addEventListener("click", () => { app.rebalanceTab = button.dataset.rebalanceTab; app.selectedRec = ""; renderRebalance(); }));
  on("#rebalance-search", "input", renderRebalance);
  $$('[data-work-filter]').forEach((button) => button.addEventListener("click", () => { app.workFilter = button.dataset.workFilter; $$('[data-work-filter]').forEach((x) => x.classList.toggle("active", x === button)); renderWorkflow(); }));
  on("#work-search", "input", renderWorkflow);
  on("#refresh-work", "click", () => boot({ quiet: true }));
  on("#copilot-fab", "click", () => toggleCopilot(true));
  on("#copilot-close", "click", () => toggleCopilot(false));
  on("#copilot-form", "submit", (event) => { event.preventDefault(); sendCopilot(); });
  on("#autopilot-btn", "click", openAutopilotDialog);
  on("#sd-scan", "click", () => loadSupplierDesk(true));
  $$('[data-sd-tab]').forEach((button) => button.addEventListener("click", () => { app.sdTab = button.dataset.sdTab; renderSupplierDesk(); }));
  let resizeTimer;
  window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => {
    drawInventoryChart(selectedInventoryRow());
    const radarSel = radarRows().find((a) => a.matnr === app.selectedExcess);
    drawExcessChart(radarSel?.row ? { row: radarSel.row, info: excessInfo(radarSel.row) } : null);
  }, 120); });
}

try { bindEvents(); } catch (error) { console.error("bindEvents failed", error); }
boot();
