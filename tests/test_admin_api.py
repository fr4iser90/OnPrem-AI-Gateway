"""Admin API: token-auth management endpoints under /api/admin/v1.

Auth reuses inference API keys but ONLY when the key's owner is an active
platform admin. Covers the auth gate (401 missing/invalid, 403 non-admin /
orphan), source CRUD + validation, catalog sync (mocked, no network), alias
CRUD, control-token encryption at rest, and audit logging.
"""

from __future__ import annotations

from app.data import db as dbmod
from app.data.db import hash_api_key
from app.data.models import ApiKey, AuditLog, BackendSource, WebUser

ADMIN_KEY = "gw_wizard_seed_key"  # seeded by admin_client, owned by the admin
PREFIX = "/api/admin/v1"


def _auth(raw: str = ADMIN_KEY) -> dict:
    return {"Authorization": f"Bearer {raw}"}


def _seed_user_key(*, admin: bool, raw: str, username: str) -> None:
    with dbmod.SessionLocal() as db:
        user = WebUser(
            username=username,
            password_hash="not-a-real-hash",
            is_platform_admin=admin,
            is_active=True,
        )
        db.add(user)
        db.flush()
        db.add(
            ApiKey(
                label="test",
                key_hash=hash_api_key(raw),
                key_prefix="gw_test",
                owner_user_id=user.id,
                is_active=True,
            )
        )
        db.commit()


# --- auth gate ---------------------------------------------------------------
def test_ping_requires_key(gateway_client):
    r = gateway_client.get(f"{PREFIX}/ping")
    assert r.status_code == 401


def test_ping_invalid_key(gateway_client):
    r = gateway_client.get(f"{PREFIX}/ping", headers=_auth("gw_definitely_not_real"))
    assert r.status_code == 401


def test_ping_admin_key(admin_client):
    r = admin_client.get(f"{PREFIX}/ping", headers=_auth())
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["admin"]  # owner username present


def test_non_admin_key_forbidden(admin_client):
    _seed_user_key(admin=False, raw="gw_normie_key", username="normie-admin-api")
    r = admin_client.get(f"{PREFIX}/ping", headers=_auth("gw_normie_key"))
    assert r.status_code == 403


def test_orphan_key_forbidden(admin_client):
    with dbmod.SessionLocal() as db:
        db.add(
            ApiKey(
                label="orphan",
                key_hash=hash_api_key("gw_orphan_key"),
                key_prefix="gw_orph",
                owner_user_id=None,
                is_active=True,
            )
        )
        db.commit()
    r = admin_client.get(f"{PREFIX}/ping", headers=_auth("gw_orphan_key"))
    assert r.status_code == 403


# --- sources -----------------------------------------------------------------
def test_source_list_and_crud(admin_client):
    r = admin_client.get(f"{PREFIX}/sources", headers=_auth())
    assert r.status_code == 200
    assert "chat" in {s["name"] for s in r.json()["sources"]}  # seeded source

    r = admin_client.post(
        f"{PREFIX}/sources",
        headers=_auth(),
        json={"name": "medgemma", "kind": "chat", "address": "127.0.0.1:9"},
    )
    assert r.status_code == 201, r.text
    sid = r.json()["source"]["id"]
    assert r.json()["source"]["name"] == "medgemma"
    assert "control_token" not in r.json()["source"]  # secret never returned

    r = admin_client.post(
        f"{PREFIX}/sources",
        headers=_auth(),
        json={"name": "medgemma", "kind": "chat", "address": "127.0.0.1:9"},
    )
    assert r.status_code == 409  # duplicate name

    r = admin_client.patch(
        f"{PREFIX}/sources/{sid}", headers=_auth(), json={"address": "10.0.0.5:11434"}
    )
    assert r.status_code == 200
    assert r.json()["source"]["address"] == "10.0.0.5:11434"

    r = admin_client.delete(f"{PREFIX}/sources/{sid}", headers=_auth())
    assert r.status_code == 200
    r = admin_client.get(f"{PREFIX}/sources", headers=_auth())
    assert "medgemma" not in {s["name"] for s in r.json()["sources"]}


def test_source_create_validation(admin_client):
    r = admin_client.post(
        f"{PREFIX}/sources", headers=_auth(), json={"name": "BAD NAME", "kind": "chat"}
    )
    assert r.status_code == 400
    r = admin_client.post(
        f"{PREFIX}/sources", headers=_auth(), json={"name": "okname", "kind": "notakind"}
    )
    assert r.status_code == 400


