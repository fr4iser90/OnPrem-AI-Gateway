"""Service disable/enable — parked sources stay configured but leave
routing, fleet health, catalog sync and /v1/models visibility.

Toggle guard: the last active source cannot be deactivated (flash error).
"""

from __future__ import annotations


def _session():
    from app.data import db as dbmod

    return dbmod.SessionLocal()


def _add_source(db, name, *, kind="chat", address="10.1.2.3:8080", disabled=False):
    from app.data.models import BackendSource

    src = BackendSource(name=name, kind=kind, address=address, disabled=disabled)
    db.add(src)
    db.commit()
    return src.id


def _add_catalog(db, source_name, model_id):
    from app.data.models import CatalogModel

    db.add(CatalogModel(source_name=source_name, model_id=model_id, kind="chat"))
    db.commit()


# --- routing ------------------------------------------------------------------


def test_resolve_source_skips_disabled(gateway_client):
    from app.data.backends import resolve_source_for_kind

    with _session() as db:
        _add_source(db, "box-a")
        _add_source(db, "box-b", disabled=True)
        _add_catalog(db, "box-a", "shared-model")
        _add_catalog(db, "box-b", "shared-model")

        pick = resolve_source_for_kind(db, "chat", model="shared-model")
        assert pick is not None and pick.name == "box-a"

        # Park box-a too → nothing routable, even though catalog rows exist.
        from app.data.models import BackendSource

        for s in db.query(BackendSource).all():
            s.disabled = True
        db.commit()
        assert resolve_source_for_kind(db, "chat", model="shared-model") is None

        # Re-activate → routes again.
        a = db.query(BackendSource).filter(BackendSource.name == "box-a").first()
        a.disabled = False
        db.commit()
        pick = resolve_source_for_kind(db, "chat", model="shared-model")
        assert pick is not None and pick.name == "box-a"


def test_default_source_for_kind_skips_disabled(gateway_client):
    from app.data.backends import default_source_for_kind

    with _session() as db:
        _add_source(db, "def-box", disabled=True)
        assert default_source_for_kind(db, "chat") is None or (
            default_source_for_kind(db, "chat").name != "def-box"
        )


# --- fleet health -------------------------------------------------------------


def test_probe_all_skips_disabled(gateway_client):
    from app.data.backends import upsert_source
    from app.data.probe import probe_all

    with _session() as db:
        # Seed the active source explicitly — never rely on the env
        # first-boot seeding: dev shells export *_SOURCE (the seed then
        # creates a "chat" source), CI does not, and gateway_client seeds
        # nothing itself.
        upsert_source(db, name="chat", kind="chat", address="127.0.0.1:9")
        db.commit()
        # 127.0.0.1:1 refuses instantly — a probe attempt would be obvious.
        _add_source(db, "parked-box", address="127.0.0.1:1", disabled=True)
        statuses = probe_all(db)

    names = {s.service for s in statuses}
    assert "parked-box" not in names
    # The active source is still probed.
    assert "chat" in names


# --- /v1/models visibility ----------------------------------------------------


def test_models_visible_skips_disabled_sources(gateway_client):
    from app.data.catalog import models_visible_for_key
    from app.data.db import hash_api_key
    from app.data.models import ApiKey, ServiceGrant, WebUser

    with _session() as db:
        user = WebUser(username="dis-user", password_hash="x")
        db.add(user)
        db.flush()
        db.add(ServiceGrant(user_id=user.id, service="box-a"))
        db.add(ServiceGrant(user_id=user.id, service="box-b"))
        key = ApiKey(
            label="dis-key",
            key_hash=hash_api_key("gw_dis_key"),
            key_prefix="gw_dis_",
            owner_user_id=user.id,
            is_active=True,
        )
        db.add(key)
        db.flush()
        _add_source(db, "box-a")
        _add_source(db, "box-b", disabled=True)
        _add_catalog(db, "box-a", "model-a")
        _add_catalog(db, "box-b", "model-b")

        visible = {r.model_id for r in models_visible_for_key(db, key)}
        assert "model-a" in visible
        assert "model-b" not in visible  # parked source stays invisible

        # Model on an active source that is granted stays visible even when
        # another granted source is parked — no cross-contamination.
        _add_source(db, "box-c")
        _add_catalog(db, "box-c", "model-c")
        db.add(ServiceGrant(user_id=user.id, service="box-c"))
        db.commit()
        visible = {r.model_id for r in models_visible_for_key(db, key)}
        assert "model-c" in visible
        assert "model-b" not in visible


