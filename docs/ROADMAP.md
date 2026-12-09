# Roadmap

Target audience for near-term work: ~8 users (operator + colleagues + friends) on a
homelab / small fleet. Prefer low ops overhead over enterprise SSO/HA.

Linked from [CHANGELOG.md](../CHANGELOG.md) Unreleased / planned 0.3.0.
No prior ROADMAP.md. User: "ja bitte , wenns geht Backup/Export → Metrics/Alerts → Onboarding-Snippets"

## [0.3.0] — planned order

### 1. Backup / Export

**Goal:** Survive SD-card / host death without re-clicking Sources, Aliases, Grants.

| ID | Ticket | Notes |
|----|--------|--------|
| `0.3-B1` | Admin **Export** (JSON or ZIP): `auth_settings`, `backend_sources`, `catalog` enable/meta notes (not raw upstream blobs), `model_aliases` + candidates, `teams`/grants shape, SMTP flags (no secrets by default) | Secrets (API key hashes, SMTP password, user password hashes) **opt-in** or never |
| `0.3-B2` | Admin **Import** with dry-run + conflict policy (skip / replace) | Same schema version field in export |
| `0.3-B3` | Document restore path in README (`docker compose` volume + import) | One happy-path recipe |

**Done when:** Fresh DB + import restores routing (`auto*`, aliases, sources, grants) so clients keep working.

---

### 2. Metrics / Alerts

**Goal:** Answer “who broke the box?” without SSH into logs.

| ID | Ticket | Notes |
|----|--------|--------|
| `0.3-M1` | Gateway `GET /metrics` (Prometheus): request count, latency, 4xx/5xx, upstream busy/queue, tokens if already counted | Scrape from existing Prometheus/Grafana or Victoria |
| `0.3-M2` | Ops UI: simple usage rollup (user / key / source) for last 24h–7d | You already have usage + CSV export — surface top consumers |
| `0.3-M3` | Alerts to operator only: webhook and/or SMTP — thermal pause, admission saturation, source down after N probes | Reuse `AlertConfig` / SMTP if present; no spam to friends |

**Done when:** You get one alert when a box is hot/down, and can see which friend burned the daily pool.

---

### 3. Onboarding snippets

**Goal:** Friend gets invite → key → working Claude Code / Cursor in under 5 minutes.

| ID | Ticket | Notes |
|----|--------|--------|
| `0.3-O1` | After key create: copy blocks for Base URL, `X-Api-Key` / Bearer, recommended model `auto` (and Anthropic base if enabled) | Cursor + Claude Code + curl |
| `0.3-O2` | Short “for users” page or Overview panel: which aliases exist, what `auto` means, fleet-follow one-liner | No admin jargon |
| `0.3-O3` | Invite email / success screen links to that page + your public base URL | SMTP optional; always show link in UI |

**Done when:** New user with grant can paste one snippet and chat without asking you for model ids.

---

## Explicitly out of 0.3

OIDC/SAML, SCIM, multi-region HA, semantic cache cluster, full PII policy engine.
Revisit only if the 2 colleagues need company IdP.
