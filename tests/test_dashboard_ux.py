"""PR 6 — dashboard UX: setup checklist, /me month cards, empty states.

The checklist renders the existing setup_status() steps on the ops dashboard
(extend, not rebuild). The /me month section reads UsageDaily pre-aggregates
via stats.month_summary — totals, prev-month deltas, top models, per key.
"""

from __future__ import annotations

from datetime import timedelta

from tests.test_usage_api import _admin, _enable_cost_display


def _month_day(now, *, months_back: int = 0):
    """A date inside the target month (today, or last day of prev month)."""
    first = now.date().replace(day=1)
    if months_back == 0:
        return now.date()
    return first - timedelta(days=1)


def test_dashboard_setup_checklist_shows_open_steps(admin_client):
    """Wizard is complete (source+key seeded) but the catalog is empty →
    the 'Models' step stays open and the checklist panel appears."""
    resp = admin_client.get("/")
    assert resp.status_code == 200
    assert "Finish setup" in resp.text
    assert "3/4 steps done" in resp.text
    assert 'href="/models"' in resp.text


def test_dashboard_checklist_hidden_when_complete(admin_client):
    from app.data import db as dbmod
    from app.data.models import CatalogModel

    with dbmod.SessionLocal() as db:
        db.add(CatalogModel(source_name="chat", model_id="llama-test"))
        db.commit()

    resp = admin_client.get("/")
    assert resp.status_code == 200
    assert "Finish setup" not in resp.text


def test_dashboard_no_traffic_empty_state(admin_client):
    resp = admin_client.get("/")
    assert resp.status_code == 200
    assert "No traffic yet" in resp.text


def test_me_month_cards(admin_client):
    _enable_cost_display()
    from app.data import db as dbmod
    from app.data.models import ApiKey, UsageDaily, utcnow

    with dbmod.SessionLocal() as db:
        admin = _admin(db)
        key = db.query(ApiKey).filter(ApiKey.owner_user_id == admin.id).first()
        now = utcnow()
        db.add(UsageDaily(
            day=_month_day(now), api_key_id=key.id, key_label=key.label,
            service="chat", model="m-mon", ok_count=5,
            tokens_in=1000, tokens_out=200, watt_hours=0.5, cost_eur=0.01,
        ))
        db.add(UsageDaily(
            day=_month_day(now, months_back=1), api_key_id=key.id,
            key_label=key.label, service="chat", model="m-old", ok_count=10,
            tokens_in=2000, tokens_out=400, watt_hours=1.0, cost_eur=0.02,
        ))
        db.commit()
        key_label = key.label

    resp = admin_client.get("/me")
    assert resp.status_code == 200
    assert now.strftime("%B %Y") in resp.text
    # Month totals: 5 requests, 1,000/200 tokens, €0.01 (2dp adaptive)
    assert "1,000 / 200" in resp.text
    assert "€0.01" in resp.text
    # Prev month had 10 requests / €0.02 → ▼ 50 % deltas
    assert "▼ 50%" in resp.text
    # Top models + per-key tables
    assert "m-mon" in resp.text
    assert "m-old" not in resp.text.split('id="month"')[1]
    assert key_label in resp.text


def test_me_month_empty_state(admin_client):
    """Keys exist but zero usage this month → honest empty state, no fake zero cards."""
    resp = admin_client.get("/me")
    assert resp.status_code == 200
    assert "No requests this month yet" in resp.text


def test_me_budget_remaining(admin_client):
    from app.data import db as dbmod

    with dbmod.SessionLocal() as db:
        admin = _admin(db)
        admin.pool_limit = 1000
        admin.pool_used = 250.0
        db.commit()

    resp = admin_client.get("/me")
    assert resp.status_code == 200
    assert "Budget remaining" in resp.text
    assert "750" in resp.text


def test_month_summary_scoping_and_deltas(gateway_client):
    from app.data import db as dbmod
    from app.data.db import hash_api_key
    from app.data.models import ApiKey, UsageDaily, utcnow
    from app.stats import month_summary

    with dbmod.SessionLocal() as db:
        k1 = ApiKey(label="k1", key_hash=hash_api_key("gw_ux_k1"),
                    key_prefix="gw_ux_", is_active=True)
        k2 = ApiKey(label="k2", key_hash=hash_api_key("gw_ux_k2"),
                    key_prefix="gw_ux_", is_active=True)
        db.add_all([k1, k2])
        db.flush()
        now = utcnow()
        db.add(UsageDaily(day=_month_day(now), api_key_id=k1.id, key_label="k1",
                          service="chat", model="mA", ok_count=4,
                          tokens_in=100, tokens_out=20, watt_hours=0.2, cost_eur=0.01))
        db.add(UsageDaily(day=_month_day(now), api_key_id=k2.id, key_label="k2",
                          service="chat", model="mA", ok_count=6,
                          tokens_in=300, tokens_out=60, watt_hours=0.3, cost_eur=0.02))
        db.add(UsageDaily(day=_month_day(now, months_back=1), api_key_id=k1.id,
                          key_label="k1", service="chat", model="mZ", ok_count=2,
                          tokens_in=50, tokens_out=5, watt_hours=0.1, cost_eur=0.005))
        db.commit()
        k1_id, k2_id = k1.id, k2.id

    with dbmod.SessionLocal() as db:
        both = month_summary(db, key_ids=[k1_id, k2_id])
        assert both["cur"]["requests"] == 10
        assert both["cur"]["tokens_in"] == 400
        assert both["cur"]["watt_hours"] == 0.5
        assert both["cur"]["cost"] == 0.03
        assert both["prev"]["requests"] == 2
        assert both["prev_has_data"] is True
        # (10 - 2) / 2 = +400 %
        assert both["delta_pct"]["requests"] == 400.0
        # Top models merged across keys: mA 10 requests beats nothing else
        assert both["top_models"][0]["model"] == "mA"
        assert both["top_models"][0]["requests"] == 10
        assert len(both["by_key"]) == 2

        only_k1 = month_summary(db, key_ids=[k1_id])
        assert only_k1["cur"]["requests"] == 4
        assert only_k1["delta_pct"]["requests"] == 100.0  # 4 vs 2
        assert [r["key_label"] for r in only_k1["by_key"]] == ["k1"]

        none = month_summary(db, key_ids=[])
        assert none["cur"]["requests"] == 0
        assert none["prev_has_data"] is False
        assert none["delta_pct"]["requests"] is None