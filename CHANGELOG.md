# Changelog

All notable changes to OnPrem AI Gateway are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- **Users page: toolbar, focused usage panel, tighter rows** — the user list gets a filter box and a persisted “Hide disabled” toggle, and the header a “+ Add people” button that opens and jumps to the invite/create panel. The usage-by-user table hides users without traffic in the range behind “Show all users (n)” (rows with data and the unattributed bucket stay visible), and the budget badge becomes a one-line `96 % · 96k/100k` pill with the exact values and reset window in the tooltip. The Manage column is a fixed two-row grid (keys + create key / disable + edit) and status badges sit inline next to the name instead of on a second line

- **Sidebar labels no longer collide; Team group only for team members** — personal pages now read “My overview” / “My usage” and the fleet pages “Fleet dashboard” / “Fleet usage”, so no label points at two destinations; the Team nav group shows only for users who are actually in a team — team-less users previously got a dead-end empty Teams page while teams mode is on

### Fixed

- **No home-LAN addresses left in the public repo** — the Services example line, the setup wizard address placeholder, `.env.example` and one integration test used a real backend IP; all now use the generic `192.168.1.10` example style already used elsewhere

## [0.5.22] — 2027-01-01

### Changed

- **Catalog table fits a 1280 px window and pins On/Model while scrolling** — the checkbox column merged into the model cell so one sticky column keeps row context without width math; Tags/Note/Docs/Sampling inputs slimmed to what a 945 px wrap offers (full values stay reachable via hover tooltips and focus), taking the table from 1,396 px to exactly fit. Parked/down rows dim by colour instead of row opacity, which would turn the sticky column translucent mid-scroll

- **`/models` catalog is scoped instead of one long scroll** — a sticky tab bar (Chat / Embed / Extractor / STT / TTS / … plus an **Aliases** tab) switches kind sections client-side inside the single save form, with server-rendered counts on each tab. Hidden sections keep submitting, so **Save still writes every kind** even when only one tab is visible. The selected tab survives reloads (`localStorage`) and deep-links via `?kind=chat`. Density: the `recommended_sampling` textarea collapses into a per-row preview line (click to edit; a catalog row drops from ~148 px to ~56 px), long model ids ellipsize with a tooltip instead of wrapping five lines, and a new **Hide parked / deactivated** toggle (persisted) removes the greyed rows of deactivated sources. While the filter box has text, all sections show again so a search never lands on an empty tab

## [0.5.21] — 2026-12-31

### Added

- **Claude Code setup panel on `/help`** — every user with chat access gets a copyable shell snippet (`ANTHROPIC_BASE_URL` — the host *without* `/v1`, since Claude Code appends the Messages path itself — plus `ANTHROPIC_API_KEY` and an `ANTHROPIC_MODEL` suggestion naming a model id the user may actually call), so Claude-Code-style clients self-configure from the help page instead of a hand-written note

### Changed

- **`/help` only advertises what the account may actually call** — the web help page used to show every API example (embeddings, STT, TTS, extract included) and every alias / recommended id, regardless of grants. It now filters by the logged-in user's access ceiling with the same primitives as `GET /v1/models` and `GET /v1/help`: examples of ungranted kinds disappear, aliases whose target lives on an ungranted source disappear, unreachable recommended ids are replaced by an honest hint, and the chat / Anthropic examples suggest a callable model id instead of a hardcoded `auto`. Users without any grant see a “No API access yet” note — the `/v1/models` and `/v1/usage` examples stay, since those endpoints answer for every key. Platform admins (unrestricted ceiling) keep the full page

## [0.5.20] — 2026-12-31

### Added

- **`GET /v1/help` surfaces admin catalog notes** — each capability now carries a `descriptions` map (`model_id` → note) whenever the catalog rows carry an admin note — the same text `GET /v1/models` sends as `description`. This is where placeholder ids gain their real-world meaning: sources without a model list (ComfyUI image backends, whisper-style STT) seed a catalog row named after the source, and the note then documents what actually runs behind it (real model name, quantization, …). The `anthropic` block mirrors the chat notes, and keys without any visible notes get no `descriptions` key at all. Notes stay subject to the same per-key visibility rules as the model lists