# --- toggle route -------------------------------------------------------------


def test_toggle_route_parks_and_unparks(admin_client):
    from app.data import db as dbmod
    from app.data.models import BackendSource

    with dbmod.SessionLocal() as db:
        second = _add_source(db, "lab", address="10.9.9.9:8080")

    # Deactivate the second source → parked.
    resp = admin_client.post(f"/services/{second}/toggle", follow_redirects=False)
    assert resp.status_code == 303
    with dbmod.SessionLocal() as db:
        assert db.get(BackendSource, second).disabled is True

    page = admin_client.get("/services")
    assert page.status_code == 200
    assert "disabled · parked" in page.text
    assert ">Activate<" in page.text
    assert "deactivated — parked, not deleted." in page.text

    # Activate again → back in service.
    resp = admin_client.post(f"/services/{second}/toggle", follow_redirects=False)
    assert resp.status_code == 303
    with dbmod.SessionLocal() as db:
        assert db.get(BackendSource, second).disabled is False


def test_models_page_marks_parked_source_rows(admin_client):
    from app.data import db as dbmod
    from app.data.models import BackendSource

    with dbmod.SessionLocal() as db:
        _add_source(db, "lab", address="10.9.9.9:8080", disabled=True)
        _add_catalog(db, "lab", "parked-model")

    page = admin_client.get("/models")
    assert page.status_code == 200
    # The row stays listed (parked ≠ deleted) but is visibly marked.
    assert "parked-model" in page.text
    assert "catalog-row--parked" in page.text
    assert "source parked" in page.text

    # Unpark → marker gone, row still in the catalog.
    with dbmod.SessionLocal() as db:
        src = db.query(BackendSource).filter(BackendSource.name == "lab").first()
        src.disabled = False
        db.commit()
    page2 = admin_client.get("/models")
    assert "catalog-row--parked" not in page2.text
    assert "parked-model" in page2.text


def test_toggle_guard_keeps_last_active_source(admin_client):
    from app.data import db as dbmod
    from app.data.models import BackendSource

    with dbmod.SessionLocal() as db:
        # Startup may seed several sources from env — park all but one so
        # exactly one active source remains for the guard.
        sources = db.query(BackendSource).order_by(BackendSource.id).all()
        assert sources
        keep = sources[0]
        for s in sources[1:]:
            s.disabled = True
        db.commit()
        only_id = keep.id

    resp = admin_client.post(f"/services/{only_id}/toggle", follow_redirects=False)
    assert resp.status_code == 303
    with dbmod.SessionLocal() as db:
        assert db.get(BackendSource, only_id).disabled is False
    page = admin_client.get("/services")
    assert "last one" in page.text


# Admin gating of POST /services/{id}/toggle is covered by the regular-user
# matrix in tests/test_security_authz.py (same require_platform_admin dep).


# --- backup roundtrip ---------------------------------------------------------


def test_backup_export_import_roundtrip_disabled(gateway_client):
    from app.backup_export import apply_import, build_export
    from app.data.models import BackendSource

    with _session() as db:
        src_id = _add_source(db, "lab", address="10.9.9.9:8080", disabled=True)
        payload = build_export(db)
        entry = next(
            s for s in payload["backend_sources"] if s["name"] == "lab"
        )
        assert entry["disabled"] is True

        # Un-park locally, then restore from the backup → parked again.
        src = db.get(BackendSource, src_id)
        src.disabled = False
        db.commit()
        apply_import(db, payload)
        db.commit()
        assert db.get(BackendSource, src_id).disabled is True


# --- migration ----------------------------------------------------------------


def test_migration_adds_disabled_column(tmp_path):
    from sqlalchemy import create_engine, inspect, text

    from app.data.db import _ensure_columns

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE backend_sources ("
                "id INTEGER PRIMARY KEY, name VARCHAR(64), kind VARCHAR(16), "
                "address VARCHAR(255), is_default BOOLEAN DEFAULT 0)"
            )
        )
        conn.execute(
            text("INSERT INTO backend_sources (id, name, kind, address) "
                 "VALUES (1, 'lab', 'chat', '10.9.9.9:8080')")
        )

    _ensure_columns(engine)

    cols = {c["name"] for c in inspect(engine).get_columns("backend_sources")}
    assert "disabled" in cols
    with engine.connect() as conn:
        (val,) = conn.execute(
            text("SELECT disabled FROM backend_sources WHERE id = 1")
        ).one()
    assert not val  # existing rows start active