"""Admin cost rollups (0.4 PR 4) — owner/key cost columns, cost-by-source
attribution, CSV/JSON export columns.

Seeded values are format-deterministic (2dp): owner total €0.06,
chat source €0.04, embeddings source €0.02, key totals €0.05/€0.01.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from tests.constants import BOOTSTRAP_USER


def _enable_cost_display() -> None:
    from app.data import db as dbmod
    from app.web.accounts import get_auth_settings

    with dbmod.SessionLocal() as db:
        auth = get_auth_settings(db)
        auth.cost_display_enabled = True
        db.commit()


def _seed_rollups(admin_client) -> None:
    """Two owned keys, three metered events across two sources."""
    from app.data import db as dbmod
    from app.data.db import hash_api_key
    from app.data.models import ApiKey, UsageEvent, WebUser

    with dbmod.SessionLocal() as db:
        admin = db.query(WebUser).filter(WebUser.username == BOOTSTRAP_USER).first()
        key1 = (
            db.query(ApiKey)
            .filter(ApiKey.owner_user_id == admin.id)
            .order_by(ApiKey.id)
            .first()
        )
        key2 = ApiKey(
            label="rollup-2",
            key_hash=hash_api_key("gw_cost_rollup_2"),
            key_prefix="gw_cost",
            owner_user_id=admin.id,
            is_active=True,
        )
        db.add(key2)
        db.commit()
        for kid, svc, wh, cost in [
            (key1.id, "chat", 100.0, 0.03),
            (key2.id, "chat", 33.333, 0.01),
            (key1.id, "embeddings", 66.667, 0.02),
        ]:
            db.add(
                UsageEvent(
                    api_key_id=kid,
                    service=svc,
                    method="POST",
                    path="/v1/x",
                    model="m1",
                    status=200,
                    result="ok",
                    watt_hours=wh,
                    cost_price_per_kwh=0.30,
                    cost_eur=cost,
                    cost_status="metered",
                )
            )
        db.commit()


def test_cost_by_source_rollup(admin_client):
    _seed_rollups(admin_client)
    from app.data import db as dbmod
    from app.data.models import utcnow
    from app.stats import cost_by_source

    with dbmod.SessionLocal() as db:
        rows = cost_by_source(db, None, since=utcnow() - timedelta(days=1))
    assert rows[0]["service"] == "chat"  # sorted by cost desc
    assert rows[0]["ok_count"] == 2
    assert rows[0]["cost"] == pytest.approx(0.04)
    assert rows[0]["watt_hours"] == pytest.approx(133.333, abs=0.001)
    assert rows[1]["service"] == "embeddings"
    assert rows[1]["cost"] == pytest.approx(0.02)


def test_ops_rollup_tables_show_cost(admin_client):
    _enable_cost_display()
    _seed_rollups(admin_client)
    resp = admin_client.get("/ops/usage")
    assert resp.status_code == 200
    assert "Cost by source" in resp.text
    assert "€0.06" in resp.text  # owner rollup (both keys, same owner)
    assert "€0.05" in resp.text  # key1 total
    assert "€0.04" in resp.text  # chat source
    assert "€0.02" in resp.text  # embeddings source


def test_ops_rollups_hidden_when_disabled(admin_client):
    _seed_rollups(admin_client)  # default: cost_display_enabled = False
    resp = admin_client.get("/ops/usage")
    assert resp.status_code == 200
    assert "Cost by source" not in resp.text
    assert "€0.06" not in resp.text


def test_csv_export_has_cost_columns(admin_client):
    _seed_rollups(admin_client)
    resp = admin_client.get("/ops/usage/export.csv")
    assert resp.status_code == 200
    header = resp.text.splitlines()[0]
    assert "cost_eur" in header
    assert "cost_status" in header
    assert "0.03" in resp.text
    assert "metered" in resp.text


def test_json_export_portal(admin_client):
    _seed_rollups(admin_client)
    resp = admin_client.get("/usage/export.json")
    assert resp.status_code == 200
    payload = resp.json()
    assert isinstance(payload, list)
    assert len(payload) == 3
    for item in payload:
        assert "cost_eur" in item
        assert "cost_status" in item
        assert "cost_price_per_kwh" in item
        assert item["service"] in {"chat", "embeddings"}