- **Admin API: `PATCH /api/admin/v1/catalog/models`** — set or clear one catalog model's note via `{source_name, model_id, short_note}` (empty string clears; unknown row → 404). Audited as `admin_api.catalog.note`. Notes are readable by every key holder through `/v1/models` and `/v1/help`, so they should stay model-centric — no host names or addresses

## [0.5.19] — 2026-12-31

### Added

- **Admin API: user management** — `POST /api/admin/v1/users` creates a user with the same rules as the UI form: email required (it is the login; password reset works on it), password ≥ 8 characters stored hashed, username optional (a pending handle until first login, with `must_change_password` forced), `is_platform_admin` flag, and new non-admin users receive the configured default source grants exactly like the UI. Optional `send_welcome_email` reuses the SMTP welcome flow and is validated **before** anything is created — without SMTP the call fails 400 and no half-created account remains. `PATCH /api/admin/v1/users/{id}` activates/deactivates via `is_active` — deactivation instead of deletion: a deactivated user cannot log in and their keys lose admin-API access (the owner must be active); deactivating your own account is rejected so an admin cannot lock themselves out. Password reset and hard delete deliberately stay UI-only. All mutations are audited (`admin_api.user.create`, `admin_api.user.update`, `admin_api.user.welcome_mail`)

### Changed

- **Admin API master switch** — Settings → Access gains *Enable Admin API* (`admin_api_enabled`). When off, every `/api/admin/v1` route answers `403` **before** the key check — a kill switch for installs that never use the API. Fresh installs default to off (opt-in); existing installs are migrated to on (`ALTER TABLE … DEFAULT 1`) so established automation keeps working across an upgrade. The switch state is part of the `settings.access` audit entry. See the README section “Admin API” for the user endpoints and the kill switch

## [0.5.18] — 2026-12-31

### Changed

- **`GET /v1/help`: the `anthropic` capability now advertises both accepted auth forms** — next to the canonical `headers` block (`x-api-key`) it carries a `headers_bearer` block (`Authorization: Bearer YOUR_KEY`, plus the same `anthropic-version` and `Content-Type` headers), and the note states that either form works. Bearer was already accepted on `POST /v1/messages` (the proxy forwards `Authorization` and `X-Api-Key`, and the app accepts either) — the help document simply did not show the alternative

## [0.5.17] — 2026-12-31

### Fixed

- **`GET /v1/help` now lists the synthetic `auto*` aliases** (`auto`, `auto-quality`, `auto-long` from Settings → Routing) exactly like `GET /v1/models` does — previously the help document under-reported that alias family, and the chat example did not recommend `auto` even when it was available. Found by comparing the live `/v1/models` and `/v1/help` outputs; the builder now calls `auto_alias_list_entries` in addition to the DB alias list

## [0.5.16] — 2026-12-30

### Changed

- **`GET /v1/help`: the `anthropic` capability now carries the model list** — the Anthropic Messages block mirrors the visible chat `models` and `aliases` (previously it only referenced them in a note), so agents configuring Claude-Code-style clients get everything in one block

## [0.5.15] — 2026-12-30

### Added

- **`GET /v1/help` — per-key capability help for agents and clients**: a machine-readable JSON document that tells the calling API key exactly what it may use on this gateway. Supported capabilities: **chat** (`POST /v1/chat/completions`), **Anthropic messages** (`POST /v1/messages`), **embeddings** (`POST /v1/embeddings`), **schema extract** (`POST /v1/extract`), **speech-to-text** (`POST /v1/audio/transcriptions`, multipart `file` + `model`), **text-to-speech** (`POST /v1/audio/speech` — `model` is the voice id, not the word "tts") and **image generation** (`POST /v1/images/generations` — `size` 256–2048 per side divisible by 16, `n` must be 1, optional `negative_prompt` / `seed`, answers base64 in `data[].b64_json`). Each capability carries the visible model ids and aliases, a per-field `args` description and a runnable `curl` `example` using a `YOUR_KEY` placeholder — the caller's real key is never echoed. Auth is identical to `/v1/models` / `/v1/usage` (`X-Api-Key` or `Authorization: Bearer`; 401 for invalid or expired keys). The response applies the same visibility rules as `GET /v1/models` (service grants, model allowlists, enabled catalog rows, parked sources excluded), so it never advertises more than the key may call — capabilities without a visible model or alias are omitted entirely. The reverse proxy routes `location = /v1/help` straight to the app's own key auth (no `auth_request` hop, same reason as `/v1/usage`). See the README section “Capability help for agents” for usage

