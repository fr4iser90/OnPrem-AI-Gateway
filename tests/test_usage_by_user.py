"""Usage-by-user panel on /users (admin overview).

Rollup reads the UsageDaily pre-aggregates via stats.usage_daily_rollup —
never raw events, never reprices (cost_eur snapshots). Covers: per-owner
totals, zero rows, the unattributed bucket, the 7d/30d range switch,
cost + Wh gating, budget badge thresholds, last-seen, and the teams-mode
note. Seeded values are format-deterministic (2dp money).
"""

from __future__ import annotations

from datetime import timedelta

from tests.test_usage_api import _admin, _enable_cost_display


def _make_user(db, *, username: str, email: str):
    from app.data.db import hash_password
    from app.data.models import WebUser

    u = WebUser(
        username=username,
        email=email,
        password_hash=hash_password("testpass123"),
        is_active=True,
    )
    db.add(u)
    db.commit()
    return u


def _make_key(db, *, label: str, plain: str, owner_id):
    from app.data.db import hash_api_key
    from app.data.models import ApiKey

    key = ApiKey(
        label=label,
        key_hash=hash_api_key(plain),
        key_prefix="gw_ubu_",
        owner_user_id=owner_id,
        is_active=True,
    )
    db.add(key)
    db.commit()
    return key


def _row_html(text: str, uid: int) -> str:
    start = text.index(f'id="usage-row-{uid}"')
    end = text.index("</tr>", start)
    return text[start:end]


def _seed_panel_usage(db, key, *, ok=3, tokens_in=100, tokens_out=20,
                      wh=0.2, cost=0.01, service="chat", model="m-panel"):
    """One daily row so the panel renders its table (not the empty state)."""
    from app.data.models import UsageDaily, utcnow

    db.add(UsageDaily(
        day=utcnow().date(), api_key_id=key.id, key_label=key.label,
        service=service, model=model, ok_count=ok,
        tokens_in=tokens_in, tokens_out=tokens_out,
        watt_hours=wh, cost_eur=cost,
    ))
    db.commit()


def _admin_key(db):
    from app.data.models import ApiKey

    admin = _admin(db)
    return (
        db.query(ApiKey)
        .filter(ApiKey.owner_user_id == admin.id)
        .order_by(ApiKey.id)
        .first()
    )


def test_usage_panel_per_owner_totals(admin_client):
    _enable_cost_display()
    from app.data import db as dbmod
    from app.data.models import UsageDaily, utcnow

    with dbmod.SessionLocal() as db:
        from app.data.models import ApiKey

        admin = _admin(db)
        k_admin = (
            db.query(ApiKey)
            .filter(ApiKey.owner_user_id == admin.id)
            .order_by(ApiKey.id)
            .first()
        )
        user2 = _make_user(db, username="user2", email="user2@example.com")
        k2 = _make_key(db, label="ubu-2", plain="gw_ubu_k2", owner_id=user2.id)
        now = utcnow()
        db.add(UsageDaily(day=now.date(), api_key_id=k_admin.id, key_label=k_admin.label,
                          service="chat", model="m-a", ok_count=5, deny_count=2,
                          rate_limit_count=1, tokens_in=1000, tokens_out=200,
                          watt_hours=0.5, cost_eur=0.05))
        db.add(UsageDaily(day=now.date(), api_key_id=k2.id, key_label=k2.label,
                          service="chat", model="m-a", ok_count=3,
                          tokens_in=300, tokens_out=60,
                          watt_hours=0.25, cost_eur=0.02))
        db.commit()
        admin_id, user2_id = admin.id, user2.id

    resp = admin_client.get("/users")
    assert resp.status_code == 200
    assert "Usage by user" in resp.text
    row_admin = _row_html(resp.text, admin_id)
    row_user2 = _row_html(resp.text, user2_id)
    # Requests + deny/429 suffix (2 deny + 1 rate = 3)
    assert ">5 <span" in row_admin
    assert "3 deny/429" in row_admin
    assert "deny/429" not in row_user2
    # Tokens in→out
    assert "1,000→200" in row_admin
    assert "300→60" in row_user2
    # Energy (gpu gate on: seeded source has an address) + cost snapshots
    assert "0.50 Wh" in row_admin
    assert "0.25 Wh" in row_user2
    assert "€0.05" in row_admin
    assert "€0.02" in row_user2
    # Drill-down link carries owner + range
    assert f"/ops/usage?owner_user_id={admin_id}&amp;range=7" in resp.text


