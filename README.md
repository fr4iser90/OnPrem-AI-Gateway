# OnPrem AI Gateway

**Version:** [0.5.22](CHANGELOG.md) · early production (`0.x` — APIs and UX may still change)

One front door for your **local** AI servers: chat, embeddings, image generation, speech-to-text, and text-to-speech — with login, API keys, access grants, and usage tracking.

You keep the models on your LAN. Clients (VS Code extensions, scripts, apps, friends) talk to **one OpenAI-compatible base URL** with an API key. The gateway checks who may call what, then proxies to the right backend.

```
Your laptop / app  ──►  OnPrem AI Gateway  ──►  llama.cpp / Ollama / Whisper / Piper / …
                         (login + API keys)         (on your machines)
```

<p align="center">
  <img src="docs/screenshots/login.png" alt="Sign-in screen" width="720">
</p>

<p align="center">
  <img src="docs/screenshots/dashboard.png" alt="Ops overview with fleet health" width="720">
</p>

| API keys | Backends |
|:---:|:---:|
| <img src="docs/screenshots/keys.png" alt="API Keys list" width="420"> | <img src="docs/screenshots/services.png" alt="Services and live status" width="420"> |

---

## Who is this for?

| You… | Then this fits |
|------|----------------|
| Run AI on a home server, gaming PC, or small lab | Yes — expose models safely without giving everyone SSH |
| Want friends/family/colleagues to use *your* models with their own keys | Yes — create users, grant sources/models, hand out keys |
| Need OpenAI-shaped APIs (`/v1/chat/completions`, …) for existing tools | Yes — point `baseURL` at the gateway |
| Want a public SaaS model marketplace | No — this is **on-prem / self-hosted** |
| Expect zero ops (hosted cloud only) | No — you run Docker + your backends |

**Roles in short**

- **Platform admin** — backends, users, grants, settings, SMTP, catalog  
- **User** — own API keys, usage, profile (only what you granted them)

---

## What it does

- **Single API base** — e.g. `https://ai.example.com/v1` (or `http://localhost:9081/v1` locally)
- **API keys** — create in the web UI; secret shown **once**; use `X-Api-Key` or `Authorization: Bearer …`
- **Access control** — admin grants users sources and models; keys can only use that grant
- **Model catalog** — sync from backends, enable/disable models, notes show up in `/v1/models`; the catalog page scopes rows into per-kind tabs (plus an Aliases tab), collapses the sampling JSON per row, and can hide parked-source rows
- **Routing by `model`** — request says which model; gateway picks the matching enabled source (no silent dump onto another box)
- **Chat · embed · STT · TTS** — path selects the kind of service; backends stay on your network
- **Optional teams**, rate/concurrency limits, daily quotas, usage views
- **Self-service usage API** — `GET /v1/usage` with your own API key: watt-hours + cost equivalents per period (cost display is opt-in)
- **Optional GPU thermal guard** — pause traffic when a source host runs too hot (sidecar)
- **Welcome mail / invites** — optional SMTP for new users (keys still shared out of band — copy once)

---

## How it works

Two containers (Compose):

1. **`onprem-auth`** — web UI + auth + catalog + “may this key call this model?”  
2. **`onprem-api`** — nginx front for `/v1/…`; asks auth, then proxies to `host:port` backends

```
Browser  →  Web UI (login cookie)     →  manage keys, users, services
Client   →  /v1/... + API key         →  check grant → upstream AI server
```

You register **sources** in the UI (or seed them once via `.env` on an empty DB): kind (`chat` / `embed` / `stt` / `tts`) + address. Clients always speak OpenAI-style `/v1`; each source can use a dialect suited to the backend.

**Typical admin path**

1. Start gateway → log in as bootstrap admin  
2. Add services (backends) → sync models → enable what you want  
3. Create a user → set their grant (which sources/models)  
4. Create an API key for them → send them base URL + key (WhatsApp / password manager; not in welcome mail by default)

