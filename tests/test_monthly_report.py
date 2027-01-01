"""Monthly usage report: windowing, per-key aggregation, opt-in + dedupe, mail.

Covers the admin opt-in e-mail pipeline (AuthSettings.monthly_usage_report):
calendar-window selection, UsageDaily rollup with frozen cost snapshots,
plain-text rendering, the scheduled-send gate (1st of month, YYYYMM marker)
and the manual /smtp send path (recipients = platform admins with email).
"""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from app import monthly_report as mr
from app.data import db as dbmod
from app.data.models import ApiKey, UsageDaily, WebUser
from app.mailer import MailError
from tests.constants import BOOTSTRAP_USER

REPORT_KEY_LABEL = "report-test-key"


def _seed_key_and_rows():
    """One admin-owned key with two models in November 2026 + a Dec row."""
    with dbmod.SessionLocal() as db:
        admin = db.query(WebUser).filter(WebUser.username == BOOTSTRAP_USER).first()
        admin.email = admin.email or "admin@example.test"
        key = ApiKey(
            label=REPORT_KEY_LABEL,
            key_hash="gw_report_seed",
            key_prefix="gw_rep",
            owner_user_id=admin.id,
            is_active=True,
        )
        db.add(key)
        db.flush()
        rows = [
            # (day, model, ok, deny, rate_limit, tokens_in, wh, cost)
            (date(2026, 11, 2), "m-a", 5, 0, 0, 10, 0.5, 0.010),
            (date(2026, 11, 3), "m-a", 3, 0, 0, 6, 0.1, 0.002),
            (date(2026, 11, 3), "m-b", 2, 0, 0, 4, 0.2, 0.004),
            (date(2026, 11, 4), "m-a", 0, 2, 3, 0, 0.0, 0.0),
            (date(2026, 12, 5), "m-a", 7, 0, 0, 14, 0.7, 0.020),
        ]
        # Manual sends report the current month through today, so a manual-send
        # test needs a row inside *that* window on any run date. Fixed dates
        # alone made this suite a December-2026 time bomb.
        today = date.today()
        if today not in {d for d, *_ in rows}:
            rows.append((today, "m-a", 1, 0, 0, 2, 0.1, 0.002))
        for day, model, ok, deny, rate, tin, wh, cost in rows:
            db.add(
                UsageDaily(
                    day=day,
                    team_id=None,
                    api_key_id=key.id,
                    team_name="",
                    key_label=REPORT_KEY_LABEL,
                    service="chat",
                    model=model,
                    ok_count=ok,
                    deny_count=deny,
                    rate_limit_count=rate,
                    tokens_in=tin,
                    tokens_out=ok * 2,
                    watt_hours=wh,
                    cost_eur=cost,
                )
            )
        db.commit()
        return key.id, admin.id


def _db():
    db = dbmod.SessionLocal()
    return db


# --- windowing ---


def test_report_window_previous_and_current():
    now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
    start, end, label = mr.report_window(previous=True, now=now)
    assert (start, end) == (date(2026, 11, 1), date(2026, 11, 30))
    assert label == "November 2026"
    start, end, label = mr.report_window(previous=False, now=now)
    assert (start, end) == (date(2026, 12, 1), date(2026, 12, 24))
    assert "December 2026" in label and "24.12.2026" in label


# --- aggregation + rendering ---


def test_build_report_aggregates_and_top_models(admin_client):
    _seed_key_and_rows()
    db = _db()
    try:
        rep = mr.build_report(
            db, start_day=date(2026, 11, 1), end_day=date(2026, 11, 30), label="November 2026"
        )
    finally:
        db.close()
    assert len(rep["rows"]) == 1
    row = rep["rows"][0]
    assert row["ok"] == 10
    assert row["denies"] == 2
    assert row["rate_limited"] == 3
    assert row["tokens_in"] == 20
    assert row["tokens_out"] == 20
    assert row["watt_hours"] == pytest.approx(0.8, abs=1e-6)
    assert row["cost"] == pytest.approx(0.016, abs=1e-6)
    assert [m for m, _n in row["top_models"]] == ["m-a", "m-b"]
    assert row["owner_name"] == BOOTSTRAP_USER
    assert rep["totals"]["ok"] == 10
    assert rep["totals"]["denies"] == 2
    assert rep["totals"]["rate_limited"] == 3
    # December row must stay outside the November window.
    assert rep["totals"]["cost"] < 0.02


def test_render_report_text_covers_rows_totals_mix(admin_client):
    _seed_key_and_rows()
    db = _db()
    try:
        rep = mr.build_report(
            db, start_day=date(2026, 11, 1), end_day=date(2026, 11, 30), label="November 2026"
        )
    finally:
        db.close()
    text = mr.render_report_text(rep)
    assert REPORT_KEY_LABEL in text
    assert BOOTSTRAP_USER in text
    assert "Totals:" in text
    assert "Metering mix:" in text
    assert "m-a (8)" in text
    # denied and rate-limited are reported separately, per key and in totals
    assert "10 ok / 2 denied / 3 rate-limited" in text
    assert "2 denied / 3 rate-limited" in text
    # sub-kWh energy stays in Wh
    assert "0.80 Wh" in text


