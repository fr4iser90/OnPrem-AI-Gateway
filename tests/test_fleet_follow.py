"""Fleet auto-follow for auto* and custom aliases.

Covers app/fleet_follow.py (+ auto_route / model_aliases resolve paths).
No prior test_fleet_follow.py; related: tests/test_auto_route.py, test_model_aliases.py.
User: ja bitte
"""

from __future__ import annotations

import json
from pathlib import Path

from app.auto_route import auto_alias_list_entries, resolve_auto_model
from app.data.models import AuthSettings, Base, CatalogModel, make_engine, make_session_factory
from app.fleet_follow import (
    apply_fleet_follow_persist,
    pick_fleet_model,
)
from app.model_aliases import alias_list_entries, apply_client_model_rewrites, resolve_alias, upsert_alias


def _session(tmp_path: Path):
    eng = make_engine(str(tmp_path / "fleet.db"))
    Base.metadata.create_all(bind=eng)
    return make_session_factory(eng)()


def _auth(db, **kwargs):
    row = AuthSettings(
        allow_self_registration=False,
        require_email=True,
        fleet_alias_follow=True,
        auto_model_default="",
        auto_model_quality="",
        auto_model_long="",
    )
    for k, v in kwargs.items():
        if hasattr(row, k):
            setattr(row, k, v)
    db.add(row)
    db.flush()
    return row


def test_pick_quality_prefers_higher_quant(tmp_path: Path):
    db = _session(tmp_path)
    db.add(
        CatalogModel(
            source_name="gufo",
            kind="chat",
            model_id="Qwen-UD-Q4_K_XL",
            enabled=True,
            n_params=10,
        )
    )
    db.add(
        CatalogModel(
            source_name="gufo",
            kind="chat",
            model_id="Qwen-UD-Q5_K_XL",
            enabled=True,
            n_params=10,
        )
    )
    db.commit()
    pick = pick_fleet_model(db, slot="quality")
    assert pick is not None
    assert pick.model_id.endswith("Q5_K_XL")


def test_pick_long_prefers_higher_ctx(tmp_path: Path):
    db = _session(tmp_path)
    db.add(
        CatalogModel(
            source_name="gufo",
            kind="chat",
            model_id="short-Q5",
            enabled=True,
            ctx_size=8192,
        )
    )
    db.add(
        CatalogModel(
            source_name="gufo",
            kind="chat",
            model_id="long-Q4",
            enabled=True,
            ctx_size=131072,
        )
    )
    db.commit()
    pick = pick_fleet_model(db, slot="long")
    assert pick is not None
    assert pick.model_id == "long-Q4"


def test_resolve_auto_follows_missing_target(tmp_path: Path):
    db = _session(tmp_path)
    auth = _auth(db, auto_model_default="old-qwen4")
    db.add(
        CatalogModel(
            source_name="halogenflash",
            kind="chat",
            model_id="qwen3.6-Q4",
            enabled=True,
            n_params=35_000_000_000,
            ctx_size=65536,
        )
    )
    db.commit()
    assert resolve_auto_model(auth, "auto", db=db) == "qwen3.6-Q4"


def test_resolve_auto_keeps_live_target(tmp_path: Path):
    db = _session(tmp_path)
    auth = _auth(db, auto_model_default="keep-me")
    db.add(
        CatalogModel(
            source_name="gufo",
            kind="chat",
            model_id="keep-me",
            enabled=True,
        )
    )
    db.add(
        CatalogModel(
            source_name="gufo",
            kind="chat",
            model_id="other",
            enabled=True,
            n_params=99,
        )
    )
    db.commit()
    assert resolve_auto_model(auth, "auto", db=db) == "keep-me"


def test_follow_off_keeps_stale(tmp_path: Path):
    db = _session(tmp_path)
    auth = _auth(db, auto_model_default="gone", fleet_alias_follow=False)
    db.add(
        CatalogModel(
            source_name="gufo",
            kind="chat",
            model_id="live",
            enabled=True,
        )
    )
    db.commit()
    assert resolve_auto_model(auth, "auto", db=db) == "gone"


def test_alias_follows_then_candidate(tmp_path: Path):
    db = _session(tmp_path)
    auth = _auth(db)
    db.add(
        CatalogModel(
            source_name="gufo",
            kind="chat",
            model_id="cand-live",
            enabled=True,
        )
    )
    upsert_alias(
        db,
        alias_id="chat",
        target_model_id="stale-target",
        preferred_source="gufo",
        candidates=["stale-target", "cand-live"],
    )
    db.commit()
    got = resolve_alias(db, "chat", auth=auth)
    assert got is not None
    assert got.target_model_id == "cand-live"


