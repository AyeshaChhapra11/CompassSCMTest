# Compass — The Agents

Compass is an AI-powered supply-chain control tower for a vehicle maker
(Sahyadri Motors). It reads live SAP data — stock, purchase orders, BOMs,
production orders, goods receipts, sales orders — and puts five AI agents on
top of it. Each agent watches one part of the supply chain, explains what it
found in plain language, and drafts the fix. **A named person always approves
before anything touches the ERP**, and every write can be undone.

The five agents work as a team:

```
Inventory Management ──┐
Material Management  ──┤──►  raise situations  ──►  Outreach Desk drafts the
Rebalance Agent      ──┤                            document, you approve it
Commitment Monitor   ──┘
```

---

## Agent 01 · Inventory Management — the network control tower

### What it is for
This is the early-warning agent. It watches **all 58 materials across both
plants** every day and answers one question: *will anything stop a build line,
and what will it cost us if it does?*

### What it showcases
- **Network pulse — the executive KPI strip** — six numbers in a single row,
  chosen so leadership and buyers read the same board: *days to first line
  stop* (production continuity), *revenue at risk* (build lines and committed
  sales lines exposed, deduplicated so vehicle prices are never
  double-counted), *inventory on hand* (value at standard price, with units
  network-wide), *days of cover* (with the share of materials at a healthy
  position), *capital in overstock* (releasable without breaching service
  levels), and *recallable PO spend* (open purchase orders no demand actually
  needs). Risk tiles turn red the moment they bite.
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
  it endangers, and proposes governed actions with approval and undo. The
  review now runs **on screen**: a live overlay streams the agent's phases
  (Monitoring → Diagnosing → Awaiting approval), types out its reasoning per
  root cause, stacks the cause cards as they're found, and closes with a
  **network brief** — an analyst's paragraph composed from the freshly
  reviewed plan.