**Typical end-user path**

1. Log in → change password if asked  
2. Open **API Keys** (or use the key admin created) — copy the snippets once  
3. Open **Help** for base URL, `auto`, and copyable per-service examples (chat, Anthropic, embeddings, image, STT, TTS, extract) — each with comments you can paste into a client or an LLM; a Claude Code setup snippet is included, and everything the page shows is filtered to what your account may actually call  
4. In the client: base URL = gateway `/v1`, header = API key, model = `auto` when possible  

---

## Backup / restore

Settings → **Backup** (admin): download JSON (sources, aliases, grants, routing settings, catalog admin meta — **no** API keys or passwords). After a fresh install:

1. Bring the gateway up and create the same user accounts (or restore the SQLite volume)  
2. Settings → Backup → Import (dry-run first)  
3. Sync catalog from Models if upstreams changed  

Prometheus metrics: `GET /metrics` on the auth/API process (scrape on your LAN). Operator alerts: Settings → Alerts (thermal, source down, optional admission).

---

## Quick start (local, no reverse proxy)

**Requirements:** Docker + Compose, and at least one AI backend reachable from the gateway host.

```bash
cp .env.example .env
# Set SESSION_SECRET, ADMIN_BOOTSTRAP_PASSWORD, DOMAIN
# Optional first-boot seeds: CHAT_SOURCE=192.168.x.x:11535  (etc.)

docker compose up -d --build
```

| What | URL |
|------|-----|
| Web UI | http://localhost:9080 |
| API base | http://localhost:9081/v1 |

Log in with `ADMIN_BOOTSTRAP_USER` / `ADMIN_BOOTSTRAP_PASSWORD` from `.env`, finish setup, create a key, then:

```bash
curl -s -H "X-Api-Key: YOUR_KEY" http://localhost:9081/v1/models
```

Example chat (shape depends on your models):

```bash
curl -s http://localhost:9081/v1/chat/completions \
  -H "X-Api-Key: YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"YOUR_MODEL_ID","messages":[{"role":"user","content":"Hello"}]}'
```

Anthropic Messages (`POST /v1/messages`) uses the same key and models; the gateway translates to OpenAI upstream:

```bash
curl -s http://localhost:9081/v1/messages \
  -H "X-Api-Key: YOUR_KEY" \
  -H "anthropic-version: 2023-06-01" \
  -H "Content-Type: application/json" \
  -d '{"model":"YOUR_MODEL_ID","max_tokens":256,"messages":[{"role":"user","content":"Hello"}]}'
```

In OpenAI-compatible apps (Continue, OpenCode, custom SDKs, …):

- **Base URL:** `http://localhost:9081/v1` (or your public `https://…/v1`)  
- **API key:** the key from the UI  

Anthropic / Claude Code: `ANTHROPIC_BASE_URL` → gateway host, key as `x-api-key`,
`POST /v1/messages` (system top-level **or** in `messages`, tools, vision, stream).
Anthropic-only fields (`thinking`, `cache_control`, …) are dropped for local upstreams.

---

## Deploy behind Traefik (optional)

If you already run Traefik on Docker network `proxy`:

```bash
# In .env: PUBLIC_HOST=ai.example.com  PUBLIC_SUBDOMAIN=ai  DOMAIN=example.com
docker compose -f compose.traefik.yaml up -d --build
```

- Web UI: `https://ai.example.com/`  
- API: `https://ai.example.com/v1/...`  

Same product; only how you reach it changes. See `.env.example` for cookie/HTTPS notes (`PUBLIC_HOST` / `SESSION_COOKIE_SECURE`).

---

## API paths (what clients call)