## [0.5.14] — 2026-12-30

### Added

- **Copy buttons on the /keys client snippets**: the post-creation “Copy this key now” flash now gives each client snippet (curl, Cursor / OpenAI SDK, Claude Code / Anthropic) a one-click **Copy** button — the same clipboard copy that shipped with the /help examples in 0.5.13 (Clipboard API, with a select-the-text fallback for non-secure origins). The snippets keep their `select-all` click-to-select behaviour as a fallback

### Changed

- **/models marks models of deactivated (parked) sources**: when a service is deactivated in Services, its catalog rows stay listed (parked ≠ deleted) but now carry a `source parked` badge and are greyed out — so they can no longer be mistaken for routable models. Re-activating the source removes the marker right away. No routing or data change: parked-source models stay excluded from routing and from `GET /v1/models` exactly as before, and re-activating a source makes them usable again without touching individual models

## [0.5.13] — 2026-12-30

### Added

- **/help: copyable, commented examples for every service type** — the Getting-started page now ships ready-to-paste request examples for model listing, chat, Anthropic messages, embeddings, image generation, speech-to-text, text-to-speech, schema extract, and the usage API. Every snippet carries `#` comments that document the endpoint, the auth header, and each body field, so a copied snippet doubles as a format note a client — or an LLM — can read and act on. Each example gets a **Copy** button (Clipboard API, with a select-the-text fallback for non-secure origins) that puts the whole commented block on the clipboard. A pointer to `GET /v1/models?kinds=all` shows how to discover the STT/TTS/image model ids that `/v1/models` hides by default

## [0.5.12] — 2026-12-30

### Added

- **Admin API: grant management** (`/api/admin/v1/…`): service grants and model allowlists for **users, teams, and API keys** are now manageable as JSON — not only through the browser UI. New endpoints: `GET /users`, `GET /teams`, `GET /keys` list the grant targets with their ids, and `GET`/`PUT …/{id}/grants` reads or **replaces** a target's `services` + `models` in one call. Key grants are clamped to the owner's (or team's) ceiling exactly like the UI, so a key can never exceed its owner's access; a platform-admin user refuses grant edits because they already have full access. A key with an empty service list inherits its owner's full access (the UI's "none checked = all from grant"); empty services on a user/team grant nothing. Every change is audited (`admin_api.grant.update`)

- **Admin API: source start/stop control** (`POST /api/admin/v1/sources/{id}/control` with body `{"action": "start"}` or `{"action": "stop"}`): trigger a source's configured start/stop endpoint from a script — the same behaviour as the buttons on the Services page. The gateway sends a plain HTTP **POST** (hard 10 s timeout, redirects not followed), adds `Authorization: Bearer <token>` when the source has a control token, and counts any `2xx` as success; the host-side controller does the actual work. Every attempt — success or failure — is audited (`admin_api.source.control`), and an upstream error is reported as `502`

## [0.5.11] — 2026-12-30

### Added

- **Admin API** (`/api/admin/v1/…`): JSON management endpoints for scripts and automation — backend sources (list / create / update / delete), catalog sync, and model aliases, without the browser UI. Auth **reuses your existing inference API keys**, but only keys whose owner is an active platform admin are accepted (normal user/team keys and orphaned keys get `403`). Every mutation is audited (`admin_api.*`); the API never returns control tokens. Served directly by the app — Traefik only routes `/v1` and `/s/` to the API nginx, so `/api/admin/…` never hits the inference auth hop.

## [0.5.10] — 2026-12-30

### Added