def test_usage_panel_zero_row_for_keyless_user(admin_client):
    from app.data import db as dbmod

    with dbmod.SessionLocal() as db:
        # Usage somewhere → the table renders; ghost still gets a zero row.
        _seed_panel_usage(db, _admin_key(db))
        ghost = _make_user(db, username="ghost", email="ghost@example.com")
        ghost_id = ghost.id

    resp = admin_client.get("/users")
    assert resp.status_code == 200
    row = _row_html(resp.text, ghost_id)
    idx = resp.text.index(f'id="usage-row-{ghost_id}"')
    assert "row-muted" in resp.text[idx : idx + 60]  # zero-usage row is muted
    assert 'class="num mono">0<' in row
    assert "—" in row  # tokens/wh/cost/last-seen placeholders


def test_usage_panel_unattributed_row(admin_client):
    from app.data import db as dbmod
    from app.data.models import UsageDaily, utcnow

    with dbmod.SessionLocal() as db:
        db.add(UsageDaily(day=utcnow().date(), api_key_id=None, key_label="",
                          service="chat", model="m-x", ok_count=4242,
                          tokens_in=10, tokens_out=5, watt_hours=0.1, cost_eur=0.01))
        db.commit()

    resp = admin_client.get("/users")
    assert resp.status_code == 200
    assert "Unattributed" in resp.text
    assert "4,242" in resp.text


def test_usage_range_switch_30d(admin_client):
    from app.data import db as dbmod
    from app.data.models import ApiKey, UsageDaily, utcnow

    with dbmod.SessionLocal() as db:
        admin = _admin(db)
        key = db.query(ApiKey).filter(ApiKey.owner_user_id == admin.id) \
            .order_by(ApiKey.id).first()
        old_day = (utcnow() - timedelta(days=10)).date()
        db.add(UsageDaily(day=old_day, api_key_id=key.id, key_label=key.label,
                          service="chat", model="m-old", ok_count=4242,
                          tokens_in=7, tokens_out=3, watt_hours=0.2, cost_eur=0.01))
        db.commit()

    resp7 = admin_client.get("/users")
    assert "4,242" not in resp7.text  # outside the 7d window

    resp30 = admin_client.get("/users?usage_range=30")
    assert resp30.status_code == 200
    assert "4,242" in resp30.text
    assert "Usage by user · 30d" in resp30.text


def test_usage_range_garbage_falls_back_to_7d(admin_client):
    from app.data import db as dbmod
    from app.data.models import ApiKey, UsageDaily, utcnow

    with dbmod.SessionLocal() as db:
        admin = _admin(db)
        key = db.query(ApiKey).filter(ApiKey.owner_user_id == admin.id) \
            .order_by(ApiKey.id).first()
        old_day = (utcnow() - timedelta(days=10)).date()
        db.add(UsageDaily(day=old_day, api_key_id=key.id, key_label=key.label,
                          service="chat", model="m-old", ok_count=4242,
                          tokens_in=7, tokens_out=3))
        db.commit()

    resp = admin_client.get("/users?usage_range=abc")
    assert resp.status_code == 200
    assert "4,242" not in resp.text
    assert "Usage by user · 7d" in resp.text


