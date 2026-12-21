"""Key access view: GET /keys/{id}/access partial + /me "Your access" panel.

The view renders what GET /v1/models computes for the same key (shared
primitives via app/web/access_view.py). Pinned here: grant filtering
(allowlists, parked sources), context rendering, alias resolution,
routing/limits block, permission boundary, and the /me counts.
"""

from __future__ import annotations

from tests.test_usage_api import _admin


def _seed_catalog(db, *specs):
    """specs: (model_id, kind, ctx_size|None) on the fixture's "chat" source."""
    from app.data.models import CatalogModel

    db.add_all(
        CatalogModel(
            source_name="chat", kind=kind, model_id=model_id,
            enabled=True, ctx_size=ctx,
        )
        for model_id, kind, ctx in specs
    )
    db.commit()


def _admin_key(db):
    from app.data.models import ApiKey

    return (
        db.query(ApiKey)
        .filter(ApiKey.owner_user_id == _admin(db).id)
        .order_by(ApiKey.id)
        .first()
    )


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
        key_prefix="gw_kav_",
        owner_user_id=owner_id,
        is_active=True,
    )
    db.add(key)
    db.commit()
    return key


def test_access_partial_renders_models_with_context(admin_client):
    from app.data import db as dbmod

    with dbmod.SessionLocal() as db:
        _seed_catalog(
            db,
            ("llama-3-8b", "chat", 4096),
            ("nomic-embed", "embed", None),
            ("whisper-x", "stt", None),
        )
        key_id = _admin_key(db).id

    resp = admin_client.get(f"/keys/{key_id}/access")
    assert resp.status_code == 200
    assert "Access ·" in resp.text
    # Unrestricted admin key → every enabled catalog model of granted sources,
    # all kinds (stt included — kinds=all like "what may I call at all").
    assert "llama-3-8b" in resp.text
    assert "nomic-embed" in resp.text
    assert "whisper-x" in resp.text
    # Context: per-request budget, comma-formatted; unknown → —
    assert "4,096 tok ctx" in resp.text
    assert "—" in resp.text
    # Source chip + honest ceiling label
    assert ">chat</span>" in resp.text
    assert "admin:" in resp.text
    # No aliases seeded → honest hint, not an empty table
    assert "No aliases configured" in resp.text


def test_access_partial_respects_model_allowlist(admin_client):
    from app.data import db as dbmod
    from app.data.models import ModelAllowlist, ServiceGrant

    with dbmod.SessionLocal() as db:
        _seed_catalog(db, ("model-a", "chat", 2048), ("model-b", "chat", 2048))
        u2 = _make_user(db, username="access-user2", email="a2@example.com")
        db.add(ServiceGrant(service="chat", user_id=u2.id))
        key = _make_key(db, label="restricted", plain="gw_kav_r1", owner_id=u2.id)
        db.add(ModelAllowlist(service="chat", model_name="model-a", api_key_id=key.id))
        db.commit()
        key_id = key.id

    # Admin may inspect another user's key (can_access_key → True for admins).
    resp = admin_client.get(f"/keys/{key_id}/access")
    assert resp.status_code == 200
    assert "model-a" in resp.text
    assert "model-b" not in resp.text
    assert "user:access-user2" in resp.text  # ceiling comes from the owner


def test_access_partial_excludes_parked_source(admin_client):
    from app.data import db as dbmod
    from app.data.models import BackendSource

    with dbmod.SessionLocal() as db:
        _seed_catalog(db, ("llama-3-8b", "chat", 4096))
        key_id = _admin_key(db).id

    assert "llama-3-8b" in admin_client.get(f"/keys/{key_id}/access").text

    with dbmod.SessionLocal() as db:
        src = (
            db.query(BackendSource)
            .filter(BackendSource.name == "chat")
            .first()
        )
        src.disabled = True
        db.commit()

    resp = admin_client.get(f"/keys/{key_id}/access")
    assert "llama-3-8b" not in resp.text  # parked → unroutable → not advertised