- **Optional start/stop control for backend sources**: each source can be given a start and/or stop HTTP endpoint (plus an optional Bearer token, stored encrypted). Admins then see Start/Stop buttons on the Services page; the gateway POSTs to the configured URL and a host-side controller does the actual start/stop. Every attempt — success or failure — is written to the audit log. Backup export/import carries the URLs (never the token).

What the gateway supports, and what your controller has to do:

- Opt-in per source: empty URLs mean no buttons; only `http://` / `https://` endpoints are accepted
- The gateway sends a plain HTTP **POST** with a 10 s hard timeout and does not follow redirects — answer quickly, and queue the real work on your side if it takes longer
- When a token is configured it is sent as `Authorization: Bearer <token>`; the token is encrypted at rest and never exported in backups
- Any 2xx answer counts as success; anything else is reported as a failed control call
- The controller runs on the target host and does the work itself (e.g. a small webhook script calling `systemctl start/stop` or `docker start/stop`) — a minimal example lives in the README under "Optional: source start/stop control"

## [0.5.9] — 2026-12-24

### Changed

- **Monthly report: denied and rate-limited are now separate numbers** (per key and in totals) instead of one combined "denied+rate-limited" count — denied means access configuration (e.g. service not granted), rate-limited means load (429); the two call for different actions
- **Monthly report energy switches units automatically**: watt-hours below 1 kWh render as Wh (`934.7 Wh`), at/above as kWh (`9.347 kWh`), via a shared display helper (`app/cost.py: format_energy`); stored values stay in Wh
- **UI energy displays switch units the same way**: dashboard/usage/me/keys/users/daily pages and the Pulse block now use the shared helpers (`energy_value` + `energy_unit` keep the KPI unit styling, `format_energy` for table cells); column headers say "Energy" instead of hard-coding "Wh"

## [0.5.8] — 2026-12-24

### Added

- **Public "What's new" page** (`/changelog`): renders the repo CHANGELOG.md for end users — linked from the login-page footer and the post-login sidebar, next to Imprint/Privacy/Cookies. The markdown is converted with a dependency-free, escape-first renderer (headings, lists, bold, safe links only)
- **Privacy disclosure for the monthly usage report**: when the opt-in flag is on, both the in-app Data & Privacy page and the public legal privacy policy (DE/EN) state that platform admins receive a monthly summary e-mail with per-key usage and cost aggregates

### Fixed

- **Profile form could not be submitted for email-only changes**: the password-strength script disabled the Save button whenever the (optional) new password was empty — clicking "Save changes" did nothing, silently. The button now stays enabled until a password is actually being typed, and only then validates (and always validates when the field is required, e.g. forced password change)
- **Monthly report "no admin email" message** now points to the Account page where the e-mail is set

## [0.5.7] — 2026-12-24

### Added

- **Opt-in monthly usage report e-mail**: a plain-text report (per key: ok/denied+rate-limited requests, tokens, watt-hours, frozen cost snapshots, top models — plus totals and the metered/estimated/unavailable mix) is sent to every platform admin with an email address. Scheduled for the 1st of each month around 06:00 UTC covering the previous calendar month, deduped via a YYYYMM marker so restarts never double-mail; the /smtp page gains an opt-in checkbox and a "Send report now" button (current month, month-to-date, never consumes the scheduled marker). Built on the existing UsageDaily pre-aggregates and SMTP config — no new schema beyond two AuthSettings columns

## [0.5.6] — 2026-12-22

### Fixed

- **Traefik: named-source paths (`/s/{name}/…`) now reach nginx** — the API router only matched `PathPrefix(/v1)`, so everything else fell through to the Host catch-all → straight to onprem-auth → FastAPI 404 (the app has no `/s` routes; named-source metering lives in nginx.conf). Router rule is now `(PathPrefix(/v1) || PathPrefix(/s))`; affects all kinds, found by the image-service live test
- **`GET /v1/usage` returned nginx 500** — no location existed for the self-service usage API, so the `/v1/` catch-all kind-mangled it to "chat" and proxied it to the chat backend. Added a direct location to the app route (which does its own key auth, like `/v1/models`)

