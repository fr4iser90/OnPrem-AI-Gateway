# 0.4.x Roadmap — Cost Transparency & UX

Driven by external feedback (forks, DMs): users want **costs in currency**,
**credible numbers**, and **better UX**. This roadmap is verified against the
codebase as of 2026-12-18 (v0.3.3) — features that already exist are listed
first so we do not rebuild them.

## Guiding principles

1. **Transparency** — every user sees what their usage costs in tokens, energy, and currency equivalent.
2. **Control** — admins steer limits, budgets, access, and resources without hunting.
3. **Simplicity** — a new admin understands the gateway within minutes.

Everything money-related stays an **estimate for transparency**, never a bill.
No payment processing in core (see Non-goals).

## Already exists — verified, do not rebuild

| Capability | Where |
|---|---|
| Per-request usage: tokens, duration, watts, `watt_hours`, `power_status` (`metered`/`no_probe`/`unreachable`), per-call `pp_tok_s`/`tg_tok_s` | `app/data/models.py` (`UsageEvent`) |
| Pre-aggregated daily rollups (day × team × key × service × model), incl. `watt_hours`, `pool_cost` | `UsageDaily`, used by usage pages |
| Real sidecar power sampling in the request path (`watt_hours_from_samples`) | `app/main.py`, `app/usage_pool.py` |
| Token-budget pool with model weights + windowed reset | `app/usage_pool.py` |
| Energy rollups per key and per owner | `app/stats.py` (`energy_by_key`, `energy_by_owner`) |
| Audit log with hash chain + Settings page | `app/audit.py`, `AuditLog` |
| Webhook alerts: quota (single `quota_warn_pct`, default 80), rate limit, thermal, source down, admission; test button | `AlertConfig`, `app/web/ops.py` |
| SMTP mailer (welcome mail) | `app/mailer.py` |
| API keys: `expires_at`, `last_used_at`, RPM/concurrency/daily quota, allowlists, per-key limits, priority | `ApiKey` |
| Per-source thermal guard, catalog sync, `auto*` routing aliases | existing |

## P0 — Cost engine (currency display)

The core ask. Small diff, high visibility.

1. **Pricing settings** (new section in Settings, or extend `AuthSettings`):
   - `cost_display_enabled` (default off — opt-in, because Wh is an estimate)
   - `currency` (EUR / USD / CHF; symbol + ISO code)
   - `price_per_kwh` (default `0.30`, admin overwrites)
   - `pricing_version` (integer, bumped on every price/currency change)
2. **Price snapshot per event.** New columns on `UsageEvent`:
   - `cost_price_per_kwh` (Float — the price in effect when the event was written)
   - `cost_eur` (Float — `watt_hours / 1000 × cost_price_per_kwh`, computed once at write time)
   - `cost_status` (`metered` | `estimated` | `unavailable` — extends `power_status` semantics; `estimated` = derived from auth-time estimate or TDP fallback without sidecar samples)

   **Invariant:** changing the tariff later only affects *new* events. Historical
   views sum stored values and never re-multiply with the current price.
3. **Central cost helper** — one module (`app/cost.py`) owns the formula,
   currency formatting, and status labels. Templates and exports call it; no
   formula lives in HTML.
4. **`UsageDaily.cost_eur`** column, summed at rollup time (same snapshot rule).
5. **Display surfaces:**
   - Portal `/usage` and `/usage/daily`: € column next to tokens/Wh, per day and per key
   - Portal keys page: Wh/€ per key (`energy_wh_by_key_ids` already exists)
   - Admin owner overview: `energy_by_owner` gains a € column
   - CSV export: `cost_eur` + `cost_status` columns
6. **Honesty badges** (all surfaces):
   - measured → `0.034 kWh · €0.010`
   - estimated → `≈ 0.034 kWh · ≈ €0.010`
   - unavailable → `no metering data` (never a fabricated number)
   - footer/tooltip: "Richtwert auf Basis geschätzter/gemessener Energie"