def test_format_energy_switches_at_kwh():
    from app.cost import format_energy

    assert format_energy(999.9) == "999.9 Wh"
    assert format_energy(1000) == "1.000 kWh"
    assert format_energy(11707.585) == "11.708 kWh"
    assert format_energy(None) == "—"


# --- scheduled gate + dedupe ---


def test_report_due_gate(admin_client):
    db = _db()
    try:
        from app.web.accounts import get_auth_settings

        auth = get_auth_settings(db)
        auth.monthly_usage_report = False
        db.commit()
        now = datetime(2026, 12, 1, 7, 0, tzinfo=timezone.utc)
        assert mr.report_due(db, now) is False
        auth.monthly_usage_report = True
        db.commit()
        assert mr.report_due(db, datetime(2026, 12, 2, 7, 0, tzinfo=timezone.utc)) is False
        assert mr.report_due(db, datetime(2026, 12, 1, 5, 0, tzinfo=timezone.utc)) is False
        assert mr.report_due(db, now) is True
        auth.monthly_report_last_sent = 202612
        db.commit()
        assert mr.report_due(db, now) is False
    finally:
        db.close()


def test_send_monthly_disabled_and_already_sent(admin_client):
    db = _db()
    try:
        from app.web.accounts import get_auth_settings

        auth = get_auth_settings(db)
        auth.monthly_usage_report = False
        db.commit()
        assert mr.send_monthly_report(db, manual=False) == (0, "disabled")
        auth.monthly_usage_report = True
        now = datetime.now(timezone.utc)
        auth.monthly_report_last_sent = now.year * 100 + now.month
        db.commit()
        assert mr.send_monthly_report(db, manual=False) == (0, "already-sent")
    finally:
        db.close()


# --- manual send path ---


def test_manual_send_raises_without_smtp(admin_client, monkeypatch):
    db = _db()
    try:
        admin = db.query(WebUser).filter(WebUser.username == BOOTSTRAP_USER).first()
        admin.email = "admin@example.test"
        from app.web.accounts import get_auth_settings

        auth = get_auth_settings(db)
        auth.monthly_usage_report = True
        db.commit()
    finally:
        db.close()
    monkeypatch.setattr(
        mr, "send_mail", lambda *a, **k: pytest.fail("must not send without SMTP")
    )
    db = _db()
    try:
        with pytest.raises(MailError):
            mr.send_monthly_report(db, manual=True)
    finally:
        db.close()


def test_manual_send_mails_admins(admin_client, monkeypatch):
    _seed_key_and_rows()
    db = _db()
    try:
        from app.web.accounts import get_auth_settings

        auth = get_auth_settings(db)
        auth.monthly_usage_report = True
        db.commit()
    finally:
        db.close()

    sent: list[dict] = []

    def fake_send(db_, *, to_email, subject, body_text):
        sent.append({"to": to_email, "subject": subject, "body": body_text})

    monkeypatch.setattr(mr, "send_mail", fake_send)
    monkeypatch.setattr(mr, "smtp_ready", lambda cfg: True)
    resp = admin_client.post("/smtp/monthly-report/send", follow_redirects=False)
    assert resp.status_code == 303
    assert len(sent) == 1
    assert sent[0]["to"] == "admin@example.test"
    assert "usage report" in sent[0]["subject"]
    assert REPORT_KEY_LABEL in sent[0]["body"]
    # Manual send must not consume the scheduled marker.
    db = _db()
    try:
        from app.web.accounts import get_auth_settings

        assert get_auth_settings(db).monthly_report_last_sent == 0
    finally:
        db.close()


def test_smtp_save_persists_flag(admin_client):
    db = _db()
    try:
        from app.web.accounts import get_auth_settings

        auth = get_auth_settings(db)
        auth.monthly_usage_report = False
        db.commit()
    finally:
        db.close()
    resp = admin_client.post(
        "/smtp", data={"monthly_usage_report": "on"}, follow_redirects=False
    )
    assert resp.status_code == 303
    db = _db()
    try:
        from app.web.accounts import get_auth_settings

        assert get_auth_settings(db).monthly_usage_report is True
    finally:
        db.close()
    resp = admin_client.post("/smtp", data={}, follow_redirects=False)
    assert resp.status_code == 303
    db = _db()
    try:
        from app.web.accounts import get_auth_settings

        assert get_auth_settings(db).monthly_usage_report is False
    finally:
        db.close()


def _set_flag(value: bool) -> None:
    db = _db()
    try:
        from app.web.accounts import get_auth_settings

        auth = get_auth_settings(db)
        auth.monthly_usage_report = value
        db.commit()
    finally:
        db.close()


def test_privacy_pages_disclose_report_when_on(admin_client):
    _set_flag(True)
    body = admin_client.get("/privacy").text
    assert "Monthly usage report" in body
    assert "platform admins receive one e-mail per month" in body
    legal = admin_client.get("/legal/privacy").text
    assert "Kosten- und Energieüberwachung" in legal
    assert "cost and energy monitoring" in legal
    assert "monatlich" in legal.lower() or "monthly" in legal.lower()


def test_privacy_pages_hide_report_when_off(admin_client):
    _set_flag(False)
    body = admin_client.get("/privacy").text
    assert "Off — no usage data is sent by e-mail" in body
    assert "receive one e-mail per month" not in body
    legal = admin_client.get("/legal/privacy").text
    assert "Kosten- und Energieüberwachung" not in legal
    assert "cost and energy monitoring" not in legal