## [0.5.5] — 2026-12-22

### Added

- **Image generation service** (kind `image`): `POST /v1/images/generations` — OpenAI-shaped, answers with `b64_json` — translates to a ComfyUI workflow backend (Qwen-Image-2.1-Turbo graph ships as `app/workflows/qwen_image_turbo.json`; slots: prompt, negative_prompt, size, seed). Works top-level (model routes to the image source) and named (`/s/{name}/v1/images/generations`). Sources without a model list (ComfyUI) get a catalog placeholder named after the source; health probes `/system_stats`. Metering reuses the deferred pattern: real duration + TDP-based Wh estimate (cost badge stays "estimated" without a sidecar), concurrency held for the whole generation, upstream errors map to 502, deadlocks/timeouts to 504

### Fixed

- **Month tables share one fixed column grid**: both stacked tables (top models / per key) use `table-layout: fixed` with a 40 % name column, so their columns line up exactly instead of drifting with content width (follow-up to 0.5.4)

## [0.5.4] — 2026-12-21

### Added

- **Context lengths on /help**: recommended model ids and aliases show the per-request context budget (`· N tok ctx`) plus a one-line hint, so clients configure their context window correctly instead of guessing

### Fixed

- **Month panel alignment**: the per-key table gains a Tokens column, so both month tables share one column grid and their columns line up vertically; Wh values get thousands separators like every other count
- **Stale JS after a release**: all static assets are requested with `?v={{ app_version }}`, so a deploy swaps browser-cached scripts/styles instead of leaving old handlers behind (e.g. a new button whose click handler never loads)

## [0.5.3] — 2026-12-21

### Added

- **Key access view**: an "Access" expand on every key row (/keys) shows what the key may actually call — sources, all callable models grouped by kind (with per-request context budget), aliases incl. resolved targets (fleet-follow "was" notes included), and a routing & limits block (tie-break with platform-default note, preferred source, soft-fill sampling, rpm/concurrency/daily/priority, model limits). The view renders the same primitives as `GET /v1/models`, so the UI cannot diverge from what clients resolve; deep-linkable via `/keys?access=N`, permission identical to key editing. /me gains a compact "Your access" panel (per key: sources + model/alias counts + details link)

## [0.5.2] — 2026-12-21

### Added

- **Usage by user** panel on Users & Access (admin): per-user rollup from the `usage_daily` pre-aggregates — requests (with deny/429 count), tokens in→out, optional Wh (metering gate) and cost equivalent (opt-in gate, frozen per-event snapshots — never repriced), token-budget usage with 85/95 % warn badges, and last key activity. 7d/30d range switch, drill-down links into Ops usage per owner, honest empty state, and an "Unattributed" row for ownerless or orphaned (deleted) key usage. Teams mode notes that team-owned keys stay unattributed

## [0.5.1] — 2026-12-19

### Added

- **Deactivate/activate services**: Sources gain a toggle next to Delete — a deactivated box is *parked, not deleted*: config, grants and catalog rows stay, but it leaves routing (`resolve_source_for_kind`/`default_source_for_kind`), fleet health + `source_down` alerts, catalog sync, capacity probing and `/v1/models` visibility. The services page marks parked boxes and offers Activate; the last active source cannot be deactivated (flash error). Backup export/import carries the flag (additive migration)
- **Chart hover tooltips**: hover any bar or point on the Overview / Usage / /me charts to see an info box — bar rows show the full (untruncated) label + value; the area chart has an invisible hover zone per data point; the daily traffic chart's tip reuses the exact-counts breakdown (ok / deny / 429). Lightweight vanilla `charttip.js`, theme-aware CSS, no dependencies

## [0.5.0] — 2026-12-19

### Added

