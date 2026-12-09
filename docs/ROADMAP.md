# Roadmap

Target audience: ~8 users (operator + colleagues + friends) on a homelab / small fleet.

## [0.3.3] — shipped 2026-12-09

`auto*` slots are catalog dropdowns. See [CHANGELOG.md](../CHANGELOG.md).

## [0.3.2] — shipped 2026-12-09

Opt-in unknown chat model → `auto` fallback (Settings → Routing). See [CHANGELOG.md](../CHANGELOG.md).

## [0.3.1] — shipped 2026-12-09

Source delete cascades grants/pins; startup orphan purge. See [CHANGELOG.md](../CHANGELOG.md).

## [0.3.0] — shipped 2026-12-09

See [CHANGELOG.md](../CHANGELOG.md). Tickets B1–B3, M1–M3, O1–O3 implemented.

## Next (ideas)

- Optional VL review on smoke screenshots — see [UI_TEST_SMOKE.md](UI_TEST_SMOKE.md) (Playwright smoke: `E2E=1 pytest -m e2e`)
- OIDC only if colleagues need company IdP
- Config-as-code / GitOps export schedule
- Semantic cache (optional GPU saver)

## Explicitly deferred

SAML/SCIM, multi-region HA, full PII policy engine.