| Path | Purpose |
|------|---------|
| `GET /v1/models` | Chat (+ embed + extractor) this key may see. STT/TTS use `/v1/audio/*` (not listed by default; `?kinds=all` opt-in) |
| `GET /v1/help` | Capability help for this key: endpoints, args, models, aliases, runnable examples — per-key filtered JSON for agents |
| `/v1/chat/completions` (and related chat paths) | Chat — routed by `model` |
| `/v1/messages` | Anthropic Messages dialect (translated to chat completions upstream) |
| `/v1/embeddings` | Embeddings — routed by `model` |
| `/v1/extract` | Schema extract (Knowledge-Build) — chat-completions upstream, own source pool |
| `/v1/audio/transcriptions` | Speech → text (STT) |
| `/v1/audio/speech` | Text → speech (TTS) |
| `/s/{name}/v1/…` | Optional: pin a named source; same catalog rules |

Unknown, disabled, or missing `model` → clear error (`unknown_model` / `missing_model`), not a random other server.

Aliases such as **`auto`**, **`auto-quality`**, **`auto-long`** can be configured under **Settings → Routing**.

### Capability help for agents

`GET /v1/help` returns a JSON document scoped to the calling key — one entry per capability it can actually use (`chat`, `anthropic`, `embed`, `extractor`, `stt`, `tts`, `image`), each with `endpoint`, per-field `args` (including constraints like the image `size` bounds or the TTS voice-id rule), the visible `models` / `aliases`, and a runnable `curl` `example` with a `YOUR_KEY` placeholder. Agents can self-configure from it; it applies the same visibility rules as `GET /v1/models`, so it never advertises more than the key may call, and it never echoes the real key. When an admin has filled in a model's catalog note, the capability also lists it under `descriptions` — placeholder ids like `image` or `stt` (sources without a model list) then say what really runs behind them.

```bash
curl -s https://YOUR_HOST/v1/help -H "X-Api-Key: YOUR_KEY"
```

Health / version: `GET /healthz` → `{"status":"ok","version":"0.5.22"}`. Metrics: `GET /metrics`.

---

## Configuration: `.env` vs web UI

| Set in `.env` | Manage in the web UI |
|---------------|----------------------|
| `DOMAIN`, `SESSION_SECRET`, bootstrap admin | API keys, users, grants |
| `PUBLIC_HOST` / ports / Traefik labels | Services (sources), model catalog |
| Optional `CHAT_SOURCE` … on **empty** DB only | SMTP, teams, operator/Impressum if env empty |
| Thermal sidecar thresholds | Limits on keys / grants |

Do not commit `.env`. After the first source exists, env seed vars are ignored — use **Services** in the UI.

---

## Optional: thermal / power sidecar

On the **GPU / source host**, you can run `services/source-sidecar/` so the gateway can read temperature/power and refuse traffic when too hot (`TEMP_MAX_C`, fail-open/closed in `.env`). Useful for a gaming PC that also serves models.

---

## Optional: source start/stop control

Each source can be given a start and/or stop HTTP endpoint in **Services** (platform admin only). When configured, Start/Stop buttons appear next to the source; pressing one makes the gateway `POST` to that URL. A small controller on the target host does the actual work — e.g. `systemctl start/stop`, `docker start/stop`, or any script you like.

What the gateway sends and checks:

- `POST` to the configured `http://` / `https://` URL, 10 s hard timeout, redirects are **not** followed
- Optional `Authorization: Bearer <token>` header when a token is set in the source editor (stored encrypted at rest, never exported in backups; blank keeps the current token)
- Any `2xx` answer counts as success; anything else is reported as a failed control call
- Every attempt — success or failure — is written to the audit log (`source.control`)

Minimal controller example (Python, stdlib only) — run it on the host that serves the model:

```python
#!/usr/bin/env python3
"""source-control.py — start/stop a systemd unit on request."""
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer

UNIT = "llama-server.service"  # the unit to start/stop
TOKEN = "change-me"            # must match the Ctrl token in the gateway; "" = no check
PORT = 8123


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        path = self.path.rstrip("/")
        if path not in ("/start", "/stop"):
            self.send_error(404)
            return
        if TOKEN and self.headers.get("Authorization") != f"Bearer {TOKEN}":
            self.send_error(403)
            return
        action = "start" if path == "/start" else "stop"
        subprocess.run(["systemctl", action, UNIT], check=True)
        self.send_response(200)
        self.end_headers()

    def log_message(self, fmt, *args):
        pass


HTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
```

Then enter `http://<host>:8123/start` and `http://<host>:8123/stop` as the Start/Stop URLs in the source editor. Keep the controller LAN-only or put it behind your own auth — anyone who can reach it can stop the service.

---

## Admin API (optional)

A JSON management surface at `/api/admin/v1/…` for scripts and automation — manage backend sources, trigger a catalog sync, manage model aliases, set **access grants** (users / teams / keys), and **start/stop sources** without the browser UI.

**Auth:** it reuses your existing inference API keys — but only keys whose *owner is an active platform admin* are accepted. Normal user/team keys, orphaned keys, and disabled/expired keys are rejected (`403` / `401`). Send the key as `Authorization: Bearer <key>` or `x-api-key: <key>`. Every mutation is written to the audit log; a source's `control_token` is never returned by the API.

**Kill switch:** Settings → Access → *Enable Admin API*. When off, every route below answers `403` before the key check — for installs that never use the API. Fresh installs start with it **off** (opt-in); upgrading an existing install keeps it **on**, so established automation never breaks across a version.

| Method & path | What it does |
| --- | --- |
| `GET  /api/admin/v1/ping` | Auth check — returns the admin username |
| `GET  /api/admin/v1/sources` | List all sources |
| `POST /api/admin/v1/sources` | Create a source (`name`, `kind`, `address`, …) |
| `PATCH /api/admin/v1/sources/{id}` | Update fields (address, control URLs/token, `disabled`, …) |
| `DELETE /api/admin/v1/sources/{id}` | Delete a source |
| `POST /api/admin/v1/catalog/sync` | Trigger a catalog sync |
| `PATCH /api/admin/v1/catalog/models` | Set a catalog model's note — body `{"source_name", "model_id", "short_note"}` (`""` clears). Notes surface as `description` in `/v1/models` and `descriptions` in `/v1/help` — keep them model-centric: every key holder can read them |
| `GET  /api/admin/v1/aliases` | List all model aliases |
| `POST /api/admin/v1/aliases` | Create an alias (`alias_id`, `target_model_id`, …) |
| `PATCH /api/admin/v1/aliases/{alias_id}` | Update / rename an alias |
| `DELETE /api/admin/v1/aliases/{alias_id}` | Delete an alias |
| `GET  /api/admin/v1/users` | List users (id, username, admin flag, granted services) |
| `POST /api/admin/v1/users` | Create a user — `email` + `password` (≥ 8 chars) required, optional `username` (pending handle until first login), `is_platform_admin`, `send_welcome_email` (reuses the SMTP welcome flow; validated before anything is created) |
| `PATCH /api/admin/v1/users/{id}` | Activate / deactivate — body `{"is_active": …}`; deactivation instead of deletion, self-deactivation rejected |
| `GET  /api/admin/v1/teams` | List teams (id, name, granted services) |
| `GET  /api/admin/v1/keys` | List API keys (id, label, owner, team, granted services) |
| `GET  /api/admin/v1/users/{id}/grants` | Read a user's service grants + model allowlist |
| `PUT  /api/admin/v1/users/{id}/grants` | Replace a user's `services` + `models` |
| `GET  /api/admin/v1/teams/{id}/grants` | Read a team's grants |
| `PUT  /api/admin/v1/teams/{id}/grants` | Replace a team's `services` + `models` |
| `GET  /api/admin/v1/keys/{id}/grants` | Read a key's grants |
| `PUT  /api/admin/v1/keys/{id}/grants` | Replace a key's `services` + `models` (clamped to the owner's ceiling) |
| `POST /api/admin/v1/sources/{id}/control` | Start/stop a source — body `{"action": "start"}` or `{"action": "stop"}` |

