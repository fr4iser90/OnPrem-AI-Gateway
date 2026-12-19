"""PR 5 — TDP fallback ladder + per-model tok/s calibration.

Ladder per source: sidecar samples → per-source `tdp_watts` × real wall time
(status stays "estimated", never masquerades as metered) → unavailable.
Per-model tok/s keeps fleet-wide rate averaging from blending models.
"""

from __future__ import annotations

import pytest

from app.audit import finalize_usage_metering
from app.auth.check import log_usage
from app.cost import DEFAULT_PRICE_PER_KWH, estimate_cost
from app.usage_pool import (
    observed_tokens_per_sec,
    resolve_tokens_per_sec,
    source_tdp_watts,
)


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


def _make_source(db, name="tdpbox", *, tdp=None):
    from app.data.models import BackendSource

    src = BackendSource(
        name=name, kind="chat", address="10.0.0.9:8080", tdp_watts=tdp
    )
    db.add(src)
    db.commit()
    return src


# --- finalize: TDP fallback ladder -----------------------------------------


def test_finalize_tdp_fallback_is_estimated(gateway_client):
    """No sidecar samples + TDP set → Wh = TDP × wall time, badge 'estimated'."""
    with _session() as db:
        price = _auth(db).price_per_kwh
        uid = _make_event(db)
    with _session() as db:
        # 250 W × 36 s = 2.5 Wh
        finalize_usage_metering(
            db, uid, duration_ms=36000.0, watts=None, watt_hours=None,
            power_status="no_probe", tdp_watts=250.0,
        )
    with _session() as db:
        from app.data.models import UsageEvent

        ev = db.get(UsageEvent, uid)
        assert ev.watt_hours == pytest.approx(2.5)
        assert ev.watts is None  # instantaneous draw stays unknown
        assert ev.power_status == "no_probe"  # never upgraded to metered
        assert ev.cost_status == "estimated"
        assert ev.cost_eur == pytest.approx(estimate_cost(2.5, price))


def test_finalize_without_tdp_stays_unavailable(gateway_client):
    with _session() as db:
        uid = _make_event(db)
    with _session() as db:
        finalize_usage_metering(
            db, uid, duration_ms=1000.0, watts=None, watt_hours=None,
            power_status="no_probe", tdp_watts=None,
        )
    with _session() as db:
        from app.data.models import UsageEvent

        ev = db.get(UsageEvent, uid)
        assert ev.watt_hours is None
        assert ev.cost_status == "unavailable"
        assert ev.cost_eur is None


def test_finalize_tdp_zero_disables_fallback(gateway_client):
    with _session() as db:
        uid = _make_event(db)
    with _session() as db:
        finalize_usage_metering(
            db, uid, duration_ms=1000.0, watts=None, watt_hours=None,
            power_status="unreachable", tdp_watts=0.0,
        )
    with _session() as db:
        from app.data.models import UsageEvent

        ev = db.get(UsageEvent, uid)
        assert ev.watt_hours is None
        assert ev.cost_status == "unavailable"


def test_finalize_samples_take_precedence_over_tdp(gateway_client):
    with _session() as db:
        uid = _make_event(db)
    with _session() as db:
        finalize_usage_metering(
            db, uid, duration_ms=1000.0, watts=120.0, watt_hours=1.2,
            power_status="metered", tdp_watts=250.0,
        )
    with _session() as db:
        from app.data.models import UsageEvent

        ev = db.get(UsageEvent, uid)
        assert ev.watt_hours == pytest.approx(1.2)  # sampled Wh wins
        assert ev.cost_status == "metered"


