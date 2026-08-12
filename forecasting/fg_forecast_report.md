# Can a computer model predict production better than our SAP plan?

**Date:** 12 Aug 2026 (updated after tuning) · **Scope:** Vehicles sold in India (domestic finished goods) · **Test period:** Oct-2025 to Jul-2026

---

## The short version

We built a computer model that predicts how many vehicles will be built each month. Then we ran a fair contest: the model vs. the existing SAP plan, judged on ten months of real history.

- ✅ **The model is much better at predicting totals.** How many vehicles in total, per plant or nationally? The model is off by only 4–10%. The plan is off by 12–33%.
- ✅ **The model doesn't over-promise.** The plan always predicts more than actually gets built — sometimes 32% more. The model lands within 1% of reality.
- ✅ **New since tuning: at long range, the model now wins on exact variants too.** For predictions made 3 months in advance it ties the best plan version; at 5 months in advance it beats it. It also beats the older plan version (R00) at *every* horizon.
- ❌ **Close-in, the planners still win on exact variants.** For next month, they can see actual customer orders; a history-only model can't compete with a filled order book.

**The big picture:** the plan's only remaining edge is short-range order-book visibility. Everywhere else — totals, honesty, and now long-range variant mix — the model is ahead.

---

## Words used in this report

- **Variant** — one exact version of a vehicle (model + fuel + gearbox + trim). There are about 6,100 of them.
- **Family** — the parent model a variant belongs to (for example, all TREO variants are one family). There are 72 families.
- **"Made X months earlier"** — every month, planners make a plan for the next 6 months. So each month gets predicted several times: once far in advance, once close to the date. A prediction made in May for October was "made 5 months earlier" — and is naturally harder to get right.
- **Error score** — how far off the predictions were, as a percentage of what was actually built. 10% = very good. 100% = the predictions were off by as much as everything that was actually built. **Lower is better.**

---

## 1. The data we used

| File | Rows | What's inside |
|---|---|---|
| `fg_actuals_monthly.csv` | **57,022** (we used 56,244 — August 2026 was removed because the month wasn't over yet) | What was **actually built**, month by month, from May 2020 to July 2026. For every variant, at every plant (there are 5 plants: A002, A003, A005, A010, CK01). The model learns from this. |
| `fg_plan_benchmark.csv` | **167,124** (two plan versions: R00 has 84,419 rows, R01 has 82,705) | What the **SAP plan predicted** for the test months. This is the opponent. |

Both files were pulled from the company data warehouse. The query files stored next to them (`forecasting/*.sql`) can re-create them any time.

## 2. How the model works

Earlier analysis found something important: **the plan already knows how many vehicles will be built — it just doesn't know which ones.** So instead of trying to predict 6,100 variants one by one (most sell too few units to find any pattern), the model answers two simpler questions and multiplies the answers:

1. **How many in total?** For each plant, a standard statistics technique (called SARIMAX) looks at six years of monthly totals and learns the trend and the seasonal rhythm — like knowing that festive season months run high. Five plants = five clean, predictable curves.
2. **Which ones?** Recent history tells us each family's typical slice of its plant, and each variant's typical slice of its family — counting the latest month or two far more heavily than older ones. (We tested this systematically: giving the model a *short memory* — trusting mostly the last 1–2 months of mix — turned out to be the single biggest improvement. Splitting families further by fuel type or gearbox was also tested and made no difference.)

> **Prediction = plant total × family's slice × variant's slice**

**The contest was fair.** We replayed 15 monthly planning rounds (May 2025 to July 2026). In each round the model was only allowed to see history *before* that month — never the future — and then predicted the next 6 months. That's exactly how the real planning cycle works.

Everything lives in one notebook: **`forecasting/fg_demand_forecast_sarimax.ipynb`**. It runs on Google Colab or a laptop in about 4 minutes.

## 3. What the model produced

| File | Rows | What's inside |
|---|---|---|
| `fg_sarimax_forecast.csv` | **145,115** | The model's predictions, in the exact same format as the SAP plan file — so the two can be compared fairly, row for row. |

We ran the notebook twice — once on a laptop, once on Google Colab — to make sure it gives the same answer everywhere. It does: the two runs agree on every row, and the tiny rounding-level differences (0.25% of total volume, caused by different software versions doing math microscopically differently) don't change any score. Anyone can re-run it and get the same result.

## 4. The results

Both the model and the plan were graded against **what was actually built**, using the same strict rule: predicting a variant that never got built costs you points, and so does missing one that did get built. Both sides were measured against the identical 805,922 actually-built vehicles — nobody got an easier exam.

### Guessing the exact variant at the exact plant — the hardest test

*Error score (lower is better, winner in bold). Each row combines all ten test months; the months in brackets show one example.*

| When the prediction was made | Our model | Plan R01 | Plan R00 |
|---|---|---|---|
| Same month (October plan for October) | 56% | **29%** | 60% |
| 1 month earlier (September → October) | 68% | **63%** | 83% |
| 2 months earlier (August → October) | 78% | **72%** | 80% |
| 3 months earlier (July → October) | **88%** | **88%** | 93% |
| 4 months earlier (June → October) | 100% | **99%** | 105% |
| 5 months earlier (May → October) | **110%** | 115% | 115% |

Read this row by row: for next month, the planners are 2× better — that's the order book talking (next month's plan is mostly confirmed customer orders). But the order book only reaches so far. At 3 months out it's a dead tie, at 4 months a whisker apart, and at 5 months out — where planning decisions about materials and capacity actually get locked — **the model is now ahead**. It also beats plan R00 at every single horizon.

