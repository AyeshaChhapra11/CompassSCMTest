# Compass — The Agents

Compass is an AI-powered supply-chain control tower for a vehicle maker
(Sahyadri Motors). It reads live SAP data — stock, purchase orders, BOMs,
production orders, goods receipts, sales orders — and puts four AI agents on
top of it. Each agent watches one part of the supply chain, explains what it
found in plain language, and drafts the fix. **A named person always approves
before anything touches the ERP**, and every write can be undone.

The four agents work as a team:

```
Inventory Management ──┐
Material Management  ──┤──►  raise situations  ──►  Outreach Desk drafts the
Rebalance Agent      ──┘                            document, you approve it
```

---

## Agent 01 · Inventory Management — the network control tower

### What it is for
This is the early-warning agent. It watches **all 58 materials across both
plants** every day and answers one question: *will anything stop a build line,
and what will it cost us if it does?*

### What it showcases
- **Network pulse** — units in the network, days of cover, connected plants /
  vendors / dispatch yards, and how many materials the agent has flagged.
- **Impact tiles** — the three numbers a plant head cares about: *days to the
  first line stop*, *how many build lines are affected*, and *how much
  committed sales revenue is blocked* behind the shortages (deduplicated, so
  vehicle prices are never double-counted).
- **"Caught before it costs you"** — what the agent intercepted: shortage
  units it can still recover, revenue it can protect, overstock positions,
  cash parked in excess, purchase orders that can safely be cancelled, and
  spend it can recall.
- **Projection explorer** — every material's next 60 days in one table. Rows
  are **sorted by priority**: worst status first, then whoever hurts soonest,
  then ABC class, then money at stake. Five tabs, each answering a different
  question:
  - **Whole network** — *"what needs my attention today?"* The full board:
    every material with its status, supplier reliability (actual lead time
    and on-time %), days of cover, the projected line-stop date, how many
    build lines it starves, the revenue blocked behind them, a 60-day health
    strip, and a hand-off button naming the agent that fixes it.
  - **Overstock** — *"where is my cash sleeping?"* Materials sitting above
    their plan target: the surplus quantity, the cash trapped in it, and the
    date the stock went idle. Hand-offs lead to the Rebalance Agent.
  - **Run-out risk** — *"what stops a line, and when?"* Critical and
    below-safety materials: the run-out date, the deepest projected
    shortfall, days left to act, and whether an **inbound ASN already covers
    the dip** — so nobody expedites what's already on a truck.
  - **Coverage** — *"is my replenishment healthy?"* On-hand stock against
    daily burn, days of cover, **safety stock as have / target** (amber when
    the buffer is missing or the setting is inflated), and everything
    inbound over the next 60 days.
  - **Network map** — *"where is all of this physically?"* Plants, suppliers
    and dispatch yards on a map of India, with supply lanes highlighted
    where a vendor runs late or customer revenue is at risk.
  All tabs share the same search and filters (status, supplier, ABC class,
  days-to-line-stop, revenue blocked) and the ABC risk strip.
- **Smart hand-offs** — every row already names the right agent for the fix
  ("Create PO plan", "Rebalance stock"), and when an in-transit shipment
  already covers a dip the agent says so ("Covered · track shipment") instead
  of raising a false alarm.
- **Run AI review** — a live scan that diagnoses root causes (late vendor
  POs, wrong lead-time master data, stale safety stocks, stock sitting at the
  wrong plant, quality holds, MOQ gaps…), pegs each one to the sales orders
  it endangers, and proposes governed actions with approval and undo.

### How it helps SCM
It replaces the morning spreadsheet hunt. Instead of scanning MRP exception
lists, a planner opens one screen and sees *what breaks first, what it costs,
and who fixes it* — with the agent's evidence one click away. Prioritising by
blocked revenue instead of exception count means the team works on what
actually protects the build program.

---

## Agent 02 · Material Management — the material workbench

### What it is for
This is the deep-dive agent. Pick any material and it assembles everything a
planner would normally collect from six SAP transactions — plan, BOM,
supplier record, open orders, shipments — into one workbench.

### What it showcases
Five tabs per material:

1. **Position & 60-day plan** — KPI strip (coverage, days on hand, inbound /
   outbound, units on open POs, daily burn), the 60-day projection chart
   (**hover any day to see the exact balance, receipts, consumption and
   safety level**), stock elsewhere in the network, and "the agent's call" —
   the best next action already reasoned out.
2. **Day-by-day plan** — the same plan as a daily pivot: receipts,
   consumption, net movement, projected balance and a covered / buffer /
   shortage status for every date.
3. **BOM explosion** — the bill of material as a **node-and-edge graph**:
   bought-in components (with their suppliers) fan in from the left, the
   selected material sits in the middle, and to the right are the assemblies
   it feeds and the vehicles those become, each edge labelled with the
   quantity per unit. A table below adds quantity per vehicle, weekly builds,
   the weekly need for this part, and which dispatch yards depend on it.
   Every node is clickable — the workbench jumps to that material.
4. **Planned vs actual** — supplier promise-keeping. A line chart plots each
   receipt's **actual lead time against the planned value** (hover any point
   for the full PO detail: ordered / promised / received dates, quantities,
   and whether the promise was kept). Below it: a per-supplier scorecard
   (planned vs actual days, on-time %, fill rate) and the receipt history.
   For parts built in-house the same tab switches to **production
   adherence** — planned order finish vs actual completion on the shop floor.
