"""Pytest fixtures. Unit tests never require LAN backends or the developer .env."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.constants import (
    BOOTSTRAP_PASSWORD,
    BOOTSTRAP_USER,
    TEST_DOMAIN,
    TEST_SESSION_SECRET,
)


@pytest.fixture()
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolated DATA_DIR + fixed bootstrap env (overrides shell / --env-file)."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SESSION_SECRET", TEST_SESSION_SECRET)
    monkeypatch.setenv("ADMIN_BOOTSTRAP_USER", BOOTSTRAP_USER)
    monkeypatch.setenv("ADMIN_BOOTSTRAP_PASSWORD", BOOTSTRAP_PASSWORD)
    monkeypatch.setenv("DOMAIN", TEST_DOMAIN)
    monkeypatch.setenv("TEMP_GUARD_DISABLED", "true")
    # Developer shells may export PUBLIC_HOST (Traefik setups) → Secure session
    # cookie → TestClient (http://testserver) never resends it → logins break.
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    from app.config import get_settings

    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "integration: hits real sources from env (CHAT_SOURCE etc.); skipped in CI",
    )
    config.addinivalue_line(
        "markers",
        "security: HTTP authz / escalation checks against the full app",
    )
    # Playwright smoke (tests/test_e2e_smoke.py). User: bau smoke
    config.addinivalue_line(
        "markers",
        "e2e: Playwright UI smoke; requires E2E=1 and playwright chromium",
    )


@pytest.fixture()
def gateway_client(data_dir: Path):
    """FastAPI app + TestClient on an isolated DATA_DIR (no LAN backends)."""
    from starlette.testclient import TestClient

    from app.config import get_settings
    from app.main import create_app

    get_settings.cache_clear()
    app = create_app()
    with TestClient(app) as client:
        yield client
    get_settings.cache_clear()


@pytest.fixture()
def admin_client(gateway_client):
    """Logged-in platform admin on a wizard-complete install.

    A fresh test DB has no source/key, so the setup wizard gates every route
    (needs_setup_wizard → complete = has_sources and has_keys). Seed the
    minimum world first, like test_security_authz / e2e_helpers do.
    """
    from app.data import db as dbmod
    from app.data.backends import upsert_source
    from app.data.db import hash_api_key
    from app.data.models import ApiKey, WebUser
    from app.web.accounts import get_auth_settings

    with dbmod.SessionLocal() as db:
        upsert_source(db, name="chat", kind="chat", address="127.0.0.1:9", is_default=True)
        admin = db.query(WebUser).filter(WebUser.username == BOOTSTRAP_USER).first()
        db.add(
            ApiKey(
                label="wizard-done",
                key_hash=hash_api_key("gw_wizard_seed_key"),
                key_prefix="gw_cost",
                owner_user_id=admin.id if admin else None,
                is_active=True,
            )
        )
        # The Admin API is opt-in on fresh installs; the fixture represents an
        # established install that has it enabled (upgrades migrate to on).
        get_auth_settings(db).admin_api_enabled = True
        db.commit()

    resp = gateway_client.post(
        "/login",
        data={"username": BOOTSTRAP_USER, "password": BOOTSTRAP_PASSWORD},
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text
    # Wizard complete → login lands on the ops dashboard, not /setup/*.
    assert resp.headers.get("location") == "/", resp.headers.get("location")
    return gateway_client