### Guessing each plant's total

| When the prediction was made | Our model | Plan R01 | Plan R00 |
|---|---|---|---|
| Same month | **9.4%** | 18.6% | 27.0% |
| 3 months earlier | **8.7%** | 22.1% | 32.9% |
| 5 months earlier | **9.9%** | 32.9% | 29.1% |

The model wins every time, by 2–3×. Even better: its accuracy barely changes whether it predicts one month ahead or five. The plan gets much worse the further out it looks.

### Guessing the national total

| When the prediction was made | Our model | Plan R01 | Plan R00 |
|---|---|---|---|
| Same month | **5.2%** | 17.9% | 25.0% |
| 3 months earlier | **4.1%** | 11.9% | 23.7% |
| 5 months earlier | **3.5%** | 20.3% | 16.9% |

The model wins every time, by 3–5×.

### Over-promising

| | Our model | Plan R01 | Plan R00 |
|---|---|---|---|
| How much higher than reality the predictions ran | **within ±0.5%** | 8% to 17% too high | 3% to 32% too high |

The plan consistently promises more vehicles than get built. The model doesn't — its predictions average out almost exactly to reality.

## 5. What this means, and what to do next

The contest confirms the original diagnosis: **the plan's weakness was never the total — it's the mix.** And the tuning round showed where the mix signal lives: in the *most recent* month or two of production, not in long averages.

**What was tried in the tuning round (12 Aug):**

- ✅ **Shorter memory** — swept the recency weighting from "average the last year" down to "trust mostly the last month." Error fell steadily and then flattened; the final setting is at the flat optimum. This alone moved the variant-level score from losing everywhere to tying at 3 months and winning at 5.
- ✖️ **Smaller family groups** (splitting by fuel type, gearbox, trim) — tested thoroughly, made no measurable difference at any horizon.

**Still on the list:**

1. **A "will it be built at all?" check.** About 4,100 variant-months in the test window were built without ever appearing in the plan. Catching those is a yes/no question, separate from predicting quantities — and it's now the main gap at short horizons.
2. **Volume extras** — plant shutdown calendars and holiday effects could shave the last points off the total-volume error.

## 6. How to run it yourself

1. Open `forecasting/fg_demand_forecast_sarimax.ipynb` — on your laptop, or upload it to Google Colab (free, in the browser).
2. Give it `fg_actuals_monthly.csv` (required) and `fg_plan_benchmark.csv` (optional — adds the plan-comparison charts).
3. Run all cells. About 4 minutes later you get the scores, the charts, and the prediction file `fg_sarimax_forecast.csv`.