Example — add a source, then sync so its models become callable:

```bash
KEY="gw_your-admin-key"
BASE="https://your-gateway.example/api/admin/v1"

curl -sS -X POST "$BASE/sources" -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"name":"my-box","kind":"chat","address":"192.168.1.50:8080"}'

curl -sS -X POST "$BASE/catalog/sync" -H "Authorization: Bearer $KEY"
```

Example — grant a freshly synced source to a user's key (find the target id first; key grants are clamped to the owner's access):

```bash
curl -sS "$BASE/users" -H "Authorization: Bearer $KEY"
curl -sS "$BASE/keys"  -H "Authorization: Bearer $KEY"

curl -sS -X PUT "$BASE/keys/7/grants" -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"services": ["chat", "my-box"], "models": []}'
```

A `PUT` replaces the whole grant set. Empty `models` = every enabled model of the granted services; empty `services` on a key inherits the owner's full access (the UI's "none checked = all from grant"). The same `GET`/`PUT …/{id}/grants` pair exists for `/users/{id}` and `/teams/{id}`.

Example — create a user via the API, then grant sources to it (the full automation chain):

```bash
curl -sS -X POST "$BASE/users" -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"email":"friend@example.com","password":"temp-secret-1","username":"friend"}'

curl -sS -X PUT "$BASE/users/9/grants" -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"services": ["chat"], "models": []}'
```

Password reset and hard delete stay UI-only on purpose; `PATCH /users/{id}` with `{"is_active": false}` deactivates instead — a deactivated user cannot log in and their keys lose admin-API access (deactivating your own account is rejected).

Example — start/stop a source that has start/stop URLs configured (see "Optional: source start/stop control" above):

```bash
curl -sS -X POST "$BASE/sources/3/control" -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" -d '{"action": "start"}'
# → {"ok": true, "source": "my-box", "action": "start", "status": 200}
```

Routes are served directly by the app: Traefik only sends `/v1` and `/s/` to the API nginx, so `/api/admin/…` never hits the inference auth hop.

---

## Project layout

```
app/                      # FastAPI: web UI + API auth + data
services/source-sidecar/  # optional power/thermal helper on source hosts
compose.yaml              # local ports 9080 / 9081
compose.traefik.yaml      # Traefik example
docs/                     # architecture & layout notes
tests/                    # pytest
```

Deeper design notes: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · UI conventions: [docs/LAYOUT.md](docs/LAYOUT.md) · history: [CHANGELOG.md](CHANGELOG.md)

---

## Tests

```bash
pip install -r requirements-dev.txt
pytest -q -m "not integration and not e2e"   # default / CI — no LAN / no browser

# Optional: hit real backends from .env (never commit .env)
INTEGRATION=1 pytest -m integration -q

# Optional: Playwright UI smoke (Backup / Help / Alerts / key snippets)
playwright install chromium
E2E=1 pytest -m e2e -q
# Screenshots: artifacts/ui-smoke/  (see docs/UI_TEST_SMOKE.md)
```

### Git hooks (optional, per clone)

New HTML under `app/web/templates/` must be listed in `PAGE_KIND` (`tests/test_design_contract.py`) or CI fails. Catch that before push:

```bash
./scripts/install-git-hooks.sh   # sets core.hooksPath=.githooks
```

The pre-commit hook runs `pytest tests/test_design_contract.py` when templates, static UI assets, app Python, or the contract file are staged.

---

## License

See [LICENSE](LICENSE).

---

**Bottom line:** OnPrem AI Gateway turns your home/lab AI boxes into a shared, keyed, OpenAI-compatible service — without putting the models in someone else’s cloud.
