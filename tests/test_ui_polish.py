"""UI polish round (post-0.5.3 live feedback):

1. /me month panel: per-key table shares the 5-column grid with the top-models
   table (Tokens column) so stacked columns line up; Wh gets thousands separators.
2. Static assets are version-queried (?v=app_version) so a release swaps
   browser-cached JS/CSS instead of leaving stale handlers behind.
3. /help shows the per-request context budget next to recommended ids and
   aliases so clients configure their context window correctly.
"""

from __future__ import annotations

from tests.test_usage_api import _admin


def _seed_usage(db, key, *, ok=3, tokens_in=100, tokens_out=50, wh=8782.18):
    from app.data.models import UsageDaily, utcnow

    db.add(UsageDaily(
        day=utcnow().date(), api_key_id=key.id, key_label=key.label,
        service="chat", model="m-polish", ok_count=ok,
        tokens_in=tokens_in, tokens_out=tokens_out,
        watt_hours=wh, cost_eur=0.49,
    ))
    db.commit()


def test_month_by_key_includes_tokens(admin_client):
    from app.data import db as dbmod
    from app.data.models import ApiKey
    from app.stats import month_summary

    with dbmod.SessionLocal() as db:
        key = (
            db.query(ApiKey)
            .filter(ApiKey.owner_user_id == _admin(db).id)
            .order_by(ApiKey.id)
            .first()
        )
        _seed_usage(db, key)
        key_id = key.id

    with dbmod.SessionLocal() as db:
        summary = month_summary(db, key_ids=[key_id])

    row = summary["by_key"][0]
    assert row["tokens"] == 150  # in + out, same sum as top_models uses
    assert row["requests"] == 3


def test_me_panel_shared_grid_and_energy_units(admin_client):
    from app.data import db as dbmod
    from app.data.models import ApiKey

    with dbmod.SessionLocal() as db:
        _seed_usage(
            db,
            db.query(ApiKey)
            .filter(ApiKey.owner_user_id == _admin(db).id)
            .order_by(ApiKey.id)
            .first(),
        )

    resp = admin_client.get("/me")
    assert resp.status_code == 200
    # 8782.18 Wh ≥ 1 kWh → auto-switched to kWh (8.782), unit in the KPI
    assert "8.782" in resp.text
    assert "kWh" in resp.text
    # Per-key table now carries Tokens → same column grid as top models
    per_key = resp.text[resp.text.index("Per key ·"):]
    assert ">Tokens</th>" in per_key
    assert "150" in per_key
    # Both month tables carry the fixed-grid class → identical column widths
    assert resp.text.count('class="table-compact month-table"') == 2


def test_help_shows_context_lengths(admin_client):
    from app.data import db as dbmod
    from app.data.models import CatalogModel, ModelAlias
    from app.web.accounts import get_auth_settings

    with dbmod.SessionLocal() as db:
        auth = get_auth_settings(db)
        auth.auto_model_default = "m-help"
        db.add(CatalogModel(source_name="chat", kind="chat", model_id="m-help",
                            enabled=True, ctx_size=4096))
        db.add(ModelAlias(alias_id="chat", target_model_id="m-help",
                          enabled=True, kind="chat"))
        db.commit()

    resp = admin_client.get("/help")
    assert resp.status_code == 200
    # Recommended line and alias line both carry the per-request budget
    assert resp.text.count("4,096 tok ctx") == 2
    assert "context window to no more than this" in resp.text


def test_help_has_commented_service_examples(admin_client):
    resp = admin_client.get("/help")
    assert resp.status_code == 200
    text = resp.text
    # Every service type ships a copyable, commented example. The endpoint path
    # is documented inside the comment block, so this holds regardless of how
    # api_base renders (public host, loopback fallback, …).
    for frag in (
        "/v1/models",
        "/v1/chat/completions",
        "/v1/messages",
        "/v1/embeddings",
        "/v1/images/generations",
        "/v1/audio/transcriptions",
        "/v1/audio/speech",
        "/v1/extract",
        "/v1/usage",
    ):
        assert frag in text, f"/help is missing an example for {frag}"
    # Each example has a copy button wired to its <pre>, and the copy script loads
    assert text.count("copy-btn") >= 9
    assert 'data-copy="#ex-chat"' in text
    assert "copy.js?v=" in text
    # The field-documenting comments must survive into the copied snippet text —
    # that is what makes the note readable by a client or an LLM.
    assert "# POST /v1/chat/completions" in text
    assert "role = system | user | assistant" in text


def test_keys_flash_snippets_have_copy_buttons(admin_client):
    # Creating a key lands back on /keys with the "Copy this key now" flash and
    # its Client snippets — each snippet now carries a copy button + the script.
    resp = admin_client.post(
        "/keys/new", data={"label": "copy-test"}, follow_redirects=True
    )
    assert resp.status_code == 200
    text = resp.text
    assert "Client snippets" in text
    assert text.count("copy-btn") >= 3
    assert 'data-copy="#key-snip-curl"' in text
    assert 'id="key-snip-curl"' in text
    assert "copy.js?v=" in text


def test_static_assets_carry_version_query(admin_client):
    resp = admin_client.get("/keys")
    assert resp.status_code == 200
    assert "keys_edit.js?v=" in resp.text
    assert "style.css?v=" in resp.text
    # Unauthenticated page uses base.html too → same busting there
    admin_client.post("/logout")
    resp = admin_client.get("/login")
    assert resp.status_code == 200
    assert "theme.js?v=" in resp.text