7. **Tests:** rounding, tariff change (old events keep snapshot price),
   missing metering → `unavailable`, daily rollup sums.

## P1 — Trust in the numbers

Root cause of "die Zahlen stimmen nicht wirklich": the Wh estimate quality.

1. **Per-source `tdp_watts`** field on Services (admin types e.g. 250 for a GPU).
   Fallback ladder per source: sidecar samples → TDP estimate → `unavailable`.
2. **Per-model tok/s calibration.** `observed_tokens_per_sec()` is global; use
   per-model `pp_tok_s`/`tg_tok_s` averages from `UsageEvent` so long-prompt and
   short-generation calls are not blended.
3. **Cost attribution per source** (data already indexed on `UsageEvent.service`):
   energy + € rollup per source — "which GPU produced which cost, and who used it".

## P1 — Budgets & alerts

1. **Budgets with € equivalent.** Extend the existing pool concept: admin sets a
   monthly budget (tokens) and the UI shows its € equivalent at the current price.
   Optional per-user `budget_eur_month` input that converts to token limits.
2. **Alert thresholds 50 / 80 / 100 %** instead of the single `quota_warn_pct`
   (migration: existing 80 → kept as-is in the new list).
3. **Per-user email notice** on budget crossing via existing SMTP (opt-in).
   Discord/Telegram = plain webhooks, already coverable by `AlertConfig`.

## P2 — UX

1. **Setup checklist** on the first dashboard (extend the existing setup flow —
   do not rebuild): source added? models synced? user created? key handed out?
2. **Cost card** on the ops dashboard: "This week: X kWh ≈ €Y" as the first number.
3. **User dashboard upgrade:** month cards (cost equivalent, energy, requests,
   tokens in/out), top models with energy column, comparison vs. previous month
   (cheap via `UsageDaily`), per-key breakdown, remaining budget.
4. **Consistent empty states** with next step, not blank charts.
5. **JSON export** next to CSV (usage pages).

## P3 — Later

- **Carbon footprint:** optional `co2_factor_g_per_kwh` setting → CO₂ column next
  to €; clearly labelled estimate, never pseudo-exact.
- **Donation link:** single optional field in Settings (admin pastes a PayPal /
  GitHub Sponsors link), shown in Portal/Help. No payment processing.
- **Energy-aware smart routing** building on existing `routing_strategy` /
  `preferred_source`.

## Explicit non-goals

- **No Stripe / PayPal / invoicing in core.** Positioning is on-prem sharing
  among friends, not SaaS billing. Charging for usage would add tax/compliance
  surface (invoice requirements, record retention) that contradicts the product.
  A donation link (P3) covers "I want to support you" with zero compliance load.
- **No billing-grade accuracy claims.** Everything stays "Richtwert" unless the
  sidecar measured it; the status badges make that visible.

## PR decomposition

| PR | Contents |
|----|----------|
| 1 | Pricing settings + migration + `app/cost.py` + unit tests |
| 2 | `UsageEvent` snapshot columns (`cost_price_per_kwh`, `cost_eur`, `cost_status`) + write path + `UsageDaily.cost_eur` |
| 3 | Portal € display (usage, daily, keys) + status badges |
| 4 | Admin rollups (owner, per-source) + CSV/JSON export columns |
| 5 | Per-source `tdp_watts` + per-model tok/s calibration |
| 6 | Dashboard UX (cost card, user month cards, setup checklist, empty states) |
| 7 | Budget alerts 50/80/100 + per-user email + CHANGELOG/screenshots |

**Gotchas:** new HTML templates must be registered in `PAGE_KIND`
(`tests/test_design_contract.py`) or CI fails; run `./scripts/install-git-hooks.sh`
once per clone. Migrations must keep existing installs intact (additive columns
with defaults only).

## Community (small, do alongside)

- Enable GitHub Discussions; add issue templates (bug / feature).
- Link this roadmap from README.
- `CONTRIBUTING.md` with PR rules for forks.