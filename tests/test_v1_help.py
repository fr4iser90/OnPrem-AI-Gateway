"""GET /v1/help — per-key capability document (0.5.15).

Same header auth as /v1/usage and the same visibility primitives as
/v1/models: the document must never advertise more than the calling key may
use, and must never echo the caller's real key back.
"""

from __future__ import annotations

HELP_KEY_PLAIN = "gw_help_api_test_key"
RESTRICTED_KEY_PLAIN = "gw_help_restricted_key"


def _admin(db):
    from app.data.models import WebUser

    from tests.constants import BOOTSTRAP_USER

    return db.query(WebUser).filter(WebUser.username == BOOTSTRAP_USER).first()


def _make_key(db, *, label, plain):
    from app.data.db import hash_api_key
    from app.data.models import ApiKey

    key = ApiKey(
        label=label,
        key_hash=hash_api_key(plain),
        key_prefix="gw_help",
        owner_user_id=_admin(db).id,
        is_active=True,
    )
    db.add(key)
    db.commit()
    db.refresh(key)
    return key


def _seed_all_kinds(db):
    """Catalog rows for all six kinds + an 'auto' chat alias.

    The admin_client fixture already seeds an active "chat" source; the other
    five kinds get their own sources here.
    """
    from app.data.models import BackendSource, CatalogModel, ModelAlias

    for name, kind in (
        ("emb", "embed"),
        ("ext", "extractor"),
        ("sttbox", "stt"),
        ("ttsbox", "tts"),
        ("imgbox", "image"),
    ):
        db.add(BackendSource(name=name, kind=kind, address="10.1.2.3:8080"))
    for source, kind, model, note in (
        ("chat", "chat", "m-chat", "chat note"),
        ("emb", "embed", "m-embed", ""),
        ("ext", "extractor", "m-extract", ""),
        ("sttbox", "stt", "m-stt", ""),
        ("ttsbox", "tts", "de_DE-kerstin-low", ""),
        ("imgbox", "image", "m-image", "image note"),
    ):
        db.add(
            CatalogModel(
                source_name=source,
                model_id=model,
                kind=kind,
                enabled=True,
                short_note=note,
            )
        )
    db.add(
        ModelAlias(
            alias_id="auto",
            target_model_id="m-chat",
            enabled=True,
            kind="chat",
            hide_candidates=False,
        )
    )
    db.commit()


def test_help_unauthorized(admin_client):
    assert admin_client.get("/v1/help").status_code == 401


