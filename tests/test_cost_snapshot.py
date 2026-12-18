"""Cost snapshot write path (0.4 PR 2).

finalize_usage_metering is the only chokepoint where watt_hours becomes known,
so it owns the tariff snapshot: price in effect, cost equivalent, and the
metered/estimated/unavailable status. UsageDaily accumulates the snapshots.
"""

from __future__ import annotations

import pytest

from app.audit import finalize_usage_metering
from app.auth.check import log_usage
from app.cost import DEFAULT_PRICE_PER_KWH, estimate_cost


def _session():
    from app.data import db as dbmod

    return dbmod.SessionLocal()


def _auth(db):
    from app.web.accounts import get_auth_settings

    return get_auth_settings(db)


def _make_event(db, *, service="chat", model="m1"):
    from app.data.models import UsageEvent

    ev = UsageEvent(
        service=service,
        method="POST",
        path="/v1/chat/completions",
        model=model,
        status=200,
        result="ok",
    )
    db.add(ev)
    db.commit()
    return ev.id


def test_finalize_metered_event_snapshots_tariff(gateway_client):
    with _session() as db:
        price = _auth(db).price_per_kwh
        uid = _make_event(db)
    with _session() as db:
        finalize_usage_metering(
            db, uid, duration_ms=1200.0, watts=120.0, watt_hours=0.04,
            power_status="metered",
        )
    with _session() as db:
        from app.data.models import UsageEvent

        ev = db.get(UsageEvent, uid)
        assert ev.cost_status == "metered"
        assert ev.cost_price_per_kwh == pytest.approx(price)
        assert ev.cost_eur == pytest.approx(estimate_cost(0.04, price))


def test_finalize_without_metering_is_unavailable(gateway_client):
    with _session() as db:
        uid = _make_event(db)
    with _session() as db:
        finalize_usage_metering(
            db, uid, duration_ms=500.0, watts=None, watt_hours=None,
            power_status="no_probe",
        )
    with _session() as db:
        from app.data.models import UsageEvent

        ev = db.get(UsageEvent, uid)
        assert ev.cost_status == "unavailable"
        assert ev.cost_eur is None
        assert ev.cost_price_per_kwh == pytest.approx(DEFAULT_PRICE_PER_KWH)


def test_finalize_wh_without_probe_is_estimated(gateway_client):
    """Wh from a fallback (TDP/token path) without probe samples → estimated."""
    with _session() as db:
        price = _auth(db).price_per_kwh
        uid = _make_event(db)
    with _session() as db:
        finalize_usage_metering(
            db, uid, duration_ms=800.0, watts=90.0, watt_hours=0.02,
            power_status="no_probe",
        )
    with _session() as db:
        from app.data.models import UsageEvent

        ev = db.get(UsageEvent, uid)
        assert ev.cost_status == "estimated"
        assert ev.cost_eur == pytest.approx(estimate_cost(0.02, price))


def test_tariff_change_does_not_reprice_old_events(gateway_client):
    with _session() as db:
        uid_a = _make_event(db)
    with _session() as db:
        finalize_usage_metering(
            db, uid_a, duration_ms=1000.0, watts=100.0, watt_hours=0.10,
            power_status="metered",
        )

    # Admin raises the tariff — only new events may use it.
    with _session() as db:
        auth = _auth(db)
        auth.price_per_kwh = 0.35
        auth.pricing_version += 1
        db.commit()

    with _session() as db:
        uid_b = _make_event(db)
    with _session() as db:
        finalize_usage_metering(
            db, uid_b, duration_ms=1000.0, watts=100.0, watt_hours=0.10,
            power_status="metered",
        )

    with _session() as db:
        from app.data.models import UsageEvent

        a = db.get(UsageEvent, uid_a)
        b = db.get(UsageEvent, uid_b)
        assert a.cost_price_per_kwh == pytest.approx(DEFAULT_PRICE_PER_KWH)
        assert a.cost_eur == pytest.approx(estimate_cost(0.10, DEFAULT_PRICE_PER_KWH))
        assert b.cost_price_per_kwh == pytest.approx(0.35)
        assert b.cost_eur == pytest.approx(estimate_cost(0.10, 0.35))