- **Per-source TDP fallback** (0.4 PR 5): Services gain an optional `TDP W` field — when the sidecar has no samples, watt-hours are estimated from board power × real wall time and the cost badge reads "≈ estimated". Fallback ladder per source: sidecar samples → TDP estimate → `unavailable` (never a fabricated metered value). Also feeds the auth-time pool Wh guess
- **Per-model tok/s calibration** (0.4 PR 5): token-rate estimates prefer the model's own observed average over the fleet-wide blend, so long-prompt and short-generation calls of different models no longer skew each other
- **Setup checklist on the ops dashboard** (0.4 PR 6): the existing `setup_status()` steps (sources / models / key / grants) render as a "Finish setup" panel whenever steps are still open — the checklist survives the wizard instead of vanishing with it
- **User month dashboard on /me** (0.4 PR 6): calendar-month cards (requests, tokens in/out, energy, cost equivalent) with ▲/▼ deltas vs. the previous month, top-models table with energy/cost columns, per-key breakdown, and remaining token budget — all built cheaply from the `usage_daily` pre-aggregates (`stats.month_summary`), cost gated behind the same opt-in as everywhere else
- **Honest empty states** (0.4 PR 6): "No traffic yet" panel on the ops dashboard and "No requests this month yet" on /me — next steps instead of blank charts
- **Quota warn thresholds 50/80/100** (0.4 PR 7): Settings → Alerts gains a comma-separated threshold list — a warning fires when the highest crossed threshold changes (webhook cooldown unchanged). Existing installs keep their legacy single `quota_warn_pct` until a list is saved (additive migration, empty list = legacy behavior)
- **Per-user quota email notices** (0.4 PR 7): opt-in checkbox on the Overview (/me) Notifications panel — when SMTP is configured and the user has an email, crossing a threshold sends a mail (cooldown per key + threshold, sent off the request path). Admin keys without owner stay webhook-only

## [0.4.0] — 2026-12-19

### Added

- Settings → **Usage & cost**: opt-in cost equivalents — currency (EUR/USD/CHF) + electricity price per kWh (default 0.30). Tariff changes bump `pricing_version` and only affect new usage events; recorded history keeps its snapshotted price. Single formula source: `app/cost.py` (cost display surfaces follow in later 0.4.x PRs)
- **Cost snapshot on usage events**: `UsageEvent` now stores `cost_price_per_kwh`, `cost_eur`, and `cost_status` (`metered`/`estimated`/`unavailable`), frozen when metering finalizes; `usage_daily` accumulates `cost_eur`. Later tariff changes never reprice history (display surfaces follow in PR 3)
- **Cost display surfaces** (opt-in via Settings → Usage & cost): cost columns + period KPI card on `/usage` (events, today aggregates), `/usage/daily`, `/keys` (Cost · 7d), and `/ops/usage` — with confidence badges (`≈` for estimates, `—` without metering data) and "estimate, not billing" notes
- **Admin cost rollups + exports**: Cost columns on Energy-by-owner / Energy-by-key, new "Cost by source" attribution table (`/ops/usage`), `cost_eur`+`cost_status` columns in the usage CSV export, and a full-fidelity JSON export (`/usage/export.json`, `/ops/usage/export.json`)
- **Self-service usage API**: `GET /v1/usage?days=N` with your own API key (`X-Api-Key` or `Bearer`) — totals (requests, tokens, watt-hours, cost equivalent), per-day and per-model breakdown, metering mix. Scoped to the calling key; cost values are frozen per-event snapshots (transparency estimate, not billing)
- **Cost cards on Overview / Me**: "Cost equivalent · 24h" and "Cost equivalent · 7d" KPI cards in the pulse strip (opt-in via Settings → Usage & cost)

### Fixed

- Expired API keys / password-reset tokens no longer raise `TypeError` (naive datetime from SQLite vs. aware `utcnow()`) — expired keys now correctly return `401 expired_api_key` on `/v1/auth/check`, `/v1/models`, and `/v1/usage` instead of a 500

## [0.3.3] — 2026-12-09

### Changed

- Settings → Routing: `auto` / `auto-quality` / `auto-long` are catalog dropdowns (enabled chat models) instead of free text

## [0.3.2] — 2026-12-09

### Added

- Settings → Routing: **Unknown chat model → auto** (opt-in). Typos / cloud ids rewrite to the configured `auto` target instead of `404 unknown_model`; grant denials (`403`) unchanged. Help page notes when enabled.