- **AI in the Projection explorer** — the explorer is no longer just data:
  - **✦ 7-day plan tab** (the default tab) — the agent pools every attention
    item from every other tab and schedules it **worst-first,
    soonest-first**: a day mixes covering shortages, approvals, buffer
    updates, supplier follow-ups and rebalancing if that is what matters
    next. Each task carries a P1–P3 severity pill, a named owner, a
    one-click hand-off and what resolving it unlocks in rupees; each day's
    headline states the **outcome if the day lands** ("Done well →
    ₹2.8 Cr of committed sales protected, the drafted fixes go live").
    Days are capped so the week stays workable; what doesn't fit is counted
    honestly as next week's radar, and the closing "Re-run the AI review"
    always anchors day 7.
  - **Compass read on every row** — a **"✦ Why" button** on each material expands the
    AI's one-line diagnosis written from that row's own numbers ("Stock runs
    dry in 4 days, and the supplier's real 22-day lead time means a fresh PO
    lands too late — expedite or transfer, don't reorder") plus the evidence
    chips behind it: on-hand, burn, cover, buffer, the supplier's actual
    lead time and on-time record, the deepest projected dip.
  - **Run-out risk tab** carries the Monte Carlo **line-stop odds** column
    (probability % + severity tag), sorts by severity band then run-out
    date, and adds an **AI disposition** per row — track the inbound,
    approve the drafted PO, pull the transfer, or expedite when a fresh
    order would land too late.
  - **Coverage tab** carries an **AI disposition** per material — trim /
    raise / set the buffer to the optimizer's target, with "Queue governed
    update" wired straight into the approval queue.
  - **Overstock tab** carries an **AI disposition** per position — trim open
    supply, pause replenishment, work the stock down, markdown or write-off
    review — each with the reasoning and the rupee effect.
- **Whole-board AI check** — "Compass's take on the whole board" sits above
  the explorer and **runs itself on page load**: it scores the network 0–100
  across four legs (supply
  reliability, revenue exposure, buffer discipline, capital efficiency) with
  graded bars, writes the agent's verdict as a streamed narrative, and names
  the **top three do-today actions**, each a one-click hand-off to the agent
  that fixes it.
- **The engines behind the columns** — computed locally, deterministic and
  reproducible, no data leaves the machine: a **Monte Carlo line-stop
  simulation** (250 seeded runs per material; receipts jittered by the
  supplier's actual lead-time deviations, demand by its observed
  variability) powers the odds column and the copilot's risk answers, and a
  **service-level safety-stock optimizer** (King's formula; A 99% · B 95% ·
  C 90% by ABC class) powers the coverage dispositions — every buffer
  change flows as a `fix_safety_stock` action through the approval queue
  with before-image undo.

### How it helps SCM
It replaces the morning spreadsheet hunt. Instead of scanning MRP exception
lists, a planner opens one screen and sees *what breaks first, what it costs,
and who fixes it* — with the agent's evidence one click away. Prioritising by
blocked revenue instead of exception count means the team works on what
actually protects the build program.

### The questions leadership asks — answered from live data
Five questions every automotive SCM leadership team asks, each answered by
something the demo shows:

- **"Which shortage threatens output first?"** — the board opens pre-ranked
  by time-to-line-stop and revenue at risk (projection explorer + impact
  tiles); triage is complete before the morning meeting starts.
- **"Why did we pay premium freight for material already in transit?"** —
  ASN netting marks covered dips *"Covered · track shipment"* before the
  expedite is raised, so that invoice stops recurring.
- **"Finance wants the inventory number down. By how much, and where?"** —
  the exact capital in excess stock, the cancellable open orders, and a
  governed release plan (the Network pulse strip + the Overstock tab) —
  defensible in any working-capital review.
- **"When were our safety stocks last reviewed?"** — the service-level
  optimizer recalculates every buffer from actual demand and lead-time
  variability, deployed through named approval with undo.
- **"A critical supplier is slipping — what is our exposure?"** — what-if
  scenarios and the 250-run Monte Carlo quantify the lines affected and
  settle the call: expedite, transfer, or hold with confidence.

The **Compass Plan** ties it together: the AI compiles the week into a 7-day
execution plan — every attention item sequenced worst-first, severity-graded
P1–P3, owner-assigned, one click from hand-off, with the revenue each day
protects stated up front.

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

## Agent 05 · Commitment Monitor — the promise watchtower

### What it is for
A supply chain runs on promises: the delivery date a supplier confirmed, the
finish date the shop floor committed to. This agent treats every one as a
**commitment to be watched**, scores it against the promiser's own track
record, and predicts the breach *before* the due date arrives — not after.

### What it showcases
- **The commitment ledger** — every open promise in the network (supplier
  schedule lines and production-order lines together), each with its promised
  date, a **predicted landing date** computed from the promiser's actual
  delivery history, the open value riding on it, and a status: broken →
  breach predicted → drifting → on track. Tabs split supplier and production
  promises; search covers material, order and counterparty.
- **Breach radar** — the attention list: promises already broken plus those
  whose predicted arrival lands **after the day production runs out** of the
  material. A slip the plan absorbs is noise; one that starves a line is a
  flagged breach with the buffer (or deficit) in days on the row.
- **Predictive scoring** — the predicted slip is the supplier's chance of
  being late times their typical lateness when late, from goods-receipt
  history against confirmed schedule-line dates; confidence reflects sample
  size. Production promises are scored the same way from shop-floor
  completion history per plant.
- **Reliability scoreboard** — promise-kept % per supplier with the trend
  (improving / steady / slipping from the two halves of their history),
  typical slip when late, receipts on record, and the value currently riding
  on each vendor.
- **Pre-emptive hand-off** — one click drafts a delivery-confirmation /
  recovery letter in the Outreach Desk for a predicted breach, with the track
  record cited as evidence and the requested date set to the day production
  needs the parts. Same governance as everything else: named approval,
  nothing dispatched on its own.

### How it helps SCM
It ends the past-due surprise. Expediting starts when the evidence says a
promise will slip — days or weeks before the due date — and supplier
conversations shift from anecdotes ("you're always late") to receipts ("25%
kept on time over your last 12 deliveries"). Chasing becomes early,
evidence-backed, and rare.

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
  blocking the Trekker line?" or "which supplier is slipping?". **Point &
  ask**: double-click anything the board knows — a material row, a KPI tile,
  a 7-day-plan task — and Compass locks onto it: the element highlights, a
  focus chip appears in the drawer, and every question is answered about
  that thing (its risk, its supplier record, its buffer, its fix), with the
  suggestion chips switching to match. The **⌖ Select button** turns on
  selection mode: single-click several items, hit Enter, and Compass opens
  with all of them focused for side-by-side comparison. One click on a
  chip's × (or Clear all) widens back to the whole network.
- **Dataset page** — full transparency into the synthetic SAP dataset behind
  the demo: 25+ real SAP tables (MARA, MARC, MDKP/MDTB, EKKO/EKPO/EKET/EKBE,
  MAST/STPO, AFKO/AFPO, VBAK/VBAP…), deterministic and reproducible, so every
  number on every screen can be traced to a table row.
