"""Admin API: token-authenticated management endpoints (sources, catalog sync, aliases).

Auth REUSES the existing inference API keys, but only keys whose owner is an
active platform admin (``owner.is_platform_admin``). A normal user/team key —
or an orphaned key with no owner — gets 403. This keeps "reuse inference keys"
safe: there is no privilege escalation because the admin role is re-checked on
every call. Every mutation is written to the audit log (``admin_api.*``).

Mounted at ``/api/admin/v1``. The FastAPI app serves this directly: Traefik
only sends ``/v1`` and ``/s/`` to the API nginx, every other path (web UI and
``/api/…``) goes straight to the app container.

Callers: scripts / automation (e.g. an AI assistant) and admins who want to
manage the gateway without the browser UI.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session, joinedload

from ..audit import write_audit
from ..config import API_STYLES, get_settings
from ..crypto_util import encrypt_secret
from ..data.backends import (
    clear_default_for_kind,
    delete_source,
    get_source_by_name,
    normalize_backend,
    normalize_hardware_label,
    rename_source,
    upsert_source,
    validate_backend,
    validate_kind,
    validate_source_name,
)
from ..data.catalog import load_api_key, sync_catalog_from_sources
from ..data.db import get_db
from ..data.models import ApiKey, BackendSource, ModelAlias, dt_is_past
from ..model_aliases import (
    candidate_model_ids,
    delete_alias,
    normalize_alias_id,
    rename_alias,
    upsert_alias,
)

router = APIRouter(prefix="/api/admin/v1")


# ---------------------------------------------------------------------------
# Auth: reuse an inference key, but only when its owner is an active platform
# admin. Mirrors the /v1/models key extraction (x-api-key or Bearer) plus the
# expiry check, then adds the admin gate.
# ---------------------------------------------------------------------------
def require_admin_api_key(
    request: Request, db: Annotated[Session, Depends(get_db)]
) -> ApiKey:
    raw_key = request.headers.get("x-api-key") or ""
    auth = request.headers.get("authorization") or ""
    if not raw_key and auth.lower().startswith("bearer "):
        raw_key = auth[7:].strip()
    if not raw_key:
        raise HTTPException(
            status_code=401,
            detail=(
                "Missing API key — send 'Authorization: Bearer <key>' "
                "or 'x-api-key: <key>'."
            ),
        )
    key = load_api_key(db, raw_key)
    if key is None:
        raise HTTPException(status_code=401, detail="Invalid or inactive API key.")
    if dt_is_past(key.expires_at):
        raise HTTPException(status_code=401, detail="API key expired.")
    owner = key.owner
    if owner is None or not owner.is_platform_admin or not owner.is_active:
        raise HTTPException(
            status_code=403,
            detail=(
                "This API key's owner is not an active platform admin — "
                "admin API access denied."
            ),
        )
    return key


def _kick() -> None:
    from ..data.fleet_status import kick_refresh

    kick_refresh()


# ---------------------------------------------------------------------------
# Serializers (control_token is a secret and is never returned)
# ---------------------------------------------------------------------------
def _source_dict(src: BackendSource) -> dict:
    return {
        "id": src.id,
        "name": src.name,
        "kind": src.kind,
        "address": src.address,
        "is_default": src.is_default,
        "api_style": src.api_style,
        "hardware": src.hardware,
        "temp_guard_enabled": src.temp_guard_enabled,
        "engine_override": src.engine_override,
        "detected_engine": src.detected_engine,
        "max_concurrency": src.max_concurrency,
        "queue_timeout_sec": src.queue_timeout_sec,
        "tdp_watts": src.tdp_watts,
        "disabled": src.disabled,
        "control_start_url": src.control_start_url,
        "control_stop_url": src.control_stop_url,
    }


def _alias_dict(row: ModelAlias) -> dict:
    return {
        "id": row.id,
        "alias_id": row.alias_id,
        "target_model_id": row.target_model_id,
        "preferred_source": row.preferred_source,
        "description": row.description,
        "show_backend": row.show_backend,
        "enabled": row.enabled,
        "kind": row.kind,
        "sort_order": row.sort_order,
        "hide_candidates": row.hide_candidates,
        "candidates": candidate_model_ids(row),
    }


# ---------------------------------------------------------------------------
# Request bodies
# ---------------------------------------------------------------------------
class SourceCreate(BaseModel):
    name: str
    kind: str = "chat"
    address: str = ""
    api_style: str = "auto"
    hardware: str | None = None
    temp_guard_enabled: bool = True
    is_default: bool = False


class SourceUpdate(BaseModel):
    name: str | None = None
    kind: str | None = None
    address: str | None = None
    api_style: str | None = None
    hardware: str | None = None
    temp_guard_enabled: bool | None = None
    is_default: bool | None = None
    engine_override: str | None = None
    max_concurrency: int | None = None
    queue_timeout_sec: int | None = None
    tdp_watts: float | None = None
    disabled: bool | None = None
    control_start_url: str | None = None
    control_stop_url: str | None = None
    control_token: str | None = None


class AliasCreate(BaseModel):
    alias_id: str
    target_model_id: str
    preferred_source: str = ""
    description: str = ""
    show_backend: bool = True
    enabled: bool = True
    sort_order: int = 0
    hide_candidates: bool = True
    candidates: list[str] | None = None


class AliasUpdate(BaseModel):
    alias_id: str | None = None  # rename
    target_model_id: str | None = None
    preferred_source: str | None = None
    description: str | None = None
    show_backend: bool | None = None
    enabled: bool | None = None
    sort_order: int | None = None
    hide_candidates: bool | None = None
    candidates: list[str] | None = None


# ---------------------------------------------------------------------------
# Health / auth probe
# ---------------------------------------------------------------------------
@router.get("/ping")
def admin_ping(
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    owner = key.owner
    return {
        "ok": True,
        "admin": owner.username if owner else None,
        "key_prefix": key.key_prefix,
    }


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------
@router.get("/sources")
def admin_source_list(
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    rows = db.query(BackendSource).order_by(BackendSource.kind, BackendSource.name).all()
    return {"sources": [_source_dict(s) for s in rows]}


@router.post("/sources", status_code=201)
def admin_source_create(
    body: SourceCreate,
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    err = (
        validate_source_name(body.name)
        or validate_kind(body.kind)
        or validate_backend(body.address)
    )
    if err:
        raise HTTPException(status_code=400, detail=err)
    if get_source_by_name(db, body.name.strip().lower()) is not None:
        raise HTTPException(
            status_code=409, detail=f"Source '{body.name}' already exists."
        )
    src = upsert_source(
        db,
        name=body.name,
        kind=body.kind,
        address=body.address,
        route_models="",
        api_style=body.api_style,
        temp_guard_enabled=body.temp_guard_enabled,
        hardware=body.hardware,
        is_default=body.is_default,
    )
    write_audit(
        db,
        actor=key.owner,
        action="admin_api.source.create",
        entity_type="backend_source",
        entity_id=src.id,
        detail=f"{src.name} kind={src.kind} style={src.api_style}",
    )
    db.commit()
    _kick()
    return {"ok": True, "source": _source_dict(src)}


@router.patch("/sources/{source_id}")
def admin_source_update(
    source_id: int,
    body: SourceUpdate,
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    src = db.get(BackendSource, source_id)
    if src is None:
        raise HTTPException(status_code=404, detail="Source not found.")
    data = body.model_dump(exclude_unset=True)
    changed: list[str] = []

    if "address" in data:
        err = validate_backend(data["address"] or "")
        if err:
            raise HTTPException(status_code=400, detail=err)
        src.address = normalize_backend(data["address"])
        changed.append("address")
    if "name" in data and (data["name"] or "").strip():
        err = rename_source(db, src, data["name"])
        if err:
            raise HTTPException(status_code=400, detail=err)
        changed.append("name")
    if "kind" in data and (data["kind"] or "").strip():
        err = validate_kind(data["kind"])
        if err:
            raise HTTPException(status_code=400, detail=err)
        src.kind = data["kind"]
        changed.append("kind")
    if "api_style" in data:
        style = (data["api_style"] or "auto").strip().lower()
        src.api_style = style if style in API_STYLES else "auto"
        changed.append("api_style")
    if "hardware" in data:
        src.hardware = normalize_hardware_label(data["hardware"] or "")
        changed.append("hardware")
    if "temp_guard_enabled" in data:
        src.temp_guard_enabled = bool(data["temp_guard_enabled"])
        changed.append("temp_guard_enabled")
    if "engine_override" in data:
        from ..data.capabilities import ENGINE_PROFILES

        ov = (data["engine_override"] or "").strip()
        src.engine_override = ov if ov in ENGINE_PROFILES else ""
        changed.append("engine_override")
    if "max_concurrency" in data:
        src.max_concurrency = data["max_concurrency"]
        changed.append("max_concurrency")
    if "queue_timeout_sec" in data:
        v = data["queue_timeout_sec"]
        src.queue_timeout_sec = v if (v is not None and v > 0) else None
        changed.append("queue_timeout_sec")
    if "tdp_watts" in data:
        v = data["tdp_watts"]
        src.tdp_watts = v if (v is not None and 0 < v <= 5000.0) else None
        changed.append("tdp_watts")
    for label, field in (("start", "control_start_url"), ("stop", "control_stop_url")):
        if field in data:
            u = (data[field] or "").strip()
            if u and not u.startswith(("http://", "https://")):
                raise HTTPException(
                    status_code=400,
                    detail=f"{label} URL must start with http:// or https://",
                )
            setattr(src, field, u[:512])
            changed.append(field)
    if "control_token" in data and (data["control_token"] or "").strip():
        src.control_token = encrypt_secret(
            data["control_token"].strip(), get_settings().session_secret
        )[:512]
        changed.append("control_token")
    if "is_default" in data:
        if data["is_default"]:
            clear_default_for_kind(db, src.kind, except_id=src.id)
            src.is_default = True
        else:
            src.is_default = False
        changed.append("is_default")
    if "disabled" in data:
        want = bool(data["disabled"])
        if want and not src.disabled:
            active_n = (
                db.query(BackendSource).filter(BackendSource.disabled.is_(False)).count()
            )
            if active_n <= 1:
                raise HTTPException(
                    status_code=400,
                    detail="Keep at least one source active — cannot disable the last one.",
                )
        src.disabled = want
        changed.append("disabled")

    write_audit(
        db,
        actor=key.owner,
        action="admin_api.source.update",
        entity_type="backend_source",
        entity_id=src.id,
        detail=f"{src.name} changed={','.join(changed) or 'nothing'}",
    )
    db.commit()
    _kick()
    return {"ok": True, "source": _source_dict(src)}


@router.delete("/sources/{source_id}")
def admin_source_delete(
    source_id: int,
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    src = db.get(BackendSource, source_id)
    if src is None:
        raise HTTPException(status_code=404, detail="Source not found.")
    name = src.name
    delete_source(db, src)
    write_audit(
        db,
        actor=key.owner,
        action="admin_api.source.delete",
        entity_type="backend_source",
        entity_id=source_id,
        detail=name,
    )
    db.commit()
    _kick()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Catalog sync
# ---------------------------------------------------------------------------
@router.post("/catalog/sync")
def admin_catalog_sync(
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    stats = sync_catalog_from_sources(db)
    write_audit(
        db,
        actor=key.owner,
        action="admin_api.catalog.sync",
        entity_type="catalog_models",
        detail=str(stats),
    )
    db.commit()
    _kick()
    return {"ok": True, "stats": stats}


# ---------------------------------------------------------------------------
# Aliases
# ---------------------------------------------------------------------------
@router.get("/aliases")
def admin_alias_list(
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    rows = (
        db.query(ModelAlias)
        .options(joinedload(ModelAlias.candidates))
        .order_by(ModelAlias.sort_order, ModelAlias.alias_id)
        .all()
    )
    return {"aliases": [_alias_dict(r) for r in rows]}


@router.post("/aliases", status_code=201)
def admin_alias_create(
    body: AliasCreate,
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    row = upsert_alias(
        db,
        alias_id=body.alias_id,
        target_model_id=body.target_model_id,
        preferred_source=body.preferred_source,
        description=body.description,
        show_backend=body.show_backend,
        enabled=body.enabled,
        sort_order=body.sort_order,
        hide_candidates=body.hide_candidates,
        candidates=body.candidates,
    )
    if row is None:
        raise HTTPException(
            status_code=400,
            detail="Invalid alias_id or target_model_id.",
        )
    write_audit(
        db,
        actor=key.owner,
        action="admin_api.alias.create",
        entity_type="model_alias",
        entity_id=row.id,
        detail=f"{row.alias_id}->{row.target_model_id}",
    )
    db.commit()
    return {"ok": True, "alias": _alias_dict(row)}


@router.patch("/aliases/{alias_id}")
def admin_alias_update(
    alias_id: str,
    body: AliasUpdate,
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    mid = normalize_alias_id(alias_id)
    row = (
        db.query(ModelAlias)
        .options(joinedload(ModelAlias.candidates))
        .filter(ModelAlias.alias_id == mid)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Alias not found.")
    data = body.model_dump(exclude_unset=True)
    # Merge-update fields FIRST (upsert_alias locates the row by its CURRENT
    # alias_id), then apply an optional rename. The reverse order orphans the
    # lookup — the rename is unflushed, so upsert_alias would not find the row
    # and try to INSERT a duplicate alias_id (UNIQUE violation).
    target = data.get("target_model_id")
    target = target if (target or "").strip() else row.target_model_id
    row2 = upsert_alias(
        db,
        alias_id=row.alias_id,
        target_model_id=target,
        preferred_source=data.get("preferred_source", row.preferred_source),
        description=data.get("description", row.description),
        show_backend=data.get("show_backend", row.show_backend),
        enabled=data.get("enabled", row.enabled),
        sort_order=data.get("sort_order", row.sort_order),
        hide_candidates=data.get("hide_candidates", row.hide_candidates),
        candidates=data.get("candidates"),
    )
    if row2 is None:
        raise HTTPException(status_code=400, detail="Invalid target_model_id.")
    new_alias = (data.get("alias_id") or "").strip()
    if new_alias and new_alias != row2.alias_id:
        renamed = rename_alias(db, row2, new_alias)
        if renamed is None:
            raise HTTPException(
                status_code=400, detail="Invalid or already-taken alias_id."
            )
    write_audit(
        db,
        actor=key.owner,
        action="admin_api.alias.update",
        entity_type="model_alias",
        entity_id=row2.id,
        detail=f"{row2.alias_id}->{row2.target_model_id}",
    )
    db.commit()
    return {"ok": True, "alias": _alias_dict(row2)}


@router.delete("/aliases/{alias_id}")
def admin_alias_delete(
    alias_id: str,
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    row = (
        db.query(ModelAlias)
        .filter(ModelAlias.alias_id == normalize_alias_id(alias_id))
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Alias not found.")
    aid = row.alias_id
    rid = row.id
    delete_alias(db, aid)
    write_audit(
        db,
        actor=key.owner,
        action="admin_api.alias.delete",
        entity_type="model_alias",
        entity_id=rid,
        detail=aid,
    )
    db.commit()
    return {"ok": True}