def test_help_unrestricted_key_sees_all_capabilities(admin_client):
    from app.data import db as dbmod

    with dbmod.SessionLocal() as db:
        _seed_all_kinds(db)
        _make_key(db, label="help-api", plain=HELP_KEY_PLAIN)

    resp = admin_client.get("/v1/help", headers={"X-Api-Key": HELP_KEY_PLAIN})
    assert resp.status_code == 200
    data = resp.json()
    caps = data["capabilities"]
    # All six kinds + the Anthropic dialect (chat models are visible).
    assert set(caps) == {
        "chat", "anthropic", "embed", "extractor", "stt", "tts", "image",
    }
    assert caps["chat"]["models"] == ["m-chat"]
    assert caps["chat"]["aliases"] == ["auto"]
    # The Anthropic block mirrors the chat model list (one-stop for agents).
    assert caps["anthropic"]["models"] == caps["chat"]["models"]
    assert caps["anthropic"]["aliases"] == caps["chat"]["aliases"]
    # Both accepted auth forms are advertised next to each other.
    assert caps["anthropic"]["headers"]["x-api-key"] == "YOUR_KEY"
    assert caps["anthropic"]["headers_bearer"]["Authorization"] == "Bearer YOUR_KEY"
    assert "Bearer" in caps["anthropic"]["note"]
    # Admin catalog notes surface as descriptions (the /v1/models text).
    assert caps["chat"]["descriptions"] == {"m-chat": "chat note"}
    assert caps["anthropic"]["descriptions"] == {"m-chat": "chat note"}
    assert caps["image"]["descriptions"] == {"m-image": "image note"}
    assert "descriptions" not in caps["embed"]  # no note → key omitted
    assert caps["embed"]["models"] == ["m-embed"]
    assert caps["extractor"]["models"] == ["m-extract"]
    assert caps["stt"]["models"] == ["m-stt"]
    # TTS lists voice ids — and documents the "not the word tts" trap.
    assert caps["tts"]["models"] == ["de_DE-kerstin-low"]
    assert "not the word" in caps["tts"]["hint"]
    # Image args carry the real constraints (size bounds, n=1, …).
    assert "divisible by 16" in caps["image"]["args"]["size"]
    assert caps["image"]["args"]["n"] == "images per call — must be 1"
    # Every capability is agent-ready: endpoint + runnable example.
    for cap in caps.values():
        assert cap["endpoint"].startswith(("POST ", "GET "))
        assert "curl" in cap["example"]
    assert "/v1/chat/completions" in caps["chat"]["example"]
    assert "-F \"model=m-stt\"" in caps["stt"]["example"]
    assert "YOUR_KEY" in caps["chat"]["example"]
    # Discoverability + self-service blocks.
    assert data["models"]["endpoint"] == "GET /v1/models"
    assert data["usage"]["endpoint"] == "GET /v1/usage"
    assert data["gateway"]["base_url"].endswith("/v1")
    assert data["gateway"]["version"]
    # Security: the caller's real key must never appear in the document.
    assert HELP_KEY_PLAIN not in resp.text


def test_help_includes_synthetic_auto_aliases(admin_client):
    """The auto* family comes from AuthSettings slots, not the alias table —
    /v1/help must list them exactly like /v1/models does."""
    from app.data import db as dbmod
    from app.web.accounts import get_auth_settings

    with dbmod.SessionLocal() as db:
        _seed_all_kinds(db)
        auth = get_auth_settings(db)
        auth.auto_model_default = "m-chat"
        db.commit()
        _make_key(db, label="help-auto", plain="gw_help_auto_key")

    resp = admin_client.get("/v1/help", headers={"X-Api-Key": "gw_help_auto_key"})
    assert resp.status_code == 200
    caps = resp.json()["capabilities"]
    assert "auto" in caps["chat"]["aliases"]
    # With "auto" available, the example recommends it.
    assert '"model":"auto"' in caps["chat"]["example"]
    # The anthropic block mirrors the alias list too.
    assert caps["anthropic"]["aliases"] == caps["chat"]["aliases"]


def test_help_restricted_key_only_sees_granted_services(admin_client):
    from app.data import db as dbmod
    from app.data.models import ModelAllowlist, ServiceGrant

    with dbmod.SessionLocal() as db:
        _seed_all_kinds(db)
        key = _make_key(db, label="help-restricted", plain=RESTRICTED_KEY_PLAIN)
        db.add(ServiceGrant(api_key_id=key.id, service="chat"))
        db.add(ModelAllowlist(api_key_id=key.id, service="chat", model_name="m-chat"))
        db.commit()

    resp = admin_client.get("/v1/help", headers={"X-Api-Key": RESTRICTED_KEY_PLAIN})
    assert resp.status_code == 200
    caps = resp.json()["capabilities"]
    # Granted chat (with its model allowlist applied) + the Anthropic dialect;
    # every other capability is omitted entirely.
    assert "chat" in caps
    assert caps["chat"]["models"] == ["m-chat"]
    assert "anthropic" in caps
    assert caps["anthropic"]["models"] == ["m-chat"]
    for kind in ("embed", "extractor", "stt", "tts", "image"):
        assert kind not in caps
    # No ungranted model id leaks anywhere in the document.
    for leak in ("m-image", "m-stt", "m-embed", "m-extract", "de_DE-kerstin-low"):
        assert leak not in resp.text