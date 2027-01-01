# UI Page Audit — measured layout & scroll inventory

Date: 2027-01-01 · audited version: v0.5.21 · method: measured, not estimated.

Headless Chromium (1280×900 desktop, plus 390×844 mobile overflow check) against a
locally booted instance with a seeded world: 6 sources (1 parked), 7 catalog models
(with notes), alias `med`, 3 users, 1 team, 4 keys, 14 days of usage history,
audit entries, cost display enabled. Scripts: `.qwen/tmp/ui_page_audit*.py` (scratch).
Raw data: `artifacts/ui-audit/audit.json`, `audit2.json`, `audit_table.md`.
48 full-page screenshots: `artifacts/ui-audit/shots/<page>.png`.

## Scroll model (measured from style.css)

The app shell never scrolls the document: `body:has(.layout)` and `.layout` are
`height: 100dvh; overflow: hidden`. Three scroll owners exist:

| Mode | Scroll owner | Pages |
|---|---|---|
| Browse | `.content` (`overflow-y: auto`) | everything except below |
| Task (`content--fill`) | inner panel (`.wizard-grow` / `task-form-scroll`) | `/account`, `/privacy`, `/keys/new`, `/teams/new`, `/teams/{id}`, `/setup/*` |
| Auth (no shell) | the document | `/login`, `/forgot`, `/reset`, `/register`, `/legal/*` signed out |

"Height" in the table below is therefore the *effective* scroll length:
`.content.scrollHeight` (browse), panel scroller (task), `document.scrollHeight` (auth).
"Screens" = height ÷ ~850 px visible area.

## Master table

| Page | Path | Mode | Height | Screens | Tables | Forms | Inputs |
|---|---|---|---|---|---|---|---|
| changelog | `/changelog` | browse | 13,893 px | ~16.3 | 0 | 1 | 0 |
| ops-usage | `/ops/usage` | browse | 9,575 px | ~11.3 | 7 (max 84 rows) | 2 | 6 |
| services | `/services` | browse | 3,938 px | ~4.6 | 2 | 20 | 78 |
| help (admin) | `/help` | browse | 3,404 px | ~4.0 | 0 | 1 | 0 |
| models | `/models` | browse | 2,582 px | ~3.0 | 4 | 5 | 45 |
| usage (user view, judy) | `/usage` | browse | 2,561 px | ~3.0 | 4 | 2 | 5 |
| usage | `/usage` | browse | 2,212 px | ~2.6 | 4 | 2 | 5 |
| settings-system | `/settings/system` | browse | 1,956 px | ~2.3 | 4 | 2 | 4 |
| dashboard | `/` | browse | 1,822 px | ~2.1 | 1 | 1 | 0 |
| settings-access | `/settings/access` | browse | 1,669 px | ~2.0 | 0 | 3 | 20 |
| settings-routing | `/settings/routing` | browse | 1,528 px | ~1.8 | 0 | 2 | 15 |
| ops-usage-daily | `/ops/usage/daily` | browse | 1,482 px | ~1.7 | 1 | 2 | 5 |
| keys (edit expand open) | `/keys` → `/keys?edit=1` | browse | 1,408 px | ~1.7 | 1 | 4 | 25 |
| me / overview | `/me` | browse | 1,275 px | ~1.5 | 3 | 1 | 0 |
| legal-privacy (signed out) | `/legal/privacy` | auth | 1,303 px | ~1.5 | 0 | 0 | 2 |
| smtp | `/smtp` | browse | 1,112 px | ~1.3 | 0 | 4 | 13 |
| help (user view, judy) | `/help` | browse | 1,050 px | ~1.2 | 0 | 1 | 0 |
| users | `/users` | browse | 987 px | ~1.2 | 2 | 14 | 38 |
| login / forgot / reset | `/login` … | auth | 966 px | ~1.1 | 0 | 1 | 2–4 |
| legal-imprint / legal-cookies | `/legal/*` | auth | 966 px | ~1.1 | 0 | 0 | 2 |
| keys | `/keys` | browse | 900 px | ~1.1 | 1 | 3 | 0 |
| usage-daily | `/usage/daily` | browse | 900 px | ~1.1 | 1 | 2 | 4 |
| teams | `/teams` | browse | 900 px | ~1.1 | 1 | 2 | 0 |
| settings-usage / -limits / -privacy / -backup | `/settings/*` | browse | 900 px | ~1.1 | 0 | 2 | 2–3 |
| audit | `/audit` | browse | 900 px | ~1.1 | 1 | 1 | 0 |
| alerts | `/alerts` | browse | 900 px | ~1.1 | 0 | 3 | 10 |
| key-access (direct URL) | `/keys/{id}/access` | — | unstyled fragment | — | 6 | 0 | 0 |
| account / privacy | `/account`, `/privacy` | task | panel-fit | ≤1 | 0–1 | 2 | 2–5 |
| keys/new | `/keys/new` | task | panel-fit | ≤1 | 0 | 1 | ~25 |
| teams/new, teams/{id} | `/teams/new`, `/teams/{id}` | task | 572 px panel | ~0.7 | 0 | 2 | 31 |
| setup wizard (step 1) | `/setup` → `/setup/sources` | task | panel-fit | ~1.1 | 0 | 2 | 4 |

Note on "900 px": with the small seed world these pages fit the first viewport;
on a production install (more sources/users/models) they grow — the ranking is
relative, not absolute.

## Findings