5. **POs & in transit** — the whole supply pipeline: live ASN shipment
   tracking with progress bars and ETAs, every open purchase order with
   received-vs-ordered progress and status (in transit / overdue /
   scheduled), and the firmed production orders and MRP proposals for
   in-house parts.

Plus **"Draft purchase order (AI)"** — one click hands the material to the
Outreach Desk with a fully prefilled PO: quantity sized from the plan gap,
prices, dates from real lead-time evidence, and **every sourcing option
scored, with Compass's recommended supplier preselected**.

### How it helps SCM
Root-cause analysis in minutes instead of hours. When a line is at risk, the
planner sees *which vehicles the part feeds* (BOM graph), *whether the
supplier's promises can be trusted* (planned vs actual), and *what's already
on the road* (pipeline) — then raises the fix without retyping a single
number.

---

## Agent 03 · Rebalance Agent — move inventory where it works harder

### What it is for
This agent chases idle capital. It finds stock sitting in the wrong place —
or in no place at all — and proposes the cheapest correction: move it, trim
it, or write it off.

### What it showcases
- **Capital opportunity** — the headline rupee value the open
  recommendations would put back to work.
- **Idle stock radar** — every position that needs attention, ranked by
  value, with an explicit **key date** on each row so the number is never
  ambiguous: *"Needed at Chakan by…"* for transfers, *"Surplus builds
  from…"* for excess, *"Last goods receipt…"* for dead stock. Selecting a row
  draws its projected-inventory chart — **hover to read the balance, the plan
  target, and how much capital is asleep above it**.
- **The agent's move plan**, in three tabs:
  - **Rebalance network** — plant-to-plant transfers where a 3-day internal
    move beats any vendor lead time, pre-checked against demand, transit
    time, safety stock and cash impact.
  - **Liquidate excess** — surplus supply to defer, reduce or cancel, valued
    at what it releases.
  - **Slow movers · AI plays** — materials with far more cover than the plan
    needs, each with a disposition: right-size the safety buffer, pause
    replenishment, work the stock down, return to supplier, markdown, or
    write-off review.
- Every recommendation shows **why the AI chose it**, its confidence, and
  three ways to act: assign it to a peer, execute it (with verification and
  undo), or **draft the paperwork in the Outreach Desk** — a purchase order
  for buys, a stock-transfer instruction for moves, a liquidation review for
  trims, with every detail carried over.

### How it helps SCM
Working capital discipline without the fire drill. The agent stops the
network from buying what another plant already holds, keeps surplus POs from
landing, and gives slow and dead stock an owner and a disposition instead of
letting it age silently in a warehouse.

---

## Agent 04 · Outreach Desk — outbound actions

### What it is for
This is the drafting and dispatch arm. It doesn't detect problems — the other
three agents raise them — it **turns each situation into a finished,
professional document** and holds it until a named person approves. Nothing
leaves the building on its own.

### What it showcases
- **Situations from the Compass agents** — a priority-sorted, scrollable
  radar where every case carries a chip naming the agent that raised it
  (⌁ Inventory Management, ▦ Material Management, ⇄ Rebalance Agent) and the
  value at stake.
- **Five document types**:
  - **Purchase order** — with a supplier-selection step where every sourcing
    option is scored from receipt history and Compass's pick is badged
    *"✦ Recommended by Compass"*; approving writes a simulated ERP PO,
    verifies it against a fresh plan run, and stays undoable.
  - **Delivery escalation** — past-due PO lines, the open value, the
    lead-time drift on record, and a recovery letter with requested dates.
  - **Quality claim / debit note** — blocked stock traced to the vendor's
    goods receipts, valued, with an 8D response deadline.
  - **Supplier scorecard** — period performance (on-time %, PPM, spend) with
    a proposed grade for the review meeting.
  - **Rebalance instruction** — internal memos for stock transfers and
    liquidation reviews raised by the Rebalance Agent.
- **The studio** — a step-by-step review of each draft: who it goes to, the
  evidence the agent gathered, the drafted fields with **per-field
  confidence** (high-confidence fields are prefilled; amber ones are locked
  until a human confirms them), a customization note, and a live preview of
  the final **letterhead A4 document with PDF download**.
- **Governance throughout** — an outbox of everything dispatched, rejection
  with a mandatory reason, undo for PO creations, and an audit log entry
  under the approver's name for every action.

### How it helps SCM
It closes the loop. Detection without action is just a prettier report — the
Outreach Desk converts every finding into the exact artifact the outside
world needs (a PO, a recovery letter, a claim, a scorecard, an internal
instruction), cuts document preparation from hours to seconds, and keeps a
clean audit trail of who approved what and why.

---

## The workspace around the agents

- **Resolution Hub** — a shared kanban where agent-raised actions and peer
  assignments live until they're resolved; work can be filtered by priority,
  owner, or AI-origin, and an autopilot toggle governs what the agents may
  execute alone.
- **Daily Digest** — a morning briefing written by the agents from the live
  plan: the stories of the day, per audience, with every number pulled from
  that morning's data.
- **Ask Compass** — a copilot drawer on every page for questions like "what's
  blocking the Trekker line?" or "which supplier is slipping?".
- **Dataset page** — full transparency into the synthetic SAP dataset behind
  the demo: 25+ real SAP tables (MARA, MARC, MDKP/MDTB, EKKO/EKPO/EKET/EKBE,
  MAST/STPO, AFKO/AFPO, VBAK/VBAP…), deterministic and reproducible, so every
  number on every screen can be traced to a table row.