def test_cost_column_gated_on_opt_in(admin_client):
    from app.data import db as dbmod
    from app.data.models import ApiKey, UsageDaily, utcnow

    with dbmod.SessionLocal() as db:
        admin = _admin(db)
        key = db.query(ApiKey).filter(ApiKey.owner_user_id == admin.id) \
            .order_by(ApiKey.id).first()
        db.add(UsageDaily(day=utcnow().date(), api_key_id=key.id,
                          key_label=key.label, service="chat", model="m-c",
                          ok_count=1, tokens_in=5, tokens_out=2,
                          watt_hours=0.3, cost_eur=0.07))
        db.commit()

    resp_off = admin_client.get("/users")
    assert "Cost · 7d" not in resp_off.text
    assert "€0.07" not in resp_off.text

    _enable_cost_display()
    resp_on = admin_client.get("/users")
    assert "Cost · 7d" in resp_on.text
    assert "€0.07" in resp_on.text


def test_wh_column_gated_on_gpu_power(admin_client):
    from app.data import db as dbmod
    from app.data.models import BackendSource

    with dbmod.SessionLocal() as db:
        _seed_panel_usage(db, _admin_key(db))

    resp_on = admin_client.get("/users")
    assert "Energy · 7d" in resp_on.text  # seeded source has an address → probe URL

    # Kill every sidecar probe URL without tripping the setup gate:
    # has_sources needs one non-empty address, and the probe URL derives its
    # host from the address — a host-less ":9" stays "addressed" but yields
    # no probe URL. All rows: the dev shell may export CHAT_SOURCE & co,
    # which seeds extra first-boot sources into a fresh test DB.
    with dbmod.SessionLocal() as db:
        for i, src in enumerate(db.query(BackendSource).all()):
            src.address = ":9" if i == 0 else ""
        db.commit()

    resp_off = admin_client.get("/users")
    assert resp_off.status_code == 200
    assert "Usage by user" in resp_off.text  # still the users page
    assert "Energy · 7d" not in resp_off.text
    assert "Requests · 7d" in resp_off.text  # panel stays without metering


def test_budget_badge_thresholds(admin_client):
    from app.data import db as dbmod

    with dbmod.SessionLocal() as db:
        _seed_panel_usage(db, _admin_key(db))  # table renders at all
        admin = _admin(db)
        admin.pool_limit = 1000
        admin.pool_used = 500.0
        db.commit()
        admin_id = admin.id

    resp = admin_client.get("/users")
    row = _row_html(resp.text, admin_id)
    assert "badge badge-muted" in row
    assert "500 / 1,000 tok" in row

    with dbmod.SessionLocal() as db:
        admin = _admin(db)
        admin.pool_used = 860.0
        db.commit()
    row = _row_html(admin_client.get("/users").text, admin_id)
    assert "badge rate" in row

    with dbmod.SessionLocal() as db:
        admin = _admin(db)
        admin.pool_used = 960.0
        db.commit()
    row = _row_html(admin_client.get("/users").text, admin_id)
    assert "badge deny" in row

    with dbmod.SessionLocal() as db:
        admin = _admin(db)
        admin.pool_limit = None  # budget off → placeholder, not a fake 0
        db.commit()
    row = _row_html(admin_client.get("/users").text, admin_id)
    assert 'class="muted">—<' in row


def test_budget_window_suffix(admin_client):
    from app.data import db as dbmod
    from app.web.accounts import get_auth_settings

    with dbmod.SessionLocal() as db:
        _seed_panel_usage(db, _admin_key(db))
        admin = _admin(db)
        admin.pool_limit = 100
        admin.pool_used = 10.0
        auth = get_auth_settings(db)
        auth.pool_window_hours = 24
        db.commit()
        admin_id = admin.id

    row = _row_html(admin_client.get("/users").text, admin_id)
    # Compact pill body + full values and window in the tooltip.
    assert "10/100" in row
    assert "10 / 100 tok" in row
    assert "resets every 24h" in row


