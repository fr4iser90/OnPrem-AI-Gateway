"""Cost display surfaces (0.4 PR 3) — € columns + status badges in the portal
and ops views, opt-in via Settings → Usage & cost.

Seeds stored snapshot values directly; the write path is covered by
test_cost_snapshot.py. Display values are chosen to be format-deterministic:
100 Wh × 0.30 → €0.03 (2dp), 16 Wh × 0.30 → ≈ €0.0048 (4dp, estimated).
"""

from __future__ import annotations

from app.cost import estimate_cost
from tests.constants import BOOTSTRAP_USER


def _enable_cost_display(*, currency: str = "EUR") -> None:
    from app.data import db as dbmod
    from app.web.accounts import get_auth_settings

    with dbmod.SessionLocal() as db:
        auth = get_auth_settings(db)
        auth.cost_display_enabled = True
        auth.currency = currency
        db.commit()


def _seed_cost_world(admin_client) -> None:
    """Two owned keys with metered/estimated/unavailable events + a daily row."""
    from app.data import db as dbmod
    from app.data.db import hash_api_key
    from app.data.models import ApiKey, UsageDaily, UsageEvent, WebUser, utcnow

    with dbmod.SessionLocal() as db:
        admin = db.query(WebUser).filter(WebUser.username == BOOTSTRAP_USER).first()
        key_metered = (
            db.query(ApiKey)
            .filter(ApiKey.owner_user_id == admin.id)
            .order_by(ApiKey.id)
            .first()
        )
        key_estimated = ApiKey(
            label="cost-est",
            key_hash=hash_api_key("gw_cost_display_est"),
            key_prefix="gw_cost",
            owner_user_id=admin.id,
            is_active=True,
        )
        db.add(key_estimated)
        db.commit()

        db.add(
            UsageEvent(
                api_key_id=key_metered.id,
                service="chat",
                method="POST",
                path="/v1/chat/completions",
                model="m1",
                status=200,
                result="ok",
                watt_hours=100.0,
                cost_price_per_kwh=0.30,
                cost_eur=estimate_cost(100.0, 0.30),
                cost_status="metered",
            )
        )
        db.add(
            UsageEvent(
                api_key_id=key_estimated.id,
                service="chat",
                method="POST",
                path="/v1/chat/completions",
                model="m2",
                status=200,
                result="ok",
                watt_hours=16.0,
                cost_price_per_kwh=0.30,
                cost_eur=estimate_cost(16.0, 0.30),
                cost_status="estimated",
            )
        )
        db.add(
            UsageEvent(
                api_key_id=key_metered.id,
                service="chat",
                method="POST",
                path="/v1/embeddings",
                status=200,
                result="ok",
                watt_hours=None,
                cost_price_per_kwh=None,
                cost_eur=None,
                cost_status="unavailable",
            )
        )
        db.add(
            UsageDaily(
                day=utcnow().date(),
                service="chat",
                model="m1",
                api_key_id=key_metered.id,
                ok_count=2,
                watt_hours=116.0,
                cost_eur=1.5,
            )
        )
        db.commit()


def test_usage_page_shows_cost_column(admin_client):
    _enable_cost_display()
    _seed_cost_world(admin_client)
    resp = admin_client.get("/usage")
    assert resp.status_code == 200
    assert ">Cost</th>" in resp.text
    assert "€0.03" in resp.text  # metered event cell + KPI card
    assert "≈ €0.0048" in resp.text  # estimated event badge
    assert "Cost equivalent" in resp.text  # KPI card label
    assert "€1.50" in resp.text  # today (aggregated) row
    assert "not billing" in resp.text  # honesty note


def test_usage_page_hides_cost_when_disabled(admin_client):
    _seed_cost_world(admin_client)  # default: cost_display_enabled = False
    resp = admin_client.get("/usage")
    assert resp.status_code == 200
    assert ">Cost</th>" not in resp.text
    assert "€0.03" not in resp.text
    assert "Cost equivalent" not in resp.text


def test_usage_daily_page_shows_cost(admin_client):
    _enable_cost_display()
    _seed_cost_world(admin_client)
    resp = admin_client.get("/usage/daily")
    assert resp.status_code == 200
    assert ">Cost</th>" in resp.text
    assert "€1.50" in resp.text


def test_keys_page_shows_cost_7d(admin_client):
    _enable_cost_display()
    _seed_cost_world(admin_client)
    resp = admin_client.get("/keys")
    assert resp.status_code == 200
    assert "Cost · 7d" in resp.text
    assert "€0.03" in resp.text  # metered key total
    assert "€0.0048" in resp.text  # estimated key total


def test_ops_usage_page_shows_cost(admin_client):
    _enable_cost_display()
    _seed_cost_world(admin_client)
    resp = admin_client.get("/ops/usage")
    assert resp.status_code == 200
    assert ">Cost</th>" in resp.text
    assert "€0.03" in resp.text


def test_currency_symbol_applied(admin_client):
    _enable_cost_display(currency="USD")
    _seed_cost_world(admin_client)
    resp = admin_client.get("/usage")
    assert resp.status_code == 200
    assert "$0.03" in resp.text