def test_log_usage_marks_unavailable_until_finalized(gateway_client):
    with _session() as db:
        ev = log_usage(
            db,
            api_key=None,
            service="chat",
            method="POST",
            path="/v1/chat/completions",
            host="h",
            client_ip="",
            model="m1",
            status=200,
            result="ok",
        )
        uid = ev.id
        db.commit()
    with _session() as db:
        from app.data.models import UsageEvent

        ev = db.get(UsageEvent, uid)
        assert ev.cost_status == "unavailable"
        assert ev.cost_eur is None
        assert ev.watt_hours is None


def test_usage_daily_accumulates_cost_eur(gateway_client):
    with _session() as db:
        uid_a = log_usage(
            db, api_key=None, service="chat", method="POST",
            path="/v1/chat/completions", host="h", client_ip="",
            model="m1", status=200, result="ok",
        ).id
        uid_b = log_usage(
            db, api_key=None, service="chat", method="POST",
            path="/v1/chat/completions", host="h", client_ip="",
            model="m1", status=200, result="ok",
        ).id
        db.commit()
    with _session() as db:
        finalize_usage_metering(
            db, uid_a, duration_ms=1000.0, watts=100.0, watt_hours=0.10,
            power_status="metered",
        )
    with _session() as db:
        finalize_usage_metering(
            db, uid_b, duration_ms=2000.0, watts=100.0, watt_hours=0.20,
            power_status="metered",
        )

    with _session() as db:
        from app.data.models import UsageDaily

        row = (
            db.query(UsageDaily)
            .filter(UsageDaily.service == "chat", UsageDaily.model == "m1")
            .order_by(UsageDaily.id.desc())
            .first()
        )
        assert row is not None
        assert row.watt_hours == pytest.approx(0.30)
        assert row.cost_eur == pytest.approx(
            estimate_cost(0.10, DEFAULT_PRICE_PER_KWH)
            + estimate_cost(0.20, DEFAULT_PRICE_PER_KWH)
        )


def test_migration_adds_cost_columns(tmp_path):
    """Old installs gain the snapshot columns; existing rows keep sane defaults."""
    from sqlalchemy import create_engine, inspect, text

    from app.data.db import _ensure_columns

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE usage_events ("
                "id INTEGER PRIMARY KEY, created_at DATETIME, service VARCHAR(32))"
            )
        )
        # Old schema as _migrate_service_name_to_chat expects it (it queries
        # day/api_key_id/team_id/service/model on usage_daily).
        conn.execute(
            text(
                "CREATE TABLE usage_daily ("
                "id INTEGER PRIMARY KEY, day DATE, api_key_id INTEGER, "
                "team_id INTEGER, service VARCHAR(32), model VARCHAR(256))"
            )
        )
        conn.execute(
            text("INSERT INTO usage_events (id, created_at, service) "
                 "VALUES (1, '2026-12-01 10:00:00', 'chat')")
        )
        conn.execute(
            text("INSERT INTO usage_daily (id, day, api_key_id, team_id, service, model) "
                 "VALUES (1, '2026-12-01', NULL, NULL, 'chat', '')")
        )

    _ensure_columns(engine)

    ev_cols = {c["name"] for c in inspect(engine).get_columns("usage_events")}
    assert {"cost_price_per_kwh", "cost_eur", "cost_status"} <= ev_cols
    daily_cols = {c["name"] for c in inspect(engine).get_columns("usage_daily")}
    assert "cost_eur" in daily_cols

    with engine.connect() as conn:
        ev_row = conn.execute(
            text("SELECT cost_price_per_kwh, cost_eur, cost_status "
                 "FROM usage_events WHERE id = 1")
        ).one()
        daily_row = conn.execute(
            text("SELECT cost_eur FROM usage_daily WHERE id = 1")
        ).one()
    assert ev_row == (None, None, "")
    assert tuple(daily_row) == (0,)