def test_last_seen_max_key_activity(admin_client):
    from app.data import db as dbmod
    from app.data.models import ApiKey, utcnow

    with dbmod.SessionLocal() as db:
        admin = _admin(db)
        newer = utcnow() - timedelta(hours=2)
        older = utcnow() - timedelta(days=5)
        keys = db.query(ApiKey).filter(ApiKey.owner_user_id == admin.id).all()
        keys[0].last_used_at = older
        if len(keys) > 1:
            keys[1].last_used_at = newer
        else:
            k = _make_key(db, label="ubu-seen", plain="gw_ubu_seen", owner_id=admin.id)
            k.last_used_at = newer
        db.commit()
        admin_id = admin.id

    row = _row_html(admin_client.get("/users").text, admin_id)
    assert newer.strftime("%Y-%m-%d %H:%M") in row
    assert older.strftime("%Y-%m-%d %H:%M") not in row


def test_usage_panel_empty_state(admin_client):
    """Fresh install: users + keys exist but zero usage in the window."""
    resp = admin_client.get("/users")
    assert resp.status_code == 200
    assert "Usage by user" in resp.text
    assert "No usage yet" in resp.text
    assert "usage-row-" not in resp.text  # empty state instead of the table


def test_teams_mode_banner(admin_client):
    from app.data import db as dbmod
    from app.web.accounts import get_auth_settings

    with dbmod.SessionLocal() as db:
        auth = get_auth_settings(db)
        auth.teams_enabled = True
        db.commit()

    resp = admin_client.get("/users")
    assert resp.status_code == 200
    assert "team-owned keys are not attributed to a user" in resp.text


def test_usage_daily_rollup_unit(gateway_client):
    """Direct function check: per-key sums, None bucket, window filter."""
    from app.data import db as dbmod
    from app.data.db import hash_api_key
    from app.data.models import ApiKey, UsageDaily, utcnow
    from app.stats import usage_daily_rollup

    with dbmod.SessionLocal() as db:
        k1 = ApiKey(label="r1", key_hash=hash_api_key("gw_rbu_1"),
                    key_prefix="gw_rbu", is_active=True)
        k2 = ApiKey(label="r2", key_hash=hash_api_key("gw_rbu_2"),
                    key_prefix="gw_rbu", is_active=True)
        db.add_all([k1, k2])
        db.flush()
        today = utcnow().date()
        old_day = today - timedelta(days=10)
        db.add_all([
            UsageDaily(day=today, api_key_id=k1.id, service="chat", model="m",
                       ok_count=4, deny_count=1, rate_limit_count=1,
                       tokens_in=100, tokens_out=20, watt_hours=0.11111,
                       cost_eur=0.011111),
            UsageDaily(day=today, api_key_id=k1.id, service="embed", model="e",
                       ok_count=1, tokens_in=10, tokens_out=2,
                       watt_hours=0.22222, cost_eur=0.022222),
            UsageDaily(day=today, api_key_id=k2.id, service="chat", model="m",
                       ok_count=2, tokens_in=50, tokens_out=5,
                       watt_hours=0.3, cost_eur=0.03),
            UsageDaily(day=today, api_key_id=None, service="chat", model="m",
                       ok_count=9, tokens_in=1, tokens_out=1),
            UsageDaily(day=old_day, api_key_id=k1.id, service="chat", model="m",
                       ok_count=999, tokens_in=999, tokens_out=999),
        ])
        db.commit()
        k1_id, k2_id = k1.id, k2.id

    with dbmod.SessionLocal() as db:
        since = today - timedelta(days=6)
        rollup = usage_daily_rollup(db, since_day=since)

    assert set(rollup.keys()) == {k1_id, k2_id, None}
    assert rollup[k1_id]["ok"] == 5  # 4 + 1, old row (999) outside window
    assert rollup[k1_id]["denies"] == 2  # deny + rate_limit summed
    assert rollup[k1_id]["tokens_in"] == 110
    assert rollup[k1_id]["tokens_out"] == 22
    assert rollup[k1_id]["watt_hours"] == 0.3333  # rounded to 4dp
    assert rollup[k1_id]["cost"] == 0.033333  # rounded to 6dp
    assert rollup[k2_id]["ok"] == 2
    assert rollup[None]["ok"] == 9  # ownerless/orphaned bucket
    assert rollup[None]["tokens_in"] == 1