def test_source_update_not_found(admin_client):
    r = admin_client.patch(
        f"{PREFIX}/sources/999999", headers=_auth(), json={"address": "1.2.3.4:80"}
    )
    assert r.status_code == 404


def test_source_update_bad_control_url(admin_client):
    r = admin_client.post(
        f"{PREFIX}/sources",
        headers=_auth(),
        json={"name": "ctrltest", "kind": "chat", "address": "127.0.0.1:9"},
    )
    sid = r.json()["source"]["id"]
    r = admin_client.patch(
        f"{PREFIX}/sources/{sid}",
        headers=_auth(),
        json={"control_start_url": "ftp://x/start"},
    )
    assert r.status_code == 400


def test_control_token_encrypted_at_rest(admin_client):
    r = admin_client.post(
        f"{PREFIX}/sources",
        headers=_auth(),
        json={"name": "toktest", "kind": "chat", "address": "127.0.0.1:9"},
    )
    sid = r.json()["source"]["id"]
    r = admin_client.patch(
        f"{PREFIX}/sources/{sid}",
        headers=_auth(),
        json={"control_start_url": "http://h/start", "control_token": "secret123"},
    )
    assert r.status_code == 200
    assert "control_token" not in r.json()["source"]  # never returned
    with dbmod.SessionLocal() as db:
        stored = db.get(BackendSource, sid).control_token
    assert stored.startswith("enc:")
    assert "secret123" not in stored


# --- catalog sync ------------------------------------------------------------
def test_catalog_sync_mocked(admin_client, monkeypatch):
    monkeypatch.setattr(
        "app.web.admin_api.sync_catalog_from_sources",
        lambda db: {
            "seen": 3,
            "sources": 1,
            "created": 2,
            "tagged": 0,
            "meta": 0,
            "pruned": 0,
        },
    )
    r = admin_client.post(f"{PREFIX}/catalog/sync", headers=_auth())
    assert r.status_code == 200
    assert r.json()["stats"]["seen"] == 3