1. **Two pages dominate the "long page" impression.** `/changelog` (13.9k px,
   ~16 screens) renders the entire CHANGELOG; `/ops/usage` (9.6k px, ~11 screens,
   7 tables, one with 84 rows) is the heaviest workbench. Everything else is
   ≤ 4.6 screens.
2. **`/changelog` is the only page with horizontal overflow at 390 px** (mobile
   check over the 28 main pages). Long unbroken strings / wide blocks need
   wrapping.
3. **`/keys/{id}/access` renders bare when opened directly** — no app shell, no
   stylesheet (it is an embedded fragment; the real UI is the access expand on
   `/keys`). Direct navigation shows unstyled HTML.
4. **Tall browse pages leak document scroll (`/models`, `/services`).** On
   `/models` (dense seed) `window.scrollY` reaches ~4.3k after
   `scrollTo(0, 99999)`; `/services` shows the same inflation (~3.2k). The fixed
   shell can be scrolled out of view into grey dead space, on top of the
   intended `.content` scroll — two competing scroll regions. `/me` and `/help`
   stay pinned at 900 px, so the trigger correlates with catalog size / the
   giant save form, not with viewport height. Cause not root-caused;
   reproducible in headless Chromium 1280×900.
5. **Teams are gated behind `AuthSettings.teams_enabled` (default off).** With the
   flag off, `/teams*` renders *Forbidden* even for admins and the nav hides the
   entry. (Check the live install's flag when designing anything team-related.)
6. **No standalone grant page exists.** The grant editor lives inline on `/users`
   (`/users/{id}/grant/partial` + `_user_grant_form.html`). The LAYOUT.md entry
   "`/users/{id}/grant`" (Mode B) is stale.
7. **`/keys/{id}` is not a page** — it redirects to `/keys?edit=1` (inline edit
   expand, 1.7 screens with the editor open). Consistent with LAYOUT.md.
8. **Help filtering works as designed:** admin sees 3.4k px (all capabilities),
   a restricted user 1.05k px. The admin variant is the 4th longest page.
9. **The wizard is state-gated:** on a fresh DB every `/setup/*` URL redirects to
   step 1 (`/setup/sources`, task mode, compact). Steps 2+ can only be measured
   after completing the previous step; their shell is identical (wizard-progress +
   panel--fill + sticky actions).
10. **The sidebar scrolls on its own** (`.nav` overflow-y auto, ~655–692 px owner).
    With 5 nav groups on short viewports the nav itself becomes scrollable — fine,
    but relevant for any nav redesign.
11. **Auth pages are consistent:** centered card, ~1.1 screens (legal-privacy
    1.5). `/register` renders a notice without a form when registration is
    disabled (state-dependent, not a bug).
12. **Mode adherence is good:** all task pages use `content--fill` + panel scroller;
    all browse pages scroll `.content`; no page mixes document scroll with an
    inner scroll owner unintentionally (CI guard `test_web_layout_convention.py`
    enforces this).

## Models page deep-dive (dense seed, 2027-01-01)

Re-measured with a production-like seed (`.qwen/tmp/audit_catalog.py`):
8 sources (1 parked), 29 catalog rows — chat 18 active rows + 2 sync-disabled,
embed 3, stt 2, tts 2, image 2 (rendered under kind "other"), extractor 2 —
VL pairs enabled, observed-7d traffic on 3 models, 3 public aliases.
Raw data: `artifacts/ui-audit/models_audit.json`; full-page shot:
`shots/models-dense-full.png`.

**Measured: 5,945 px of scrollable content ≈ 7 screens** (1280×900), 28 table
rows, 145 inputs in the tables.

| Section | Height | Share |
|---|---|---|
| chat (18 rows + 2 stale) | 2,513 px | 42 % |
| embed | 552 px | 9 % |
| extractor / stt / tts | 423 px each | 21 % |
| other (image) | 406 px | 7 % |
| Public aliases (3 cards + add form) | 512 px | 9 % |
| overhead (2 details panels + toolbar + Save) | ~230 px | 4 % |

**Row height is the story:** average 148 px per row (min 129, max 244).
Two factors:

1. **The Sampling textarea is 110 px per row** — 75 % of every row's height,
   for a JSON blob most rows leave empty.
2. **Long model ids wrap in the narrow MODEL column** — e.g.
   `Nemotron-3-Nano-30B-A3B-Q4_K_M` wraps to 5 lines (max row 244 px).

Production has 23 rows / 34 models in chat alone → the chat section is ~5k px
there; the page matches the "viel zu lang" impression.

**Levers, by measured impact:**

- Collapse Sampling into a per-row expand (or a column button): row ≈ 50–60 px
  → chat ≈ 1.1k px, whole page ≈ 2.8k px (−53 %).
- Kind tabs with counts (client-side show/hide — the whole catalog is **one**
  `POST /models/save` form, so server-side tabs would need a form
  restructure; deep-link via `?kind=chat`): per-tab view ≤ 1–2 screens.
- Hide-parked/deactivated toggle: removes the greyed noise rows (the existing
  text filter + tag chips stay).
- Wider MODEL column (ellipsis + `title` tooltip instead of wrap): max row
  244 → ~130 px.

## Caveats

- Mobile check covered the 28 main admin pages only (teams/wizard/auth not
  mobile-checked).
- Seed density is smaller than the live install; pages that fit one screen here
  may be longer in production (especially `/users`, `/services`, `/keys`).
- Screenshots are dark theme; light theme not captured.
- `/ops/usage` table row count depends on seed volume (84 rows = 14 days × keys × models).