def test_access_partial_forbidden_for_other_user(admin_client):
    from app.data import db as dbmod

    with dbmod.SessionLocal() as db:
        _make_user(db, username="access-locked", email="al@example.com")
        key_id = _admin_key(db).id

    admin_client.post("/logout")
    resp = admin_client.post(
        "/login",
        data={"username": "access-locked", "password": "testpass123"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    resp = admin_client.get(f"/keys/{key_id}/access")
    assert resp.status_code == 403


def test_access_partial_grant_empty(admin_client):
    from app.data import db as dbmod

    with dbmod.SessionLocal() as db:
        _seed_catalog(db, ("model-a", "chat", 2048))
        u3 = _make_user(db, username="access-nogrant", email="ang@example.com")
        key = _make_key(db, label="no-grant", plain="gw_kav_ng", owner_id=u3.id)
        key_id = key.id

    resp = admin_client.get(f"/keys/{key_id}/access")
    assert resp.status_code == 200
    assert "No sources in your grant" in resp.text
    assert "model-a" not in resp.text  # no grant → nothing advertised


def test_access_partial_alias_resolution(admin_client):
    from app.data import db as dbmod
    from app.data.models import ModelAlias

    with dbmod.SessionLocal() as db:
        _seed_catalog(db, ("real-model", "chat", 8192))
        db.add(
            ModelAlias(
                alias_id="auto",
                target_model_id="real-model",
                description="Best overall",
                show_backend=True,
                enabled=True,
                kind="chat",
            )
        )
        db.commit()
        key_id = _admin_key(db).id

    resp = admin_client.get(f"/keys/{key_id}/access")
    assert "auto" in resp.text
    assert "→ real-model" in resp.text
    assert "8,192 tok ctx" in resp.text  # target context, from the catalog row
    assert "Best overall" in resp.text
    assert "(was " not in resp.text  # target live → no fleet-follow note


def test_access_partial_routing_and_limits(admin_client):
    from app.data import db as dbmod

    with dbmod.SessionLocal() as db:
        _seed_catalog(db, ("llama-3-8b", "chat", 4096))
        key = _admin_key(db)
        key.routing_strategy = "round_robin"
        key.daily_quota = 100
        key.rpm_limit = 30
        db.commit()
        key_id = key.id

    resp = admin_client.get(f"/keys/{key_id}/access")
    assert "Round-robin (rotate)" in resp.text
    assert "(platform default)" not in resp.text  # explicit key override
    assert "30 / ∅" in resp.text  # rpm / concurrency
    assert "100 / ∅" in resp.text  # daily quota / priority


def test_access_partial_routing_inherited_label(admin_client):
    from app.data import db as dbmod

    with dbmod.SessionLocal() as db:
        _seed_catalog(db, ("llama-3-8b", "chat", 4096))
        key_id = _admin_key(db).id

    resp = admin_client.get(f"/keys/{key_id}/access")
    # No key override → platform default (AuthSettings.routing_strategy).
    assert "Load-aware (least busy)" in resp.text
    assert "(platform default)" in resp.text


def test_me_access_panel_counts_match_partial(admin_client):
    from app.data import db as dbmod
    from app.data.models import ModelAlias

    with dbmod.SessionLocal() as db:
        _seed_catalog(
            db, ("llama-3-8b", "chat", 4096), ("nomic-embed", "embed", None)
        )
        db.add(
            ModelAlias(
                alias_id="auto", target_model_id="llama-3-8b",
                enabled=True, kind="chat",
            )
        )
        db.commit()
        key_id = _admin_key(db).id

    resp = admin_client.get("/me")
    assert resp.status_code == 200
    assert "Your access" in resp.text
    # Counts come from the same helper as the partial → cannot diverge.
    assert "2 models · 1 aliases" in resp.text
    assert f"/keys?access={key_id}" in resp.text

    partial = admin_client.get(f"/keys/{key_id}/access")
    assert "llama-3-8b" in partial.text
    assert "nomic-embed" in partial.text
    assert "→ llama-3-8b" in partial.text  # alias resolves to the real target


def test_me_access_panel_hidden_without_keys(admin_client):
    from app.data import db as dbmod

    with dbmod.SessionLocal() as db:
        _make_user(db, username="access-ghost", email="ag@example.com")

    admin_client.post("/logout")
    resp = admin_client.post(
        "/login",
        data={"username": "access-ghost", "password": "testpass123"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    resp = admin_client.get("/me")
    assert resp.status_code == 200
    # Keyless users get the connect panel; the access panel stays hidden.
    assert "No keys yet" in resp.text
    assert "Your access" not in resp.text


def test_keys_page_offers_access_button(admin_client):
    resp = admin_client.get("/keys")
    assert resp.status_code == 200
    assert "data-key-access" in resp.text
    assert "/keys?access=" in resp.text


def test_access_view_unit(gateway_client):
    """Direct helper check: services, kind groups, ctx, summary counts."""
    from app.data import db as dbmod
    from app.data.backends import upsert_source
    from app.data.db import hash_api_key
    from app.data.models import ApiKey, CatalogModel
    from app.web.access_view import key_access_context, keys_access_summary

    with dbmod.SessionLocal() as db:
        upsert_source(db, name="chat", kind="chat", address="127.0.0.1:9", is_default=True)
        db.add(
            CatalogModel(
                source_name="chat", kind="chat", model_id="m1",
                enabled=True, ctx_size=2048,
            )
        )
        k = ApiKey(label="u", key_hash=hash_api_key("gw_av_1"),
                   key_prefix="gw_av", is_active=True)
        db.add(k)
        db.commit()
        k_id = k.id

    with dbmod.SessionLocal() as db:
        key = db.get(ApiKey, k_id)
        ctx = key_access_context(db, key)
        # The dev shell may export *_SOURCE vars → first-boot seeds extra
        # sources into a fresh test DB; only assert our own source is present.
        assert "chat" in ctx["services"]
        assert ctx["grant_empty"] is False
        assert ctx["model_total"] == 1
        assert ctx["model_groups"][0][0] == "chat"
        assert ctx["model_groups"][0][1][0]["ctx"] == 2048
        assert ctx["aliases"] == []
        # Ownerless legacy key → unrestricted ceiling, honest label.
        assert ctx["ceiling_label"] == "legacy"
        summary = keys_access_summary(db, [key])
        assert summary[0]["model_count"] == 1
        assert summary[0]["alias_count"] == 0