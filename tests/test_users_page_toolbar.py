"""Users page: list toolbar, add-people jump, usage empty-row collapse.

Markup invariants the client-side JS relies on: filter + hide-disabled
controls with the row activity tag they filter on, the add-people jump
button + panel target, the usage tbody collapse class with per-row
empty tags and the toggle button count. Teams mode must not render the
per-user list controls (grants live on Teams)."""

from __future__ import annotations


def _seed_extra_user_and_usage():
    """One disabled extra user (no usage) + budget on admin so the usage
    table renders with a mix of data and empty rows."""
    from app.data import db as dbmod
    from app.data.db import hash_password
    from app.data.models import ApiKey, UsageDaily, WebUser, utcnow
    from tests.constants import BOOTSTRAP_USER

    with dbmod.SessionLocal() as db:
        admin = (
            db.query(WebUser)
            .filter(WebUser.username == BOOTSTRAP_USER)
            .first()
        )
        assert admin is not None
        admin.pool_limit = 1000
        admin.pool_used = 500.0
        key = (
            db.query(ApiKey)
            .filter(ApiKey.owner_user_id == admin.id)
            .order_by(ApiKey.id)
            .first()
        )
        assert key is not None
        db.add(UsageDaily(day=utcnow().date(), api_key_id=key.id,
                          key_label=key.label, service="chat", model="m",
                          ok_count=1, tokens_in=5, tokens_out=2))
        db.add(WebUser(username="zed", email="zed@example.test",
                       password_hash=hash_password("testpass123"),
                       is_active=False))
        db.commit()


def test_users_page_toolbar_and_usage_collapse_hooks(admin_client):
    _seed_extra_user_and_usage()
    page = admin_client.get("/users")
    assert page.status_code == 200
    text = page.text
    # list toolbar controls the filter JS binds to
    assert 'id="user-filter"' in text
    assert 'id="hide-disabled"' in text
    # rows carry the activity tag the hide-disabled filter reads
    assert 'data-user-active="1"' in text
    assert 'data-user-active="0"' in text
    # add-people jump button + its panel target
    assert 'id="add-people-jump"' in text
    assert 'id="add-people-panel"' in text
    # usage table: collapsed tbody, empty rows tagged, toggle with count
    assert 'id="usage-tbody" class="usage-hide-empty"' in text
    assert "usage-row-empty" in text
    assert 'id="usage-show-all"' in text
    assert "Show all users (1 without usage)" in text
    # compact budget pill (full values stay in the title tooltip)
    assert "500/1k" in text
    assert "500 / 1,000 tok" in text


def test_users_toolbar_controls_absent_in_teams_mode(admin_client):
    from app.data import db as dbmod
    from app.web.accounts import get_auth_settings

    _seed_extra_user_and_usage()
    with dbmod.SessionLocal() as db:
        get_auth_settings(db).teams_enabled = True
        db.commit()

    page = admin_client.get("/users")
    assert page.status_code == 200
    text = page.text
    assert 'id="user-filter"' not in text
    assert 'id="hide-disabled"' not in text
    assert 'id="add-people-jump"' not in text
    assert 'id="add-people-panel"' not in text