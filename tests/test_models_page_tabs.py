"""Models page scoping: per-kind tabs + Aliases tab, hide-parked hook,
collapsed sampling cell. Markup invariants the client-side tab JS relies on."""

from __future__ import annotations


def _seed_parked_and_rows() -> None:
    from app.data import db as dbmod
    from app.data.backends import upsert_source
    from app.data.models import BackendSource, CatalogModel

    with dbmod.SessionLocal() as db:
        upsert_source(db, name="chat", kind="chat", address="127.0.0.1:9")
        upsert_source(db, name="parked-box", kind="chat", address="127.0.0.1:8")
        src = db.query(BackendSource).filter(BackendSource.name == "parked-box").first()
        assert src is not None
        src.disabled = True
        db.add(CatalogModel(source_name="chat", model_id="m-chat", kind="chat", enabled=True))
        db.add(
            CatalogModel(
                source_name="parked-box", model_id="m-parked", kind="chat", enabled=True
            )
        )
        db.commit()


def test_models_page_renders_tabs_and_scoping_hooks(admin_client):
    _seed_parked_and_rows()
    page = admin_client.get("/models")
    assert page.status_code == 200
    text = page.text
    # tab bar: one tab per kind present + the Aliases tab
    assert 'data-models-tab="chat"' in text
    assert 'data-models-tab="aliases"' in text
    # sections carry data-kind for the client-side switch
    assert "data-models-section" in text
    assert 'data-kind="chat"' in text
    assert 'data-kind="aliases"' in text
    # hide-parked toggle + row tagging the toggle filters on
    assert 'id="hide-parked"' in text
    assert 'data-parked="1"' in text
    assert 'data-parked="0"' in text
    # sampling textarea collapsed inside a details (summary precedes textarea;
    # the import form's sampling_json textarea sits earlier and must not match)
    assert '<details class="sampling-exp">' in text
    first_exp = text.index('<details class="sampling-exp">')
    assert text.index('name="sampling_', first_exp) > first_exp
    # the save button is addressable so the aliases tab can hide it
    assert 'id="catalog-save"' in text