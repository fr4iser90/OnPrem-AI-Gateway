"""Backup export/import tests for app/backup_export.py.

No prior test_backup_export.py. Related: test_model_aliases, test_catalog_prune.
User: "jo kannst du alles implementieren?"
"""

from __future__ import annotations

from pathlib import Path

from app.backup_export import SCHEMA_VERSION, apply_import, build_export
from app.data.backends import upsert_source
from app.data.models import (
    AuthSettings,
    Base,
    CatalogModel,
    ServiceGrant,
    WebUser,
    make_engine,
    make_session_factory,
)
from app.model_aliases import upsert_alias


def _session(tmp_path: Path):
    eng = make_engine(str(tmp_path / "backup.db"))
    Base.metadata.create_all(bind=eng)
    return make_session_factory(eng)()


def test_export_import_roundtrip(tmp_path: Path):
    db = _session(tmp_path)
    db.add(
        AuthSettings(
            auto_model_default="qwen-old",
            fleet_alias_follow=True,
        )
    )
    upsert_source(
        db, name="gufo", kind="chat", address="192.168.1.10:8080", is_default=True
    )
    db.add(
        CatalogModel(
            source_name="gufo",
            kind="chat",
            model_id="qwen-old",
            enabled=True,
            short_note="daily",
        )
    )
    upsert_alias(db, alias_id="chat", target_model_id="qwen-old", preferred_source="gufo")
    u = WebUser(username="friend", email="friend@example.com", password_hash="x")
    db.add(u)
    db.flush()
    db.add(ServiceGrant(user_id=u.id, service="gufo"))
    db.commit()

    payload = build_export(db)
    assert payload["schema_version"] == SCHEMA_VERSION
    assert payload["auth_settings"]["auto_model_default"] == "qwen-old"
    assert any(s["name"] == "gufo" for s in payload["backend_sources"])
    assert any(a["alias_id"] == "chat" for a in payload["model_aliases"])

    other = tmp_path / "other"
    other.mkdir()
    db2 = _session(other)
    db2.add(AuthSettings())
    u2 = WebUser(username="friend", email="friend@example.com", password_hash="x")
    db2.add(u2)
    db2.commit()
    stats = apply_import(db2, payload, dry_run=False, conflict="replace")
    db2.commit()
    assert stats["sources"] >= 1
    assert stats["aliases"] >= 1
    assert stats["users_grants"] >= 1
    auth = db2.query(AuthSettings).first()
    assert auth.auto_model_default == "qwen-old"
    assert (
        db2.query(ServiceGrant).filter(ServiceGrant.user_id == u2.id).first() is not None
    )


def test_dry_run_rolls_back(tmp_path: Path):
    db = _session(tmp_path)
    db.add(AuthSettings(auto_model_default="keep"))
    db.commit()
    payload = {
        "schema_version": SCHEMA_VERSION,
        "auth_settings": {"auto_model_default": "changed"},
        "backend_sources": [],
        "model_aliases": [],
        "catalog_models": [],
        "users": [],
        "teams": [],
        "smtp": {},
    }
    apply_import(db, payload, dry_run=True, conflict="replace")
    auth = db.query(AuthSettings).first()
    assert auth.auto_model_default == "keep"
