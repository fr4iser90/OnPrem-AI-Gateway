"""GET /help (web page) only advertises what the logged-in user may call.

Same visibility family as /v1/help (per key) and /v1/models: the API examples,
the recommended ids and the alias list are filtered by the user's access
ceiling. Platform admins keep the full page. The Claude Code panel follows the
chat grant and suggests a model id the user may actually call.
"""

from __future__ import annotations

from tests.constants import BOOTSTRAP_USER

JUDY = "judy-help-test"
JUDY_PASS = "judy-pass-123"


def _login(client, username, password):
    resp = client.post(
        "/login",
        data={"username": username, "password": password},
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text


def _seed_world(db, *, judy_grants: list[str] | None):
    """Wizard-complete world: sources, catalog, aliases, admin key + judy."""
    from app.data.backends import upsert_source
    from app.data.db import hash_api_key, hash_password
    from app.data.grants import sync_user_grants
    from app.data.models import ApiKey, CatalogModel, ModelAlias, WebUser

    upsert_source(db, name="chat", kind="chat", address="127.0.0.1:9", is_default=True)
    upsert_source(db, name="img", kind="image", address="127.0.0.1:10")
    upsert_source(db, name="emb", kind="embed", address="127.0.0.1:11")
    admin = db.query(WebUser).filter(WebUser.username == BOOTSTRAP_USER).first()
    db.add(
        ApiKey(
            label="wizard-seed",
            key_hash=hash_api_key("gw_wizard_seed_key"),
            key_prefix="gw_w",
            owner_user_id=admin.id if admin else None,
            is_active=True,
        )
    )
    db.add(CatalogModel(source_name="chat", kind="chat", model_id="m-chat1", enabled=True))
    db.add(CatalogModel(source_name="img", kind="image", model_id="m-image1", enabled=True))
    db.add(CatalogModel(source_name="emb", kind="embed", model_id="m-embed1", enabled=True))
    db.add(
        ModelAlias(
            alias_id="med", target_model_id="m-chat1", enabled=True,
            kind="chat", preferred_source="chat",
        )
    )
    # Target lives on a source judy is NOT granted → must stay hidden.
    db.add(
        ModelAlias(
            alias_id="embx", target_model_id="m-embed1", enabled=True,
            kind="embed", preferred_source="emb",
        )
    )
    judy = WebUser(
        username=JUDY,
        password_hash=hash_password(JUDY_PASS),
        is_platform_admin=False,
        is_active=True,
    )
    db.add(judy)
    db.flush()
    if judy_grants is not None:
        sync_user_grants(db, judy, judy_grants)
    db.commit()


def test_help_page_filters_examples_by_grant(gateway_client):
    from app.data import db as dbmod
    from app.web.accounts import get_auth_settings

    with dbmod.SessionLocal() as db:
        _seed_world(db, judy_grants=["chat", "img"])
        # auto points at an embed model — judy may not reach it, so the
        # recommended row must disappear and examples fall back to a real id.
        get_auth_settings(db).auto_model_default = "m-embed1"
        db.commit()

    _login(gateway_client, JUDY, JUDY_PASS)
    resp = gateway_client.get("/help")
    assert resp.status_code == 200
    text = resp.text
    # Granted kinds keep their examples; discovery + usage always stay.
    for frag in ("/v1/chat/completions", "/v1/images/generations",
                 "/v1/models", "/v1/usage"):
        assert frag in text, frag
    # Ungranted kinds are gone entirely — no example, no endpoint mention.
    for frag in ("/v1/embeddings", "/v1/audio/transcriptions",
                 "/v1/audio/speech", "/v1/extract"):
        assert frag not in text, frag
    # Alias list filtered by the /v1/models rules: med yes, embx no.
    assert '<span class="mono">med</span>' in text
    assert '<span class="mono">embx</span>' not in text
    # auto hidden (target on an ungranted source) → honest fallback text.
    assert "Daily chat / coding" not in text
    assert "No recommended id is available for your access yet" in text
    # Chat + Anthropic examples suggest a callable id, not "auto".
    assert '"model":"m-chat1"' in text
    assert '"model":"auto"' not in text
    # Claude Code panel present, base URL without /v1, callable model named.
    assert "ANTHROPIC_BASE_URL" in text
    assert 'export ANTHROPIC_MODEL="m-chat1"' in text
    base_line = text.split('<p class="mono select-all">')[1].split("</p>")[0].strip()
    assert base_line.endswith("/v1")
    assert f'export ANTHROPIC_BASE_URL="{base_line[:-3]}"' in text
    assert "No API access yet" not in text


def test_help_page_no_access_note(gateway_client):
    from app.data import db as dbmod

    with dbmod.SessionLocal() as db:
        _seed_world(db, judy_grants=[])  # user exists but has no grants

    _login(gateway_client, JUDY, JUDY_PASS)
    text = gateway_client.get("/help").text
    assert "No API access yet" in text
    for frag in ("/v1/chat/completions", "/v1/images/generations",
                 "ANTHROPIC_BASE_URL"):
        assert frag not in text, frag
    # Discovery endpoints stay visible.
    assert "/v1/models?kinds=all" in text
    assert "/v1/usage" in text
    assert '<span class="mono">med</span>' not in text


def test_help_page_admin_sees_everything(admin_client):
    # admin_client: unrestricted ceiling, no catalog rows seeded — the page
    # must still show every example (regression guard for the filter).
    text = admin_client.get("/help").text
    for frag in ("/v1/models", "/v1/chat/completions", "/v1/messages",
                 "/v1/embeddings", "/v1/images/generations",
                 "/v1/audio/transcriptions", "/v1/audio/speech",
                 "/v1/extract", "/v1/usage"):
        assert frag in text, frag
    # Claude Code panel for admins too, with the generic "auto" suggestion.
    assert "ANTHROPIC_BASE_URL" in text
    assert 'export ANTHROPIC_MODEL="auto"' in text
    assert "No API access yet" not in text