def test_finalize_tdp_fallback_accumulates_daily(gateway_client):
    """The fallback Wh flows into the UsageDaily rollup like sampled Wh."""
    with _session() as db:
        uid = log_usage(
            db, api_key=None, service="chat", method="POST",
            path="/v1/chat/completions", host="h", client_ip="",
            model="m1", status=200, result="ok",
        ).id
        db.commit()
    with _session() as db:
        finalize_usage_metering(
            db, uid, duration_ms=36000.0, watts=None, watt_hours=None,
            power_status="no_probe", tdp_watts=250.0,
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
        assert row.watt_hours == pytest.approx(2.5)
        assert row.cost_eur == pytest.approx(
            estimate_cost(2.5, DEFAULT_PRICE_PER_KWH)
        )


# --- per-model tok/s calibration --------------------------------------------


def _seed_rate_events(db, model, *, tokens_in, tokens_out, duration_ms, n=3):
    from app.data.models import UsageEvent

    for _ in range(n):
        db.add(UsageEvent(
            service="chat", method="POST", path="/v1/chat/completions",
            model=model, status=200, result="ok",
            tokens_in=tokens_in, tokens_out=tokens_out,
            duration_ms=float(duration_ms),
        ))
    db.commit()


def test_observed_tokens_per_sec_is_per_model(gateway_client):
    with _session() as db:
        # fast: 1000 tok / 10 s = 100 t/s · slow: 100 tok / 10 s = 10 t/s
        _seed_rate_events(db, "fast", tokens_in=900, tokens_out=100, duration_ms=10000)
        _seed_rate_events(db, "slow", tokens_in=90, tokens_out=10, duration_ms=10000)

        assert observed_tokens_per_sec(db, model="fast") == pytest.approx(100.0)
        assert observed_tokens_per_sec(db, model="slow") == pytest.approx(10.0)
        # Fleet average blends both (6 events: 3×100 + 3×10 → 55).
        assert observed_tokens_per_sec(db) == pytest.approx(55.0)


def test_resolve_tokens_per_sec_prefers_model(gateway_client):
    with _session() as db:
        _seed_rate_events(db, "fast", tokens_in=900, tokens_out=100, duration_ms=10000)
        _seed_rate_events(db, "slow", tokens_in=90, tokens_out=10, duration_ms=10000)

        assert resolve_tokens_per_sec(db, model="fast") == pytest.approx(100.0)
        # Unknown model with < 3 samples → fleet average fallback.
        assert resolve_tokens_per_sec(db, model="nope") == pytest.approx(55.0)
        # No DB at all → conservative constant.
        assert resolve_tokens_per_sec() == 50.0


# --- source TDP helper -------------------------------------------------------


def test_source_tdp_watts_helper(gateway_client):
    with _session() as db:
        _make_source(db, "tdp_on", tdp=250.0)
        _make_source(db, "tdp_off")
        _make_source(db, "tdp_zero", tdp=0.0)

        assert source_tdp_watts(db, "tdp_on") == pytest.approx(250.0)
        assert source_tdp_watts(db, "tdp_off") is None
        assert source_tdp_watts(db, "tdp_zero") is None
        assert source_tdp_watts(db, "missing") is None
        assert source_tdp_watts(None, "tdp_on") is None
        assert source_tdp_watts(db, "") is None


# --- services form + migration ----------------------------------------------


def test_services_form_roundtrips_tdp(admin_client):
    from app.data.models import BackendSource

    with _session() as db:
        src = db.query(BackendSource).order_by(BackendSource.id).first()
        assert src is not None
        src_id, address, name = src.id, src.address, src.name

    page = admin_client.get("/services")
    assert page.status_code == 200
    assert 'name="tdp_watts"' in page.text

    resp = admin_client.post(
        f"/services/{src_id}/save",
        data={"name": name, "address": address, "tdp_watts": "250"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    with _session() as db:
        assert db.get(BackendSource, src_id).tdp_watts == pytest.approx(250.0)

    # Garbage and out-of-range values clear the fallback.
    for bad in ("abc", "0", "-5", "99999"):
        resp = admin_client.post(
            f"/services/{src_id}/save",
            data={"name": name, "address": address, "tdp_watts": bad},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        with _session() as db:
            assert db.get(BackendSource, src_id).tdp_watts is None


def test_migration_adds_tdp_column(tmp_path):
    """Old installs gain backend_sources.tdp_watts; existing rows keep NULL."""
    from sqlalchemy import create_engine, inspect, text

    from app.data.db import _ensure_columns

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE backend_sources ("
                "id INTEGER PRIMARY KEY, name VARCHAR(64), kind VARCHAR(16), "
                "address VARCHAR(255), is_default BOOLEAN DEFAULT 0, "
                "hardware VARCHAR(64) DEFAULT '', max_concurrency INTEGER)"
            )
        )
        conn.execute(
            text("INSERT INTO backend_sources (id, name, kind, address) "
                 "VALUES (1, 'chat', 'chat', '10.0.0.1:8080')")
        )

    _ensure_columns(engine)

    cols = {c["name"] for c in inspect(engine).get_columns("backend_sources")}
    assert "tdp_watts" in cols
    with engine.connect() as conn:
        (tdp,) = conn.execute(
            text("SELECT tdp_watts FROM backend_sources WHERE id = 1")
        ).one()
    assert tdp is None