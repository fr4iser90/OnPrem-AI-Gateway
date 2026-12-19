"""PR 7 — quota warn thresholds (50/80/100) + per-user email opt-in.

Threshold semantics: the highest crossed threshold drives the message; the
webhook cooldown stays per message, the mail cooldown keys on label+threshold
so a user climbing 80 → 95 % gets one notice per tier, not one per request.
Legacy installs (empty list) keep firing at their single stored quota_warn_pct.
"""

from __future__ import annotations

import httpx
import pytest

from app.audit import _quota_mail_plan, _quota_thresholds, check_quota_alert
from app.data.models import AlertConfig, SmtpConfig, WebUser
from tests.constants import BOOTSTRAP_USER


def _session():
    from app.data import db as dbmod

    return dbmod.SessionLocal()


@pytest.fixture(autouse=True)
def _fresh_cooldowns(monkeypatch):
    """Isolate the in-memory alert cooldowns between tests."""
    import app.audit as audit_mod

    monkeypatch.setattr(audit_mod, "_last_alert", {})


def _seed_alert_cfg(db, *, pcts="", pct=80, url="http://127.0.0.1:9/hook"):
    cfg = db.query(AlertConfig).first()
    if cfg is None:
        cfg = AlertConfig()
        db.add(cfg)
    cfg.enabled = True
    cfg.alert_on_quota = True
    cfg.webhook_url = url
    cfg.quota_warn_pcts = pcts
    cfg.quota_warn_pct = pct
    db.commit()
    return cfg


def _patch_pct(monkeypatch, value):
    from app.auth.rate_limit import rate_limiter

    monkeypatch.setattr(rate_limiter, "quota_usage_pct", lambda **kw: value)


def _capture_posts(monkeypatch):
    captured: list[dict] = []
    monkeypatch.setattr(
        httpx, "post", lambda url, **kw: captured.append(kw.get("json") or {})
    )
    return captured


# --- threshold parsing -------------------------------------------------------


def test_thresholds_parsing_and_legacy_fallback(gateway_client):
    with _session() as db:
        fresh = AlertConfig()  # model default list for new installs
        db.add(fresh)
        db.commit()
        assert fresh.quota_warn_pcts == "50,80,100"
        assert _quota_thresholds(fresh) == [50, 80, 100]

        # Garbage parts / out-of-range dropped, list sorted, deduped.
        messy = AlertConfig(quota_warn_pcts="100,50,80,abc,0,101,50")
        db.add(messy)
        db.commit()
        assert _quota_thresholds(messy) == [50, 80, 100]

        # Empty list → legacy single knob kept as-is (existing installs).
        legacy = AlertConfig(quota_warn_pcts="", quota_warn_pct=65)
        db.add(legacy)
        db.commit()
        assert _quota_thresholds(legacy) == [65]

        assert _quota_thresholds(None) == [80]


# --- webhook firing ----------------------------------------------------------


def test_check_quota_alert_fires_on_highest_crossed(gateway_client, monkeypatch):
    captured = _capture_posts(monkeypatch)
    with _session() as db:
        _seed_alert_cfg(db, pcts="50,80,100")

    _patch_pct(monkeypatch, 85.0)
    with _session() as db:
        check_quota_alert(
            db, key_id=1, team_id=None, key_q=100, team_q=None, label="t1"
        )
    assert len(captured) == 1
    assert "warn ≥80%" in captured[0]["text"]
    assert "usage=85%" in captured[0]["text"]

    # Below every threshold → silence.
    _patch_pct(monkeypatch, 45.0)
    with _session() as db:
        check_quota_alert(
            db, key_id=1, team_id=None, key_q=100, team_q=None, label="t1"
        )
    assert len(captured) == 1

    # Fully used quota → the 100 tier fires (different message → new cooldown).
    _patch_pct(monkeypatch, 100.0)
    with _session() as db:
        check_quota_alert(
            db, key_id=1, team_id=None, key_q=100, team_q=None, label="t2"
        )
    assert len(captured) == 2
    assert "warn ≥100%" in captured[1]["text"]


def test_legacy_single_threshold_still_gates(gateway_client, monkeypatch):
    captured = _capture_posts(monkeypatch)
    with _session() as db:
        _seed_alert_cfg(db, pcts="", pct=80)

    _patch_pct(monkeypatch, 70.0)
    with _session() as db:
        check_quota_alert(
            db, key_id=1, team_id=None, key_q=100, team_q=None, label="t1"
        )
    assert len(captured) == 0

    _patch_pct(monkeypatch, 85.0)
    with _session() as db:
        check_quota_alert(
            db, key_id=1, team_id=None, key_q=100, team_q=None, label="t1"
        )
    assert len(captured) == 1
    assert "warn ≥80%" in captured[0]["text"]


# --- per-user mail opt-in ----------------------------------------------------


def _seed_mail_world(db, *, notify=True, smtp_on=True, email="mail-user@example.com"):
    user = WebUser(
        username="mail-user",
        email=email,
        password_hash="x",
        notify_quota_email=notify,
    )
    db.add(user)
    # Startup seeds a disabled singleton row — get_smtp() reads .first(),
    # so configure THAT row instead of adding a second one.
    smtp = db.query(SmtpConfig).first()
    if smtp is None:
        smtp = SmtpConfig()
        db.add(smtp)
    smtp.enabled = smtp_on
    smtp.host = "smtp.example:587"
    smtp.port = 587
    smtp.from_email = "gw@example.com"
    smtp.public_base_url = "https://ai.example.com"
    db.commit()
    return user, smtp