## [0.3.1] — 2026-12-09

### Fixed

- Deleting a source now cascades: user/team/key grants, model allowlists/limits, catalog rows for that name, and preferred-source pins on aliases/teams/keys; default grant template is scrubbed
- Startup purges orphan grants for already-deleted sources (e.g. leftover `chat`/`coder` chips on Users)
- Delete confirm on Sources / Setup names affected grant owners

## [0.3.0] — 2026-12-09

### Added

- **Backup / Export** — Settings → Backup: JSON export/import of sources, aliases, grants, auth routing, catalog admin meta, SMTP non-secrets (dry-run + replace/skip); no API keys or passwords
- **Metrics** — `GET /metrics` Prometheus text (requests, latency, tokens)
- **Alerts** — operator webhook options for thermal pause, source down, admission busy (plus existing quota/rate-limit)
- **Ops usage** — top consumers (keys/models) rollup for the selected range
- **Onboarding** — key-create client snippets (curl / Cursor / Claude Code), `/help` page, invite mail links to Help
- Roadmap: [docs/ROADMAP.md](docs/ROADMAP.md)

## [0.2.0] — 2026-12-09

### Added

- Anthropic Messages client dialect: `POST /v1/messages` (Claude Code compatible — mid-conversation `role: system`, tools, vision, stream; Anthropic-only fields like `thinking` dropped for local upstreams)
- Anthropic SSE `ping` keepalive during upstream silence (thinking/prefill) so Claude Code does not idle-retry
- Fleet alias follow (`fleet_alias_follow`, default on): retarget `auto*` / custom aliases when the configured model leaves the catalog; resolve-time fallback + persist on catalog sync; Settings → Routing checkbox
- `GET /v1/models`: `resolved_model` and catalog `context_length` (and related fields) for `auto*` / aliases

## [0.1.0] — 2026-08-20

First tagged release. Early production: API and UI are usable; contracts may still change in 0.x.

### Added

- OpenAI-compatible gateway (`/v1/*`) with API keys, grants, and model catalog
- Web UI for users, keys, usage, services, models, settings, SMTP, legal pages
- Optional teams mode, thermal/temp guard, Traefik compose example
- Admin user create with optional username; email login when username is pending
- Welcome mail flow and key creation for granted users

### Fixed

- Owner/user labels show email when username is still `pending-*`
- Large JSON body model extraction for clients that send big chat payloads

[0.5.22]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.22
[0.5.21]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.21
[0.5.20]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.20
[0.5.19]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.19
[0.5.18]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.18
[0.5.17]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.17
[0.5.16]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.16
[0.5.15]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.15
[0.5.14]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.14
[0.5.13]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.13
[0.5.12]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.12
[0.5.11]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.11
[0.5.10]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.10
[0.5.9]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.9
[0.5.8]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.8
[0.5.7]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.7
[0.5.6]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.6
[0.5.5]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.5
[0.5.4]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.4
[0.5.3]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.3
[0.5.2]: https://github.com/fr4iser90/OnPrem-AI-Gateway/releases/tag/v0.5.2
[0.5.1]: https://github.com/fr4iser90/LocalAI-GateWay/releases/tag/v0.5.1
[0.5.0]: https://github.com/fr4iser90/LocalAI-GateWay/releases/tag/v0.5.0
[0.4.0]: https://github.com/fr4iser90/LocalAI-GateWay/releases/tag/v0.4.0
[0.3.3]: https://github.com/fr4iser90/LocalAI-GateWay/releases/tag/v0.3.3
[0.3.2]: https://github.com/fr4iser90/LocalAI-GateWay/releases/tag/v0.3.2
[0.3.1]: https://github.com/fr4iser90/LocalAI-GateWay/releases/tag/v0.3.1
[0.3.0]: https://github.com/fr4iser90/LocalAI-GateWay/releases/tag/v0.3.0
[0.2.0]: https://github.com/fr4iser90/LocalAI-GateWay/releases/tag/v0.2.0
[0.1.0]: https://github.com/fr4iser90/LocalAI-GateWay/releases/tag/v0.1.0
