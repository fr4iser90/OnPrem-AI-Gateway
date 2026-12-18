"""Cost engine (0.4 PR 1) — formula, rounding, tariff snapshot, settings save."""

from __future__ import annotations

import pytest

from app.cost import (
    CURRENCIES,
    DEFAULT_PRICE_PER_KWH,
    MAX_PRICE_PER_KWH,
    clamp_price_per_kwh,
    currency_symbol,
    estimate_cost,
    format_money,
    normalize_currency,
    price_snapshot,
)
from tests.constants import BOOTSTRAP_PASSWORD, BOOTSTRAP_USER


class TestEstimateCost:
    def test_formula_wh_to_currency(self):
        assert estimate_cost(34.0, 0.30) == pytest.approx(0.0102)

    def test_zero_watt_hours_is_zero_not_missing(self):
        assert estimate_cost(0.0, 0.30) == 0.0

    def test_missing_measurement_is_none(self):
        assert estimate_cost(None, 0.30) is None

    def test_negative_wh_is_none(self):
        assert estimate_cost(-5.0, 0.30) is None

    def test_negative_price_clamped_to_zero(self):
        assert estimate_cost(10.0, -1.0) == 0.0


class TestFormatMoney:
    def test_sub_cent_gets_four_places(self):
        assert format_money(0.0034, "EUR") == "€0.0034"

    def test_cent_and_up_get_two_places(self):
        assert format_money(0.01, "EUR") == "€0.01"
        assert format_money(1.5, "EUR") == "€1.50"

    def test_none_renders_dash_not_zero(self):
        assert format_money(None) == "—"

    def test_symbols(self):
        assert format_money(2.0, "USD") == "$2.00"
        assert format_money(2.0, "CHF") == "CHF2.00"

    def test_unknown_currency_falls_back_to_eur(self):
        assert format_money(1.0, "XYZ") == "€1.00"

    def test_negative(self):
        assert format_money(-0.5) == "-€0.50"


class TestCurrencyAndPrice:
    def test_normalize_case_and_whitespace(self):
        assert normalize_currency(" eur ") == "EUR"

    def test_normalize_unknown_falls_back(self):
        assert normalize_currency("BTC") == "EUR"

    def test_all_currencies_have_symbols(self):
        for code in CURRENCIES:
            assert currency_symbol(code)

    def test_clamp_valid(self):
        assert clamp_price_per_kwh("0.35") == 0.35

    def test_clamp_garbage_falls_back_to_default(self):
        assert clamp_price_per_kwh("abc") == DEFAULT_PRICE_PER_KWH
        assert clamp_price_per_kwh(None) == DEFAULT_PRICE_PER_KWH
        assert clamp_price_per_kwh(float("nan")) == DEFAULT_PRICE_PER_KWH

    def test_clamp_bounds(self):
        assert clamp_price_per_kwh("-2") == 0.0
        assert clamp_price_per_kwh("999") == MAX_PRICE_PER_KWH


class TestPriceSnapshot:
    def test_reads_auth_fields(self):
        class Auth:
            price_per_kwh = 0.35
            currency = "USD"
            pricing_version = 3

        assert price_snapshot(Auth()) == (0.35, "USD", 3)

    def test_missing_fields_fall_back(self):
        class Auth:
            pass

        assert price_snapshot(Auth()) == (DEFAULT_PRICE_PER_KWH, "EUR", 1)


def test_migration_adds_pricing_columns_with_defaults(tmp_path):
    """Old installs gain the new columns via _ensure_columns, existing rows get defaults."""
    from sqlalchemy import create_engine, inspect, text

    from app.data.db import _ensure_columns

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE auth_settings ("
                "id INTEGER PRIMARY KEY, retention_days INTEGER DEFAULT 30)"
            )
        )
        conn.execute(text("INSERT INTO auth_settings (id) VALUES (1)"))

    _ensure_columns(engine)

    cols = {c["name"] for c in inspect(engine).get_columns("auth_settings")}
    assert {
        "cost_display_enabled",
        "currency",
        "price_per_kwh",
        "pricing_version",
    } <= cols
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT cost_display_enabled, currency, price_per_kwh, pricing_version "
                "FROM auth_settings WHERE id = 1"
            )
        ).one()
    assert tuple(row) == (0, "EUR", 0.3, 1)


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

    with dbmod.SessionLocal() as db:
        upsert_source(db, name="chat", kind="chat", address="127.0.0.1:9", is_default=True)
        admin = db.query(WebUser).filter(WebUser.username == BOOTSTRAP_USER).first()
        db.add(
            ApiKey(
                label="wizard-done",
                key_hash=hash_api_key("gw_cost_wizard_key"),
                key_prefix="gw_cost",
                owner_user_id=admin.id if admin else None,
                is_active=True,
            )
        )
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


def _auth_settings():
    from app.data import db as dbmod
    from app.data.models import AuthSettings

    with dbmod.SessionLocal() as db:
        return db.query(AuthSettings).first()


def test_settings_usage_page_renders(admin_client):
    resp = admin_client.get("/settings/usage")
    assert resp.status_code == 200
    assert 'name="price_per_kwh"' in resp.text
    assert 'action="/settings/usage"' in resp.text


def test_save_tariff_bumps_pricing_version(admin_client):
    before = _auth_settings().pricing_version
    resp = admin_client.post(
        "/settings/usage",
        data={"cost_display_enabled": "on", "currency": "EUR", "price_per_kwh": "0.35"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    auth = _auth_settings()
    assert auth.cost_display_enabled is True
    assert auth.price_per_kwh == 0.35
    assert auth.currency == "EUR"
    assert auth.pricing_version == before + 1


def test_same_tariff_does_not_bump_version(admin_client):
    data = {"cost_display_enabled": "on", "currency": "EUR", "price_per_kwh": "0.35"}
    admin_client.post("/settings/usage", data=data, follow_redirects=False)
    version = _auth_settings().pricing_version
    # Same values again (e.g. toggling the checkbox) must not mark a tariff change.
    admin_client.post("/settings/usage", data=data, follow_redirects=False)
    assert _auth_settings().pricing_version == version


def test_currency_change_bumps_version(admin_client):
    before = _auth_settings().pricing_version
    resp = admin_client.post(
        "/settings/usage",
        data={"cost_display_enabled": "on", "currency": "usd", "price_per_kwh": "0.30"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    auth = _auth_settings()
    assert auth.currency == "USD"  # normalized
    assert auth.pricing_version == before + 1


def test_garbage_price_falls_back_to_default(admin_client):
    resp = admin_client.post(
        "/settings/usage",
        data={"cost_display_enabled": "", "currency": "EUR", "price_per_kwh": "abc"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    auth = _auth_settings()
    assert auth.price_per_kwh == DEFAULT_PRICE_PER_KWH
    assert auth.cost_display_enabled is False


def test_usage_settings_save_writes_audit(admin_client):
    from app.data import db as dbmod
    from app.data.models import AuditLog

    admin_client.post(
        "/settings/usage",
        data={"cost_display_enabled": "on", "currency": "EUR", "price_per_kwh": "0.40"},
        follow_redirects=False,
    )
    with dbmod.SessionLocal() as db:
        entry = (
            db.query(AuditLog)
            .filter(AuditLog.action == "settings.usage")
            .order_by(AuditLog.id.desc())
            .first()
        )
    assert entry is not None
    assert "price=0.4" in entry.detail