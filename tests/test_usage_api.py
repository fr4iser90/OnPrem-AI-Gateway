"""GET /v1/usage (0.4) — API-key-scoped usage/cost summary + pulse cost cards.

The API builds totals from usage_daily pre-aggregates and the metering mix
from per-event cost_status counts. Pulse cards (me.html / dashboard.html)
build from usage_stats over the viewer's own key events.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from tests.constants import BOOTSTRAP_USER

USAGE_KEY_PLAIN = "gw_usage_api_test_key"


def _admin(db):
    from app.data.models import WebUser

    return db.query(WebUser).filter(WebUser.username == BOOTSTRAP_USER).first()


def _make_key(db, *, label, plain, expires_at=None):
    from app.data.db import hash_api_key
    from app.data.models import ApiKey

    key = ApiKey(
        label=label,
        key_hash=hash_api_key(plain),
        key_prefix="gw_use",
        owner_user_id=_admin(db).id,
        is_active=True,
        expires_at=expires_at,
    )
    db.add(key)
    db.commit()
    return key


def _seed_api_world(admin_client):
    """Key + daily rows (today/yesterday/3d ago) + events for the metering mix."""
    from app.data import db as dbmod
    from app.data.models import UsageDaily, UsageEvent, utcnow

    with dbmod.SessionLocal() as db:
        key = _make_key(db, label="usage-api", plain=USAGE_KEY_PLAIN)
        now = utcnow()
        db.add(UsageDaily(day=now.date(), service="chat", model="m1",
                          api_key_id=key.id, ok_count=2, tokens_in=100, tokens_out=50,
                          watt_hours=0.02, cost_eur=0.006))
        db.add(UsageDaily(day=(now - timedelta(days=1)).date(), service="chat", model="m1",
                          api_key_id=key.id, ok_count=1, tokens_in=30, tokens_out=10,
                          watt_hours=0.01, cost_eur=0.003))
        db.add(UsageDaily(day=(now - timedelta(days=3)).date(), service="chat", model="m2",
                          api_key_id=key.id, ok_count=5, tokens_in=200, tokens_out=80,
                          watt_hours=0.05, cost_eur=0.015))
        for st, cost in [("metered", 0.006), ("estimated", 0.003), ("unavailable", None)]:
            db.add(UsageEvent(api_key_id=key.id, service="chat", method="POST",
                              path="/v1/chat/completions", model="m1", status=200,
                              result="ok", cost_status=st, cost_eur=cost))
        db.commit()
        key_id = key.id
    return key_id


def _enable_cost_display() -> None:
    from app.data import db as dbmod
    from app.web.accounts import get_auth_settings

    with dbmod.SessionLocal() as db:
        auth = get_auth_settings(db)
        auth.cost_display_enabled = True
        db.commit()


def test_usage_api_unauthorized(admin_client):
    resp = admin_client.get("/v1/usage")
    assert resp.status_code == 401
    assert resp.json()["error"] == "unauthorized"
    resp = admin_client.get("/v1/usage", headers={"X-Api-Key": "wrong-key"})
    assert resp.status_code == 401


def test_usage_api_totals(admin_client):
    _seed_api_world(admin_client)
    resp = admin_client.get("/v1/usage", headers={"X-Api-Key": USAGE_KEY_PLAIN})
    assert resp.status_code == 200
    body = resp.json()
    assert body["scope"] == "api_key"
    assert body["currency"] == "EUR"
    assert body["price_per_kwh"] == pytest.approx(0.30)
    totals = body["totals"]
    assert totals["requests"] == 8  # 2 + 1 + 5
    assert totals["tokens_in"] == 330
    assert totals["tokens_out"] == 140
    assert totals["watt_hours"] == pytest.approx(0.08, abs=1e-6)
    assert totals["cost"] == pytest.approx(0.024, abs=1e-9)
    assert body["metering"] == {"metered": 1, "estimated": 1, "unavailable": 1}
    assert len(body["by_day"]) == 3
    assert {m["model"] for m in body["by_model"]} == {"m1", "m2"}
    assert "not billing" in body["note"]


def test_usage_api_range_filter(admin_client):
    _seed_api_world(admin_client)
    # days=1 → date cutoff = yesterday → today + yesterday rows only.
    resp = admin_client.get("/v1/usage?days=1", headers={"X-Api-Key": USAGE_KEY_PLAIN})
    assert resp.status_code == 200
    body = resp.json()
    assert body["totals"]["requests"] == 3
    assert body["totals"]["cost"] == pytest.approx(0.009, abs=1e-9)
    assert len(body["by_day"]) == 2


def test_usage_api_bearer_auth(admin_client):
    _seed_api_world(admin_client)
    resp = admin_client.get(
        "/v1/usage", headers={"Authorization": f"Bearer {USAGE_KEY_PLAIN}"}
    )
    assert resp.status_code == 200


def test_usage_api_expired_key(admin_client):
    from app.data import db as dbmod
    from app.data.models import utcnow

    with dbmod.SessionLocal() as db:
        _make_key(
            db,
            label="expired",
            plain="gw_usage_expired_key",
            expires_at=utcnow() - timedelta(days=1),
        )
    resp = admin_client.get("/v1/usage", headers={"X-Api-Key": "gw_usage_expired_key"})
    assert resp.status_code == 401
    assert resp.json()["error"] == "expired_api_key"


def test_pulse_shows_cost_cards(admin_client):
    from app.data import db as dbmod
    from app.data.models import ApiKey, UsageEvent

    _enable_cost_display()
    with dbmod.SessionLocal() as db:
        admin = _admin(db)
        key = db.query(ApiKey).filter(ApiKey.owner_user_id == admin.id).first()
        # Two ok events today → both pulse cards show 0.006 + 0.003.
        db.add(UsageEvent(api_key_id=key.id, service="chat", method="POST",
                          path="/v1/chat/completions", model="m1", status=200,
                          result="ok", cost_status="metered", cost_eur=0.006))
        db.add(UsageEvent(api_key_id=key.id, service="chat", method="POST",
                          path="/v1/chat/completions", model="m1", status=200,
                          result="ok", cost_status="estimated", cost_eur=0.003))
        db.commit()

    resp = admin_client.get("/me")
    assert resp.status_code == 200
    assert "Cost equivalent · 24h" in resp.text
    assert "Cost equivalent · 7d" in resp.text
    assert "€0.0090" in resp.text  # 0.006 + 0.003, sub-cent → 4dp


def test_pulse_cost_cards_hidden_when_disabled(admin_client):
    from app.data import db as dbmod
    from app.data.models import ApiKey, UsageEvent

    with dbmod.SessionLocal() as db:
        admin = _admin(db)
        key = db.query(ApiKey).filter(ApiKey.owner_user_id == admin.id).first()
        db.add(UsageEvent(api_key_id=key.id, service="chat", method="POST",
                          path="/v1/chat/completions", model="m1", status=200,
                          result="ok", cost_status="metered", cost_eur=0.006))
        db.commit()

    resp = admin_client.get("/me")
    assert resp.status_code == 200
    assert "Cost equivalent" not in resp.text
    assert "€0.0060" not in resp.text


def test_dashboard_shows_cost_cards(admin_client):
    from app.data import db as dbmod
    from app.data.models import ApiKey, UsageEvent

    _enable_cost_display()
    with dbmod.SessionLocal() as db:
        admin = _admin(db)
        key = db.query(ApiKey).filter(ApiKey.owner_user_id == admin.id).first()
        db.add(UsageEvent(api_key_id=key.id, service="chat", method="POST",
                          path="/v1/chat/completions", model="m1", status=200,
                          result="ok", cost_status="metered", cost_eur=0.0012))
        db.commit()

    resp = admin_client.get("/")
    assert resp.status_code == 200
    assert "Cost equivalent · 24h" in resp.text
    # 0.0012 < 0.01 → adaptive 4dp rendering
    assert "€0.0012" in resp.text