def test_quota_mail_plan_opt_in_and_cooldown(gateway_client):
    msg = "key=k1 usage=85% of daily quota (warn ≥80%)"
    with _session() as db:
        user, _smtp = _seed_mail_world(db)
        uid = user.id

        plan = _quota_mail_plan(db, user_id=uid, label="k1", message=msg, threshold=80)
        assert plan is not None
        to_email, subject, body = plan
        assert to_email == "mail-user@example.com"
        assert "quota warning" in subject
        assert "85%" in body

        # Same label+threshold inside the cooldown → silent.
        assert _quota_mail_plan(db, user_id=uid, label="k1", message=msg, threshold=80) is None
        # A different tier is a fresh notice even while still above 80.
        assert _quota_mail_plan(db, user_id=uid, label="k1", message=msg, threshold=100) is not None

        # Opt-out flag → nothing.
        user.notify_quota_email = False
        db.commit()
        assert _quota_mail_plan(db, user_id=uid, label="k2", message=msg, threshold=50) is None
        user.notify_quota_email = True
        db.commit()

        # SMTP not ready → nothing.
        _smtp.enabled = False
        db.commit()
        assert _quota_mail_plan(db, user_id=uid, label="k3", message=msg, threshold=50) is None

        # No owner (platform admin keys) → nothing.
        assert _quota_mail_plan(db, user_id=None, label="k", message=msg, threshold=50) is None


# --- web UI ------------------------------------------------------------------


def test_me_notifications_opt_in_roundtrip(admin_client):
    from app.data import db as dbmod

    resp = admin_client.get("/me")
    assert resp.status_code == 200
    assert "Notifications" in resp.text
    assert "No email on file" in resp.text  # hint instead of a dead form

    with dbmod.SessionLocal() as db:
        admin = db.query(WebUser).filter(WebUser.username == BOOTSTRAP_USER).first()
        admin.email = "admin@example.com"
        smtp = db.query(SmtpConfig).first() or SmtpConfig()
        smtp.enabled = True
        smtp.host = "smtp.example:587"
        smtp.from_email = "gw@example.com"
        smtp.public_base_url = "https://ai.example.com"
        db.add(smtp)
        db.commit()

    resp = admin_client.get("/me")
    assert 'name="notify_quota_email"' in resp.text
    assert "admin@example.com" in resp.text

    resp = admin_client.post(
        "/me/notify", data={"notify_quota_email": "on"}, follow_redirects=False
    )
    assert resp.status_code == 303
    with dbmod.SessionLocal() as db:
        admin = db.query(WebUser).filter(WebUser.username == BOOTSTRAP_USER).first()
        assert admin.notify_quota_email is True

    admin_client.post("/me/notify", data={}, follow_redirects=False)
    with dbmod.SessionLocal() as db:
        admin = db.query(WebUser).filter(WebUser.username == BOOTSTRAP_USER).first()
        assert admin.notify_quota_email is False


def test_alerts_form_saves_threshold_list(admin_client):
    from app.data import db as dbmod

    page = admin_client.get("/alerts")
    assert page.status_code == 200
    assert 'name="quota_warn_pcts"' in page.text

    resp = admin_client.post(
        "/alerts",
        data={
            "webhook_url": "http://127.0.0.1:9/hook",
            "enabled": "on",
            "alert_on_quota": "on",
            "quota_warn_pcts": "100,50,80,abc",
            "quota_warn_pct": "77",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    with dbmod.SessionLocal() as db:
        cfg = db.query(AlertConfig).first()
        assert cfg.quota_warn_pcts == "50,80,100"  # sanitized + sorted
        assert cfg.quota_warn_pct == 77

    # Garbage list → empty (legacy knob in effect); missing legacy field
    # keeps the stored value instead of resetting to 80.
    admin_client.post(
        "/alerts", data={"quota_warn_pcts": "abc"}, follow_redirects=False
    )
    with dbmod.SessionLocal() as db:
        cfg = db.query(AlertConfig).first()
        assert cfg.quota_warn_pcts == ""
        assert cfg.quota_warn_pct == 77


# --- migration ---------------------------------------------------------------


def test_migration_adds_pr7_columns(tmp_path):
    from sqlalchemy import create_engine, inspect, text

    from app.data.db import _ensure_columns

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE alert_config (id INTEGER PRIMARY KEY, "
                "webhook_url TEXT, enabled BOOLEAN DEFAULT 0, "
                "alert_on_quota BOOLEAN DEFAULT 1, quota_warn_pct INTEGER DEFAULT 80)"
            )
        )
        conn.execute(text("INSERT INTO alert_config (id) VALUES (1)"))
        conn.execute(
            text(
                "CREATE TABLE web_users (id INTEGER PRIMARY KEY, "
                "username VARCHAR(128), password_hash VARCHAR(255))"
            )
        )
        conn.execute(
            text("INSERT INTO web_users (id, username, password_hash) "
                 "VALUES (1, 'old', 'x')")
        )

    _ensure_columns(engine)

    a_cols = {c["name"] for c in inspect(engine).get_columns("alert_config")}
    u_cols = {c["name"] for c in inspect(engine).get_columns("web_users")}
    assert "quota_warn_pcts" in a_cols
    assert "notify_quota_email" in u_cols

    with engine.connect() as conn:
        (pcts,) = conn.execute(
            text("SELECT quota_warn_pcts FROM alert_config WHERE id = 1")
        ).one()
        (notify,) = conn.execute(
            text("SELECT notify_quota_email FROM web_users WHERE id = 1")
        ).one()
    # Existing installs keep legacy behavior until an admin saves a list.
    assert pcts == ""
    assert not notify