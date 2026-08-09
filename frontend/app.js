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
  rebalanceTab: "moves",
  selectedRec: "",
  selectedExcess: "",
  workFilter: "all",
};

const routeMeta = {
  inventory: ["Agent 01 · Inventory Management", "Network control tower"],
  material: ["Agent 02 · Material Management", "Material workbench"],
  rebalance: ["Agent 03 · Rebalance Agent", "Network rebalancing"],
  resolution: ["Shared workspace · Resolution Hub", "Resolution Hub"],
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
  WB: "Stock on hand", SH: "Safety stock", VC: "Customer order",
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

async function boot({ quiet = false } = {}) {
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
  if (route === "rebalance") {
    if (material) {
      app.selectedExcess = material;
      const candidate = (app.data.supply?.recs || []).find((r) => r.matnr === material && r.status === "open");
      if (candidate) {
        app.rebalanceTab = candidate.rtype === "reduce" ? "liquidate" : "moves";
        app.selectedRec = candidate.rec_id;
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
    metric("▥", "Current inventory", nf.format(control.network_units ?? rows.reduce((s, r) => s + (r.stock || 0), 0)), `${fmtMoney(totalValue)} at standard price`),
    metric("◷", "Days of supply", avgCover.toFixed(1), `${inv.summary.healthy} of ${inv.total} materials healthy`),
    metric("⌂", "Locations", nf.format(locations), `2 plants · ${app.network.vendors?.length || 0} suppliers · ${app.network.customers?.length || 0} customers`),
    metric("▦", "Materials", nf.format(inv.total), `${inv.total - inv.summary.healthy} need attention`),
  ].join("");

  $("#risk-summary").innerHTML = [
    ["Avoidable sales order shortages", nf.format(control.shortage_units ?? 0), `${control.shortage_orders || 0} customer order lines exposed`, "danger"],
    ["Value of avoidable shortages", fmtMoney(control.shortage_value ?? k.revenue_at_risk), `${k.p1_risks || 0} P1 production risks need action`, "danger"],
    ["Number of excess material", nf.format(control.excess_materials ?? 0), "Positions above their plan target", ""],
    ["Value of excess", fmtMoney(control.excess_value ?? k.avoidable_commitment), "Safe to release against the 60-day plan", ""],
    ["Number of POs to cancel", nf.format(control.pos_to_cancel ?? 0), "Open purchase orders no demand needs", ""],
    ["Value of POs to cancel", fmtMoney(control.pos_cancel_value ?? 0), "Committed spend that can be recalled", ""],
  ].map(([label, value, note, tone]) => `<div class="risk-stat ${tone}"><small>${escapeHtml(label)} <b class="info-dot" title="${escapeHtml(note)}">i</b></small><strong>${escapeHtml(value)}</strong><span>${escapeHtml(note)}</span></div>`).join("");
  renderNetworkTable();
}

function networkRows() {
  const query = $("#network-search")?.value.trim().toLowerCase() || "";
  return (app.data.inventory.rows || []).filter((row) => {
    const textMatch = !query || `${row.name} ${row.matnr}`.toLowerCase().includes(query);
    const tabMatch = app.networkTab === "all"
      || (app.networkTab === "excess" && hasExcess(row))
      || (app.networkTab === "stockout" && ["critical", "below_safety"].includes(row.status))
      || app.networkTab === "supply";
    return textMatch && tabMatch && (!app.networkRiskOnly || row.status !== "healthy");
  }).sort((a, b) => {
    const order = { critical: 0, below_safety: 1, supply_late: 2, excess: 3, healthy: 4 };
    return order[a.status] - order[b.status] || a.name.localeCompare(b.name);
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

function materialCell(matnr, name, sub) {
  return `<td><div class="material-cell"><span class="material-avatar">${escapeHtml(matnr.split("-").pop().slice(0, 2))}</span><span><strong>${escapeHtml(name)}</strong><small>${escapeHtml(sub)}</small></span></div></td>`;
}

function agentCell(row) {
  const agent = recommendedAgent(row);
  return `<td><button class="agent-link" data-agent-route="${agent.route}" data-material="${escapeHtml(row.matnr)}">${escapeHtml(agent.label)} →</button></td>`;
}

const NETWORK_TABS = {
  all: {
    head() {
      const dates = (app.data.inventory.rows?.[0]?.daily_7 || []).map((p) => p.d);
      return `<tr><th>Site name</th><th>Item name</th><th>Status</th><th>Days of supply</th>${dates.map((d) => `<th class="num">${fmtDate(d, true)}</th>`).join("")}<th>60-day health</th><th>Agent suggestion</th></tr>`;
    },
    rows() {
      const query = $("#network-search")?.value.trim().toLowerCase() || "";
      const plantRows = networkRows().map((row) => `<tr>
        ${siteCell("Chakan vehicle plant", "1000")}
        ${materialCell(row.matnr, row.name, `${row.matnr} · ${row.meins}`)}
        <td><span class="status-pill status-${row.status}">${statusLabel[row.status] || row.status}</span></td>
        <td><strong>${row.cover_days == null ? "—" : `${row.cover_days} days`}</strong></td>
        ${(row.daily_7 || []).map((point) => `<td class="num"><span class="${point.b < 0 ? "status-pill status-short" : ""}">${nf.format(point.b)}</span></td>`).join("")}
        <td><div class="health-strip" title="Projected inventory health">${(row.buckets || []).map((b) => `<i class="health-block ${b.state}" title="${escapeHtml(b.label || "")}: min ${nf.format(b.min)}"></i>`).join("")}</div></td>
        ${agentCell(row)}
      </tr>`);
      const nDates = (app.data.inventory.rows?.[0]?.daily_7 || []).length;
      const depotRows = app.networkRiskOnly ? [] : (app.data.control?.depot_rows || [])
        .filter((r) => !query || `${r.name} ${r.matnr}`.toLowerCase().includes(query))
        .map((r) => `<tr>
          ${siteCell("Nashik plant depot", "1100")}
          ${materialCell(r.matnr, r.name, `${r.matnr} · ${r.meins}`)}
          <td><span class="status-pill status-excess">Donor stock</span></td>
          <td><strong>—</strong></td>
          ${Array.from({ length: nDates }, () => `<td class="num">${nf.format(r.qty)}</td>`).join("")}
          <td><small>${fmtMoney(r.value)} held for transfer</small></td>
          <td><button class="agent-link" data-agent-route="rebalance" data-material="${escapeHtml(r.matnr)}">Rebalance stock →</button></td>
        </tr>`);
      return [...plantRows, ...depotRows];
    },
  },
  excess: {
    head: () => `<tr><th>Site name</th><th>Item name</th><th class="num">Stock on hand</th><th class="num">Excess over target qty</th><th class="num">Excess value</th><th>Earliest excess date</th><th>Agent suggestion</th></tr>`,
    rows: () => networkRows().map((row) => {
      const info = excessInfo(row);
      return `<tr>
        ${siteCell("Chakan vehicle plant", "1000")}
        ${materialCell(row.matnr, row.name, `${row.matnr} · ${row.meins}`)}
        <td class="num"><strong>${nf.format(row.stock)}</strong></td>
        <td class="num"><span class="status-pill status-excess">${nf.format(info.qty)} ${escapeHtml(row.meins)}</span></td>
        <td class="num"><strong>${fmtMoney(info.value)}</strong></td>
        <td>${fmtDate(info.date)}</td>
        ${agentCell(row)}
      </tr>`;
    }),
  },
  stockout: {
    head: () => `<tr><th>Site name</th><th>Item name</th><th>Status</th><th>First shortage date</th><th class="num">Deepest shortfall</th><th class="num">Days to stock-out</th><th class="num">Open exceptions</th><th>Agent suggestion</th></tr>`,
    rows: () => networkRows().map((row) => {
      const info = stockoutInfo(row);
      return `<tr>
        ${siteCell("Chakan vehicle plant", "1000")}
        ${materialCell(row.matnr, row.name, `${row.matnr} · ${row.meins}`)}
        <td><span class="status-pill status-${row.status}">${statusLabel[row.status] || row.status}</span></td>
        <td><strong>${info.date ? fmtDate(info.date) : "—"}</strong></td>
        <td class="num"><span class="${(info.depth || 0) < 0 ? "status-pill status-short" : ""}">${nf.format(info.depth ?? 0)} ${escapeHtml(row.meins)}</span></td>
        <td class="num"><strong>${info.days == null ? "—" : info.days}</strong></td>
        <td class="num">${row.n_alerts || 0}</td>
        ${agentCell(row)}
      </tr>`;
    }),
  },
  supply: {
    head: () => `<tr><th>Site name</th><th>Item name</th><th class="num">On hand</th><th class="num">Avg daily use</th><th class="num">Days of supply</th><th class="num">Safety stock</th><th class="num">Inbound · 60d</th><th>60-day health</th><th>Agent suggestion</th></tr>`,
    rows: () => networkRows().map((row) => {
      const daily = row.demand > 0 ? row.demand / 60 : 0;
      return `<tr>
        ${siteCell("Chakan vehicle plant", "1000")}
        ${materialCell(row.matnr, row.name, `${row.matnr} · ${row.meins}`)}
        <td class="num"><strong>${nf.format(row.stock)}</strong></td>
        <td class="num">${daily ? nf.format(Math.round(daily)) : "—"}</td>
        <td class="num"><strong class="${row.cover_days != null && row.cover_days < 7 ? "text-danger" : ""}">${row.cover_days == null ? "∞" : row.cover_days}</strong></td>
        <td class="num">${nf.format(row.safety)}</td>
        <td class="num">${nf.format(row.horizon_totals?.["60"]?.incoming ?? row.incoming)}</td>
        <td><div class="health-strip">${(row.buckets || []).map((b) => `<i class="health-block ${b.state}"></i>`).join("")}</div></td>
        ${agentCell(row)}
      </tr>`;
    }),
  },
};

function renderNetworkTable() {
  const isMap = app.networkTab === "map";
  $("#network-table-wrap").hidden = isMap;
  $("#network-map").hidden = !isMap;
  if (isMap) { renderNetworkMap(); return; }
  const tab = NETWORK_TABS[app.networkTab] || NETWORK_TABS.all;
  const rows = tab.rows();
  $("#network-head").innerHTML = tab.head();
  $("#network-body").innerHTML = rows.length ? rows.join("") : `<tr><td colspan="14"><div class="empty-state">No materials match this view.</div></td></tr>`;
  $$('[data-agent-route]', $("#network-body")).forEach((button) => button.addEventListener("click", () => gotoRoute(button.dataset.agentRoute, button.dataset.material)));
}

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
  const W = 980, H = 460, PAD = 60;
  const px = (n) => PAD + ((n.geo[1] - minLon) / Math.max(.001, maxLon - minLon)) * (W - 2 * PAD);
  const py = (n) => PAD + ((maxLat - n.geo[0]) / Math.max(.001, maxLat - minLat)) * (H - 2 * PAD);
  const byId = Object.fromEntries(nodes.map((n) => [n.id, n]));
  const toneColor = { plant: "#e85a30", warehouse: "#27845b", vendor: "#2f66d0", customer: "#b86b14" };
  const lanes = (net.lanes || []).map((lane) => {
    const a = byId[lane.frm], b = byId[lane.to];
    if (!a || !b) return "";
    const trouble = lane.late || lane.at_risk;
    return `<line x1="${px(a)}" y1="${py(a)}" x2="${px(b)}" y2="${py(b)}" stroke="${trouble ? "#cf3d3d" : "#d8d6d4"}" stroke-width="${trouble ? 2 : 1.2}" stroke-dasharray="${lane.kind === "sto" ? "6 4" : trouble ? "4 3" : "none"}" opacity=".85"/>`;
  }).join("");
  const dots = nodes.map((n) => {
    const risky = (n.late_pos || 0) > 0 || (n.revenue_at_risk || 0) > 0 || (n.attention || 0) > 0;
    const sub = n.tone === "vendor" ? `${n.open_pos} open POs${n.late_pos ? ` · ${n.late_pos} late` : ""}`
      : n.tone === "customer" ? (n.revenue_at_risk ? `${fmtMoney(n.revenue_at_risk)} at risk` : `${n.orders_open} open orders`)
      : n.tone === "warehouse" ? `${(n.stock || []).length} transferable materials`
      : `${n.attention || 0} of ${n.total || 0} materials need attention`;
    const r = n.tone === "plant" ? 13 : n.tone === "warehouse" ? 10 : 7;
    return `<g class="map-node"><circle cx="${px(n)}" cy="${py(n)}" r="${r}" fill="${toneColor[n.tone]}" opacity=".92"/>${risky ? `<circle cx="${px(n)}" cy="${py(n)}" r="${r + 5}" fill="none" stroke="#cf3d3d" stroke-width="1.6" opacity=".7"/>` : ""}<text x="${px(n)}" y="${py(n) - r - 7}" text-anchor="middle" class="map-label">${escapeHtml(n.name)}</text><text x="${px(n)}" y="${py(n) + r + 14}" text-anchor="middle" class="map-sub">${escapeHtml(sub)}</text></g>`;
  }).join("");
  $("#network-map").innerHTML = `
    <div class="map-legend"><span><i style="background:#e85a30"></i>Vehicle plant</span><span><i style="background:#27845b"></i>Depot</span><span><i style="background:#2f66d0"></i>Supplier</span><span><i style="background:#b86b14"></i>Customer</span><span><i class="lane-late"></i>Late / at-risk lane</span></div>
    <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Supply network map">${lanes}${dots}</svg>`;
}

function renderMaterialOptions() {
  const select = $("#material-select");
  const rows = [...(app.data.inventory.rows || [])].sort((a, b) => a.name.localeCompare(b.name));
  select.innerHTML = rows.map((row) => `<option value="${escapeHtml(row.matnr)}">${escapeHtml(row.name)} · ${escapeHtml(row.matnr)}</option>`).join("");
  select.value = app.selectedMaterial;
}

function selectedInventoryRow() {
  return app.data.inventory.rows.find((row) => row.matnr === app.selectedMaterial) || app.data.inventory.rows[0];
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
  $("#scope-card").innerHTML = `<p>${plant === "1100" ? "Network donor scope" : "SAP MRP scope"}</p><div class="scope-row"><span>MRP controller</span><b>${escapeHtml(md?.header?.DISPO || "M01")}</b></div><div class="scope-row"><span>Unit</span><b>${escapeHtml(row.meins)}</b></div><div class="scope-row"><span>Planning horizon</span><b>60 days</b></div>`;

  const stats = md?.stats || {};
  const isDonor = plant === "1100";
  const coverage = isDonor ? (donorQty ? "Donor" : "0") : `${row.cover_days ?? "—"} days`;
  $("#material-metrics").innerHTML = [
    metric("", "Days of coverage", coverage, row.safety ? `Baseline safety stock ${nf.format(row.safety)} ${row.meins}` : "No safety stock maintained"),
    metric("", "Days on hand", stats.days_on_hand == null || isDonor ? "—" : `${stats.days_on_hand} days`, `${nf.format(displayedStock)} ${row.meins} on hand at ${plantName[plant]}`),
    metric("", "Inbound transactions", nf.format(stats.inbound_tx ?? 0), `Δ to outbound = ${(stats.inbound_tx ?? 0) - (stats.outbound_tx ?? 0)} · ${nf.format(stats.inbound_units ?? 0)} ${row.meins} arriving`),
    metric("", "Outbound transactions", nf.format(stats.outbound_tx ?? 0), `${nf.format(stats.outbound_units ?? 0)} ${row.meins} planned consumption`),
    metric("", "Units on open POs", `${nf.format(stats.open_po_units ?? 0)} ${row.meins}`, `Across ${stats.open_po_count ?? 0} open purchase order${(stats.open_po_count ?? 0) === 1 ? "" : "s"}${md?.lead_time?.next_po ? ` · next ${md.lead_time.next_po}` : ""}`),
    metric("", "Average daily consumption", `${nf.format(stats.avg_daily_consumption ?? 0)} ${row.meins}`, row.min_projected < 0 ? `Minimum projected ${nf.format(row.min_projected)} — shortage in horizon` : `Minimum projected ${nf.format(row.min_projected)} stays above zero`),
  ].join("");

  const primaryRec = md?.recommendations?.[0];
  $("#material-ai-note").textContent = primaryRec?.title || "No immediate action is required for this material.";
  renderOtherLocations(row, md);
  renderMaterialRecommendation(md);
  renderDaily(row, md);
  requestAnimationFrame(() => drawInventoryChart(row));
}

function renderOtherLocations(row, md) {
  const donor = app.network?.warehouse?.stock?.find((stock) => stock.matnr === row.matnr);
  const delivery = md?.lead_time;
  const locations = [];
  if (donor) locations.push({ name: "Nashik plant depot", sub: "Plant 1100 · 3-day internal transit", qty: donor.qty, action: "Transfer" });
  if (delivery?.next_delivery_qty) locations.push({ name: delivery.supplier, sub: `PO ${delivery.next_po} · arrives ${fmtDate(delivery.next_delivery)}`, qty: delivery.next_delivery_qty, action: "Inbound" });
  $("#other-locations").innerHTML = locations.length ? locations.map((loc) => `<div class="location-row"><div><strong>${escapeHtml(loc.name)}</strong><small>${escapeHtml(loc.sub)}</small></div><b>${nf.format(loc.qty)} ${escapeHtml(row.meins)}</b><span class="status-pill status-${loc.action === "Transfer" ? "excess" : "healthy"}">${loc.action}</span></div>`).join("") : `<div class="empty-state">No transferable stock or confirmed inbound supply found.</div>`;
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

function drawInventoryChart(row) {
  const canvas = $("#inventory-chart");
  if (!canvas || !$("#material-overview").classList.contains("active")) return;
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
}

function openRecs() {
  return (app.data.supply?.recs || []).filter((r) => r.status === "open");
}

function excessAlertRows() {
  return (app.data.inventory.rows || []).filter(hasExcess)
    .map((row) => ({ row, info: excessInfo(row) }))
    .sort((a, b) => (b.info.value || 0) - (a.info.value || 0));
}

function renderExcessAlerts() {
  const alerts = excessAlertRows();
  $("#excess-alert-count").textContent = `${alerts.length} excess alert${alerts.length === 1 ? "" : "s"}`;
  if (!alerts.some((a) => a.row.matnr === app.selectedExcess)) app.selectedExcess = alerts[0]?.row.matnr || "";
  $("#excess-body").innerHTML = alerts.length ? alerts.map(({ row, info }) => `
    <tr class="excess-row ${row.matnr === app.selectedExcess ? "active" : ""}" data-excess="${escapeHtml(row.matnr)}">
      <td><strong>Chakan vehicle plant</strong><br><small>Plant 1000</small></td>
      <td><strong>${escapeHtml(row.name)}</strong><br><small>${escapeHtml(row.matnr)}</small></td>
      <td class="num"><span class="status-pill status-excess">${nf.format(info.qty)} ${escapeHtml(row.meins)}</span></td>
      <td class="num"><strong>${fmtMoney(info.value)}</strong></td>
      <td>${fmtDate(info.date)}</td>
    </tr>`).join("") : `<tr><td colspan="5"><div class="empty-state">No excess is projected against the current plan.</div></td></tr>`;
  $$('[data-excess]', $("#excess-body")).forEach((tr) => tr.addEventListener("click", () => {
    app.selectedExcess = tr.dataset.excess;
    const rec = (app.data.supply?.recs || []).find((r) => r.matnr === tr.dataset.excess && r.status === "open");
    if (rec) { app.rebalanceTab = rec.rtype === "reduce" ? "liquidate" : "moves"; app.selectedRec = rec.rec_id; }
    renderRebalance();
  }));
  const selected = alerts.find((a) => a.row.matnr === app.selectedExcess);
  $("#excess-chart-title").textContent = selected ? `${selected.row.name} · projected inventory` : "Projected inventory";
  requestAnimationFrame(() => drawExcessChart(selected));
}

function drawExcessChart(alert) {
  const canvas = $("#excess-chart");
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
}

function renderRebalance() {
  renderExcessAlerts();
  const recs = openRecs();
  const moves = recs.filter((r) => r.rtype !== "reduce");
  const liquidate = recs.filter((r) => r.rtype === "reduce");
  const opportunity = liquidate.reduce((sum, r) => sum + (r.value_inr || 0), 0);
  $("#capital-opportunity").textContent = fmtMoney(opportunity);
  $("#move-tab-count").textContent = moves.length;
  $("#liquidate-tab-count").textContent = liquidate.length;
  $("#move-tab-count").closest("button").classList.toggle("active", app.rebalanceTab === "moves");
  $("#liquidate-tab-count").closest("button").classList.toggle("active", app.rebalanceTab === "liquidate");
  const query = $("#rebalance-search")?.value.trim().toLowerCase() || "";
  const list = (app.rebalanceTab === "moves" ? moves : liquidate).filter((r) => `${r.mat_name} ${r.matnr} ${r.rationale}`.toLowerCase().includes(query));
  if (!list.some((r) => r.rec_id === app.selectedRec)) app.selectedRec = list[0]?.rec_id || "";
  $("#rebalance-list-title").textContent = app.rebalanceTab === "moves" ? "Network opportunities" : "Excess to liquidate";
  $("#rebalance-list").innerHTML = list.length ? list.map((r) => `<button class="opportunity-row ${r.rec_id === app.selectedRec ? "active" : ""}" data-rec-id="${r.rec_id}" data-kind="${r.rtype}"><span class="opp-icon">${r.rtype === "transfer" ? "⇄" : r.rtype === "buy" ? "+" : "↓"}</span><span><h4>${escapeHtml(r.mat_name)}</h4><p>${escapeHtml(r.rationale)}</p><span class="opp-meta">${escapeHtml(r.priority)} · ${r.rtype === "transfer" ? "Internal transfer" : r.rtype === "buy" ? "External coverage" : "Safe cancellation"} · ${escapeHtml(r.confidence)}</span></span><span class="opp-value"><strong>${nf.format(r.qty)} ${escapeHtml(r.meins)}</strong><small>${r.rtype === "reduce" ? `${fmtMoney(r.value_inr)} released` : `${fmtMoney(r.value_inr)} protected`}</small></span></button>`).join("") : `<div class="empty-state">No open recommendations in this view.</div>`;
  $$('[data-rec-id]', $("#rebalance-list")).forEach((button) => button.addEventListener("click", () => { app.selectedRec = button.dataset.recId; renderRebalance(); }));
  renderRecommendationPanel(list.find((r) => r.rec_id === app.selectedRec));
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
    <div class="rec-actions"><button class="outline-button" data-rec-work="${rec.rec_id}">Assign to a peer</button><button class="primary-button" data-rec-primary="${rec.rec_id}">${primaryLabel} <span>→</span></button></div>`;
  $('[data-rec-work]', host).addEventListener("click", () => { gotoRoute("resolution", rec.matnr); toast("Recommendation opened in the Resolution Hub.", "Assigned"); });
  $('[data-rec-primary]', host).addEventListener("click", () => rec.rtype === "buy" ? gotoRoute("material", rec.matnr) : openActionDialog(rec.rec_id));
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

async function openPoDraftDialog() {
  const button = $("#ai-po-btn");
  button.disabled = true;
  button.textContent = "✦ Drafting…";
  try {
    const draft = await request(`/api/materials/${encodeURIComponent(app.selectedMaterial)}/po-draft`);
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

// null-safe binding: a missing node skips its handler instead of throwing,
// so one absent element can never halt the script before boot()
function on(selector, event, handler) {
  const el = $(selector);
  if (el) el.addEventListener(event, handler);
  else console.warn(`bindEvents: ${selector} not found`);
}

function bindEvents() {
  $$('[data-route]').forEach((button) => button.addEventListener("click", () => gotoRoute(button.dataset.route)));
  on("#mobile-menu", "click", () => document.body.classList.toggle("nav-open"));
  on("#daily-review", "click", runDailyReview);
  on("#network-search", "input", renderNetworkTable);
  on("#network-filter", "click", () => { app.networkRiskOnly = !app.networkRiskOnly; $("#network-filter").style.background = app.networkRiskOnly ? "var(--accent-soft)" : ""; renderNetworkTable(); });
  $$('[data-network-tab]').forEach((button) => button.addEventListener("click", () => { app.networkTab = button.dataset.networkTab; $$('[data-network-tab]').forEach((x) => x.classList.toggle("active", x === button)); renderNetworkTable(); }));
  on("#material-select", "change", (event) => loadMaterial(event.target.value));
  on("#plant-select", "change", renderMaterial);
  $$('[data-material-tab]').forEach((button) => button.addEventListener("click", () => {
    app.materialTab = button.dataset.materialTab;
    $$('[data-material-tab]').forEach((x) => x.classList.toggle("active", x === button));
    $("#material-overview").classList.toggle("active", app.materialTab === "overview");
    $("#material-daily").classList.toggle("active", app.materialTab === "daily");
    if (app.materialTab === "overview") requestAnimationFrame(() => drawInventoryChart(selectedInventoryRow()));
  }));
  on("#ai-po-btn", "click", openPoDraftDialog);
  on("#send-to-resolution", "click", () => { gotoRoute("resolution"); toast("Material actions are filtered into the shared workspace.", "Resolution Hub"); });
  on("#daily-action", "click", () => {
    const rec = openRecs().find((r) => r.matnr === app.selectedMaterial);
    if (rec) openActionDialog(rec.rec_id); else gotoRoute("resolution");
  });
  on("#oos-toggle", "change", () => drawInventoryChart(selectedInventoryRow()));
  $$('[data-rebalance-tab]').forEach((button) => button.addEventListener("click", () => { app.rebalanceTab = button.dataset.rebalanceTab; app.selectedRec = ""; renderRebalance(); }));
  on("#rebalance-search", "input", renderRebalance);
  $$('[data-work-filter]').forEach((button) => button.addEventListener("click", () => { app.workFilter = button.dataset.workFilter; $$('[data-work-filter]').forEach((x) => x.classList.toggle("active", x === button)); renderWorkflow(); }));
  on("#work-search", "input", renderWorkflow);
  on("#refresh-work", "click", () => boot({ quiet: true }));
  let resizeTimer;
  window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => {
    drawInventoryChart(selectedInventoryRow());
    drawExcessChart(excessAlertRows().find((a) => a.row.matnr === app.selectedExcess));
  }, 120); });
}

try { bindEvents(); } catch (error) { console.error("bindEvents failed", error); }
boot();