# --- aliases -----------------------------------------------------------------
def test_alias_crud(admin_client):
    r = admin_client.post(
        f"{PREFIX}/aliases",
        headers=_auth(),
        json={"alias_id": "my-meda", "target_model_id": "medgemma-4b", "description": "t"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["alias"]["alias_id"] == "my-meda"

    r = admin_client.get(f"{PREFIX}/aliases", headers=_auth())
    assert "my-meda" in {a["alias_id"] for a in r.json()["aliases"]}

    r = admin_client.patch(
        f"{PREFIX}/aliases/my-meda",
        headers=_auth(),
        json={"alias_id": "my-meda2", "description": "renamed"},
    )
    assert r.status_code == 200
    assert r.json()["alias"]["alias_id"] == "my-meda2"
    assert r.json()["alias"]["description"] == "renamed"

    r = admin_client.delete(f"{PREFIX}/aliases/my-meda2", headers=_auth())
    assert r.status_code == 200
    r = admin_client.get(f"{PREFIX}/aliases", headers=_auth())
    assert "my-meda2" not in {a["alias_id"] for a in r.json()["aliases"]}


def test_alias_update_not_found(admin_client):
    r = admin_client.patch(
        f"{PREFIX}/aliases/no-such-alias", headers=_auth(), json={"description": "x"}
    )
    assert r.status_code == 404


def test_alias_delete_not_found(admin_client):
    r = admin_client.delete(f"{PREFIX}/aliases/no-such-alias", headers=_auth())
    assert r.status_code == 404


# --- audit -------------------------------------------------------------------
def test_write_is_audited(admin_client):
    admin_client.post(
        f"{PREFIX}/sources",
        headers=_auth(),
        json={"name": "audittest", "kind": "chat", "address": "127.0.0.1:9"},
    )
    with dbmod.SessionLocal() as db:
        rows = db.query(AuditLog).filter(AuditLog.action == "admin_api.source.create").all()
    assert rows, "expected an admin_api.source.create audit row"


# --- grant helpers ------------------------------------------------------------
def _seed_user(username, *, admin=False, services=()):
    from app.data.models import ServiceGrant

    with dbmod.SessionLocal() as db:
        u = WebUser(
            username=username,
            password_hash="x",
            is_platform_admin=admin,
            is_active=True,
        )
        db.add(u)
        db.flush()
        for s in services:
            db.add(ServiceGrant(user_id=u.id, service=s))
        db.commit()
        return u.id


def _add_source(client, name, kind="chat"):
    r = client.post(
        f"{PREFIX}/sources",
        headers=_auth(),
        json={"name": name, "kind": kind, "address": "127.0.0.1:9"},
    )
    assert r.status_code == 201, r.text
    return r.json()["source"]["id"]


# --- grant listings ------------------------------------------------------------
def test_user_key_team_listings(admin_client):
    _seed_user("listuser", services=["chat"])
    r = admin_client.get(f"{PREFIX}/users", headers=_auth())
    assert r.status_code == 200
    users = {u["username"]: u for u in r.json()["users"]}
    assert users["listuser"]["services"] == ["chat"]

    r = admin_client.get(f"{PREFIX}/keys", headers=_auth())
    assert r.status_code == 200
    assert any(k["key_prefix"] for k in r.json()["keys"])  # wizard seed key

    r = admin_client.get(f"{PREFIX}/teams", headers=_auth())
    assert r.status_code == 200
    assert "teams" in r.json()


# --- user grants ---------------------------------------------------------------
def test_user_grants_put_get_replace(admin_client):
    _add_source(admin_client, "embedsrc", kind="embed")
    uid = _seed_user("grantuser")

    r = admin_client.get(f"{PREFIX}/users/{uid}/grants", headers=_auth())
    assert r.status_code == 200
    assert r.json()["services"] == []

    r = admin_client.put(
        f"{PREFIX}/users/{uid}/grants",
        headers=_auth(),
        json={"services": ["chat", "embedsrc"]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["services"] == ["chat", "embedsrc"]

    r = admin_client.get(f"{PREFIX}/users/{uid}/grants", headers=_auth())
    assert r.json()["services"] == ["chat", "embedsrc"]

    # PUT replaces the whole set
    r = admin_client.put(
        f"{PREFIX}/users/{uid}/grants", headers=_auth(), json={"services": ["chat"]}
    )
    assert r.json()["services"] == ["chat"]


def test_user_grants_model_pairs(admin_client):
    uid = _seed_user("modeluser")
    r = admin_client.put(
        f"{PREFIX}/users/{uid}/grants",
        headers=_auth(),
        json={"services": ["chat"], "models": [["chat", "m1"]]},
    )
    assert r.status_code == 200, r.text
    r = admin_client.get(f"{PREFIX}/users/{uid}/grants", headers=_auth())
    assert ["chat", "m1"] in r.json()["models"]


def test_user_grants_unknown_source(admin_client):
    uid = _seed_user("badsrc")
    r = admin_client.put(
        f"{PREFIX}/users/{uid}/grants", headers=_auth(), json={"services": ["nope"]}
    )
    assert r.status_code == 400


def test_user_grants_platform_admin_rejected(admin_client):
    r = admin_client.get(f"{PREFIX}/users", headers=_auth())
    admin_id = next(u["id"] for u in r.json()["users"] if u["is_platform_admin"])
    r = admin_client.put(
        f"{PREFIX}/users/{admin_id}/grants", headers=_auth(), json={"services": ["chat"]}
    )
    assert r.status_code == 400


def test_user_grants_not_found(admin_client):
    assert (
        admin_client.get(f"{PREFIX}/users/999999/grants", headers=_auth()).status_code
        == 404
    )
    assert (
        admin_client.put(
            f"{PREFIX}/users/999999/grants", headers=_auth(), json={"services": []}
        ).status_code
        == 404
    )


# --- key grants (clamped to owner ceiling) -------------------------------------
def test_key_grants_clamp_to_owner(admin_client):
    from app.data.db import hash_api_key
    from app.data.models import ApiKey

    _add_source(admin_client, "embedsrc", kind="embed")
    uid = _seed_user("limited", services=["chat"])  # owner ceiling = {chat}
    with dbmod.SessionLocal() as db:
        k = ApiKey(
            label="lk",
            key_hash=hash_api_key("gw_limited_key"),
            key_prefix="gw_lim",
            owner_user_id=uid,
            is_active=True,
        )
        db.add(k)
        db.commit()
        kid = k.id

    r = admin_client.put(
        f"{PREFIX}/keys/{kid}/grants",
        headers=_auth(),
        json={"services": ["chat", "embedsrc"]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["services"] == ["chat"]  # embedsrc clamped away (owner ceiling)

    r = admin_client.get(f"{PREFIX}/keys/{kid}/grants", headers=_auth())
    assert r.json()["services"] == ["chat"]


def test_key_grants_not_found(admin_client):
    assert (
        admin_client.get(f"{PREFIX}/keys/999999/grants", headers=_auth()).status_code
        == 404
    )


# --- team grants ---------------------------------------------------------------
def test_team_grants_put_get(admin_client):
    from app.data.models import Team

    with dbmod.SessionLocal() as db:
        t = Team(name="crew")
        db.add(t)
        db.commit()
        tid = t.id

    r = admin_client.put(
        f"{PREFIX}/teams/{tid}/grants", headers=_auth(), json={"services": ["chat"]}
    )
    assert r.status_code == 200, r.text
    assert r.json()["services"] == ["chat"]
    r = admin_client.get(f"{PREFIX}/teams/{tid}/grants", headers=_auth())
    assert r.json()["services"] == ["chat"]


def test_team_grants_not_found(admin_client):
    assert (
        admin_client.get(f"{PREFIX}/teams/999999/grants", headers=_auth()).status_code
        == 404
    )


# --- source control ------------------------------------------------------------
def test_control_validation(admin_client):
    sid = _add_source(admin_client, "ctrlsrc")
    # no URL configured -> 400
    r = admin_client.post(
        f"{PREFIX}/sources/{sid}/control", headers=_auth(), json={"action": "start"}
    )
    assert r.status_code == 400
    # bad action -> 400
    r = admin_client.post(
        f"{PREFIX}/sources/{sid}/control", headers=_auth(), json={"action": "restart"}
    )
    assert r.status_code == 400
    # not found -> 404
    r = admin_client.post(
        f"{PREFIX}/sources/999999/control", headers=_auth(), json={"action": "start"}
    )
    assert r.status_code == 404


def test_control_success_sends_bearer_token(admin_client, monkeypatch):
    sid = _add_source(admin_client, "ctrlrun")
    admin_client.patch(
        f"{PREFIX}/sources/{sid}",
        headers=_auth(),
        json={
            "control_start_url": "http://h/start",
            "control_stop_url": "http://h/stop",
            "control_token": "sek",
        },
    )
    captured: dict = {}

    class _Resp:
        status_code = 202

    def _cap(url, **kw):
        captured["url"] = url
        captured["headers"] = kw.get("headers")
        return _Resp()

    monkeypatch.setattr("app.web.admin_api.httpx.post", _cap)
    r = admin_client.post(
        f"{PREFIX}/sources/{sid}/control", headers=_auth(), json={"action": "start"}
    )
    assert r.status_code == 200
    assert r.json() == {
        "ok": True,
        "source": "ctrlrun",
        "action": "start",
        "status": 202,
    }
    assert captured["url"] == "http://h/start"
    assert captured["headers"].get("Authorization") == "Bearer sek"


def test_control_upstream_error_502(admin_client, monkeypatch):
    import httpx as _hx

    sid = _add_source(admin_client, "ctrlerr")
    admin_client.patch(
        f"{PREFIX}/sources/{sid}",
        headers=_auth(),
        json={"control_start_url": "http://h/start"},
    )

    def _boom(*a, **k):
        raise _hx.HTTPError("boom")

    monkeypatch.setattr("app.web.admin_api.httpx.post", _boom)
    r = admin_client.post(
        f"{PREFIX}/sources/{sid}/control", headers=_auth(), json={"action": "start"}
    )
    assert r.status_code == 502


def test_control_is_audited(admin_client, monkeypatch):
    sid = _add_source(admin_client, "ctrlaudit")
    admin_client.patch(
        f"{PREFIX}/sources/{sid}",
        headers=_auth(),
        json={"control_start_url": "http://h/start"},
    )

    class _Resp:
        status_code = 200

    monkeypatch.setattr("app.web.admin_api.httpx.post", lambda *a, **k: _Resp())
    admin_client.post(
        f"{PREFIX}/sources/{sid}/control", headers=_auth(), json={"action": "start"}
    )
    with dbmod.SessionLocal() as db:
        rows = (
            db.query(AuditLog)
            .filter(AuditLog.action == "admin_api.source.control")
            .all()
        )
    assert rows, "expected an admin_api.source.control audit row"