def test_persist_rewrites_auto_and_alias(tmp_path: Path):
    db = _session(tmp_path)
    auth = _auth(db, auto_model_default="dead-model")
    db.add(
        CatalogModel(
            source_name="halogenflash",
            kind="chat",
            model_id="fresh-Q5",
            enabled=True,
            n_params=20,
            ctx_size=32_000,
        )
    )
    upsert_alias(
        db,
        alias_id="daily",
        target_model_id="also-dead",
        preferred_source="gufo",
    )
    db.commit()
    stats = apply_fleet_follow_persist(db)
    db.commit()
    db.refresh(auth)
    assert stats["auto"] == 1
    assert stats["aliases"] == 1
    assert auth.auto_model_default == "fresh-Q5"
    got = resolve_alias(db, "daily", auth=auth)
    assert got is not None
    assert got.target_model_id == "fresh-Q5"


def test_v1_models_auto_includes_context(tmp_path: Path):
    db = _session(tmp_path)
    auth = _auth(db, auto_model_default="ctx-model")
    db.add(
        CatalogModel(
            source_name="gufo",
            kind="chat",
            model_id="ctx-model",
            enabled=True,
            ctx_size=65536,
            n_parallel=1,
        )
    )
    db.commit()
    entries = auto_alias_list_entries(auth, db=db)
    assert len(entries) == 1
    assert entries[0]["id"] == "auto"
    assert entries[0]["resolved_model"] == "ctx-model"
    assert entries[0].get("context_length") == 65536


def test_v1_models_alias_shows_followed_arrow(tmp_path: Path):
    db = _session(tmp_path)
    auth = _auth(db)
    db.add(
        CatalogModel(
            source_name="gufo",
            kind="chat",
            model_id="live-now",
            enabled=True,
            ctx_size=8192,
            n_parallel=1,
        )
    )
    upsert_alias(
        db,
        alias_id="coder",
        target_model_id="old-box",
        preferred_source="gufo",
        show_backend=True,
    )
    db.commit()
    entries = alias_list_entries(db, auth=auth)
    assert len(entries) == 1
    assert entries[0]["resolved_model"] == "live-now"
    assert "was old-box" in entries[0]["description"]
    assert entries[0].get("context_length") == 8192


def test_rewrite_auto_with_follow(tmp_path: Path):
    db = _session(tmp_path)
    auth = _auth(db, auto_model_default="missing")
    db.add(
        CatalogModel(
            source_name="gufo",
            kind="chat",
            model_id="picked",
            enabled=True,
        )
    )
    db.commit()
    body = json.dumps({"model": "auto", "messages": []}).encode()
    new_body, rewritten, _pref = apply_client_model_rewrites(
        db, body, asked="auto", auth=auth
    )
    assert rewritten == "picked"
    assert json.loads(new_body)["model"] == "picked"


def test_candidate_follow_clears_stale_preferred_source(tmp_path: Path):
    db = _session(tmp_path)
    auth = _auth(db)
    db.add(
        CatalogModel(
            source_name="halogenflash",
            kind="chat",
            model_id="cand-live",
            enabled=True,
        )
    )
    upsert_alias(
        db,
        alias_id="chat",
        target_model_id="stale-on-gufo",
        preferred_source="gufo",
        candidates=["stale-on-gufo", "cand-live"],
    )
    db.commit()
    got = resolve_alias(db, "chat", auth=auth)
    assert got is not None
    assert got.target_model_id == "cand-live"
    assert got.preferred_source in (None, "", "halogenflash")
    entries = alias_list_entries(
        db, auth=auth, allowed_sources={"halogenflash"}
    )
    assert [e["id"] for e in entries] == ["chat"]


def test_auto_ignores_embed_only_id(tmp_path: Path):
    db = _session(tmp_path)
    auth = _auth(db, auto_model_default="same-id")
    db.add(
        CatalogModel(
            source_name="embed",
            kind="embed",
            model_id="same-id",
            enabled=True,
        )
    )
    db.add(
        CatalogModel(
            source_name="gufo",
            kind="chat",
            model_id="real-chat",
            enabled=True,
        )
    )
    db.commit()
    assert resolve_auto_model(auth, "auto", db=db) == "real-chat"
