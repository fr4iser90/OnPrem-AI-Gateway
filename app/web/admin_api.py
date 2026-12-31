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

import secrets
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session, joinedload

from ..audit import write_audit
from ..config import API_STYLES, get_settings
from ..crypto_util import decrypt_secret, encrypt_secret
from ..data.backends import (
    clear_default_for_kind,
    delete_source,
    get_source_by_name,
    normalize_backend,
    normalize_hardware_label,
    rename_source,
    source_names,
    upsert_source,
    validate_backend,
    validate_kind,
    validate_source_name,
)
from ..data.catalog import get_catalog_entry, load_api_key, sync_catalog_from_sources
from ..data.db import get_db, hash_password
from ..data.models import (
    ApiKey,
    BackendSource,
    ModelAlias,
    Team,
    WebUser,
    dt_is_past,
)
from ..model_aliases import (
    candidate_model_ids,
    delete_alias,
    normalize_alias_id,
    rename_alias,
    upsert_alias,
)

def _require_api_enabled(db: Annotated[Session, Depends(get_db)]) -> None:
    """Master switch (Settings → Access): off → every admin route is rejected.

    Runs before the key gate, so a disabled API answers 403 even without a
    key — a real kill switch for installs that never use the API.
    """
    from .accounts import get_auth_settings

    if not get_auth_settings(db).admin_api_enabled:
        raise HTTPException(
            status_code=403,
            detail="Admin API is disabled — enable it under Settings → Access.",
        )


router = APIRouter(prefix="/api/admin/v1", dependencies=[Depends(_require_api_enabled)])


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


def _check_services(db: Session, services: list[str]) -> list[str]:
    """Normalize + validate service names against the existing sources."""
    names = set(source_names(db))
    out: list[str] = []
    for s in services:
        s = (s or "").strip().lower()
        if not s:
            continue
        if s not in names:
            raise HTTPException(status_code=400, detail=f"Unknown source: '{s}'")
        if s not in out:
            out.append(s)
    return out


def _grant_payload(target) -> dict:
    """Current service grants + model allowlist of a user/team/key row."""
    return {
        "services": sorted({g.service for g in target.service_grants}),
        "models": [[m.service, m.model_name] for m in target.model_allowlists],
    }


def _user_dict(u: WebUser) -> dict:
    return {
        "id": u.id,
        "username": u.username,
        "email": u.email,
        "is_platform_admin": u.is_platform_admin,
        "is_active": u.is_active,
        "must_change_password": u.must_change_password,
        "services": sorted({g.service for g in u.service_grants}),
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


class GrantUpdate(BaseModel):
    """Replace one grant target's service grants + model allowlist.

    ``services`` are source names; ``models`` are ``[service, model]`` pairs.
    Empty ``models`` = every enabled model of the granted services (the
    "no allowlist rows" convention). Empty ``services`` on a *key* inherits the
    owner's full access (matches the UI's "none checked = all from grant");
    empty services on a user/team grant nothing.
    """

    services: list[str] = []
    models: list[tuple[str, str]] = []


class ControlAction(BaseModel):
    action: str  # "start" | "stop"


class UserCreate(BaseModel):
    email: str
    password: str
    username: str | None = None
    is_platform_admin: bool = False
    send_welcome_email: bool = False
    welcome_note: str = ""


class UserUpdate(BaseModel):
    is_active: bool | None = None


class CatalogNoteUpdate(BaseModel):
    source_name: str
    model_id: str
    short_note: str = ""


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


@router.patch("/catalog/models")
def admin_catalog_note_update(
    body: CatalogNoteUpdate,
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    """Set (or clear) the admin note of one catalog model.

    The note is what /v1/models sends as ``description`` and what /v1/help
    lists under ``descriptions`` — the right place for model-centric facts
    clients should know (the real model behind a placeholder id, the
    quantization, …). Every key holder can read it: keep it free of host
    names and addresses. An empty string clears the note.
    """
    row = get_catalog_entry(
        db, (body.source_name or "").strip(), (body.model_id or "").strip()
    )
    if row is None:
        raise HTTPException(
            status_code=404,
            detail="Catalog model not found — run a catalog sync first.",
        )
    row.short_note = (body.short_note or "").strip()[:512]
    write_audit(
        db,
        actor=key.owner,
        action="admin_api.catalog.note",
        entity_type="catalog_models",
        entity_id=row.id,
        detail=f"{row.source_name}/{row.model_id} note={row.short_note[:80]!r}",
    )
    db.commit()
    return {
        "ok": True,
        "source": row.source_name,
        "model_id": row.model_id,
        "short_note": row.short_note,
    }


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


# ---------------------------------------------------------------------------
# Users: create + activate/deactivate
# (password reset and hard delete deliberately stay UI-only)
# ---------------------------------------------------------------------------
@router.post("/users", status_code=201)
def admin_user_create(
    body: UserCreate,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    """Create a user — same rules as the UI's /users/new form.

    Email is required (it is the login; password reset works on it); the
    username is optional and gets a pending handle until first login. New
    non-admin users receive the configured default source grants, exactly
    like the UI. ``send_welcome_email`` reuses the SMTP welcome flow and is
    validated BEFORE anything is created — without SMTP the call fails with
    400 and no half-created account is left behind.
    """
    from ..data.grants import configured_default_sources, sync_user_grants
    from ..mailer import MailError, get_smtp, send_mail, smtp_ready
    from .accounts import (
        pending_username_for_id,
        user_display_name,
        validate_username,
    )
    from .platform.users import _welcome_mail_body
    from .shared import _teams_on, api_base_for_ui

    email_n = (body.email or "").strip().lower()
    password = body.password or ""
    username_raw = (body.username or "").strip()
    if not email_n:
        raise HTTPException(
            status_code=400, detail="email is required (login + password reset)."
        )
    if len(password) < 8:
        raise HTTPException(
            status_code=400, detail="password must be at least 8 characters."
        )
    if db.query(WebUser).filter(WebUser.email == email_n).first():
        raise HTTPException(
            status_code=409, detail=f"Email '{email_n}' already exists."
        )
    if username_raw:
        err = validate_username(username_raw)
        if err:
            raise HTTPException(status_code=400, detail=err)
        if db.query(WebUser).filter(WebUser.username == username_raw).first():
            raise HTTPException(
                status_code=409, detail=f"Username '{username_raw}' already exists."
            )
    if body.send_welcome_email and not smtp_ready(get_smtp(db)):
        raise HTTPException(
            status_code=400,
            detail="SMTP is not configured — cannot send the welcome email.",
        )
    must_change = not username_raw

    target = WebUser(
        username=username_raw or f"pending-tmp-{secrets.token_hex(8)}",
        email=email_n,
        password_hash=hash_password(password),
        is_active=True,
        is_platform_admin=bool(body.is_platform_admin),
        must_change_password=must_change,
    )
    db.add(target)
    db.flush()
    if not username_raw:
        target.username = pending_username_for_id(target.id)
    if not target.is_platform_admin and not _teams_on(db):
        sync_user_grants(db, target, configured_default_sources(db))
    write_audit(
        db,
        actor=key.owner,
        action="admin_api.user.create",
        entity_type="user",
        entity_id=target.id,
        detail=user_display_name(target),
    )
    db.commit()

    mail_state: str | None = None
    if body.send_welcome_email:
        cfg = get_smtp(db)
        public = (cfg.public_base_url if cfg else "") or str(request.base_url)
        base = public.rstrip("/")
        try:
            send_mail(
                db,
                to_email=email_n,
                subject="Your OnPrem AI Gateway account",
                body_text=_welcome_mail_body(
                    target=target,
                    email=email_n,
                    password=password,
                    login_url=f"{base}/login",
                    keys_url=f"{base}/keys",
                    api_base=api_base_for_ui(request, db),
                    must_change_password=must_change,
                    personal_note=(body.welcome_note or "").strip()[:2000],
                ),
            )
            write_audit(
                db,
                actor=key.owner,
                action="admin_api.user.welcome_mail",
                entity_type="user",
                entity_id=target.id,
                detail=email_n,
            )
            mail_state = "sent"
        except MailError as exc:
            mail_state = f"failed: {exc}"
        db.commit()
    return {"ok": True, "user": _user_dict(target), "welcome_email": mail_state}


@router.patch("/users/{user_id}")
def admin_user_update(
    user_id: int,
    body: UserUpdate,
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    """Activate / deactivate a user — deactivation instead of deletion.

    A deactivated user cannot log in and their keys lose admin-API access
    (the owner must be active). Deactivating your own account is rejected so
    an admin cannot lock themselves out.
    """
    u = db.get(WebUser, user_id)
    if u is None:
        raise HTTPException(status_code=404, detail="User not found.")
    data = body.model_dump(exclude_unset=True)
    if "is_active" not in data:
        raise HTTPException(
            status_code=400, detail="Nothing to update — send 'is_active'."
        )
    if not data["is_active"] and key.owner is not None and key.owner.id == u.id:
        raise HTTPException(
            status_code=400, detail="You cannot deactivate your own account."
        )
    u.is_active = bool(data["is_active"])
    write_audit(
        db,
        actor=key.owner,
        action="admin_api.user.update",
        entity_type="user",
        entity_id=u.id,
        detail=f"{u.username} is_active={u.is_active}",
    )
    db.commit()
    return {"ok": True, "user": _user_dict(u)}


# ---------------------------------------------------------------------------
# Grant targets: users / teams / keys (read-only listings to find IDs)
# ---------------------------------------------------------------------------
@router.get("/users")
def admin_user_list(
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    rows = (
        db.query(WebUser)
        .options(joinedload(WebUser.service_grants))
        .order_by(WebUser.username)
        .all()
    )
    return {
        "users": [
            {
                "id": u.id,
                "username": u.username,
                "is_platform_admin": u.is_platform_admin,
                "is_active": u.is_active,
                "services": sorted({g.service for g in u.service_grants}),
            }
            for u in rows
        ]
    }


@router.get("/teams")
def admin_team_list(
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    rows = (
        db.query(Team)
        .options(joinedload(Team.service_grants))
        .order_by(Team.name)
        .all()
    )
    return {
        "teams": [
            {
                "id": t.id,
                "name": t.name,
                "services": sorted({g.service for g in t.service_grants}),
            }
            for t in rows
        ]
    }


@router.get("/keys")
def admin_key_list(
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    rows = (
        db.query(ApiKey)
        .options(joinedload(ApiKey.owner), joinedload(ApiKey.team))
        .order_by(ApiKey.id)
        .all()
    )
    return {
        "keys": [
            {
                "id": k.id,
                "label": k.label,
                "key_prefix": k.key_prefix,
                "owner": k.owner.username if k.owner else None,
                "team": k.team.name if k.team else None,
                "is_active": k.is_active,
                "services": sorted({g.service for g in k.service_grants}),
            }
            for k in rows
        ]
    }


# ---------------------------------------------------------------------------
# Grants: service grants + model allowlists per user / team / key
# ---------------------------------------------------------------------------
@router.get("/users/{user_id}/grants")
def admin_user_grants_get(
    user_id: int,
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    u = db.get(WebUser, user_id)
    if u is None:
        raise HTTPException(status_code=404, detail="User not found.")
    return {"id": u.id, "username": u.username, **_grant_payload(u)}


@router.put("/users/{user_id}/grants")
def admin_user_grants_put(
    user_id: int,
    body: GrantUpdate,
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    from ..data.grants import normalize_model_allowlist, sync_user_grants, sync_user_models

    u = db.get(WebUser, user_id)
    if u is None:
        raise HTTPException(status_code=404, detail="User not found.")
    if u.is_platform_admin:
        raise HTTPException(
            status_code=400,
            detail="Platform admins have full access — their grants are not editable.",
        )
    services = _check_services(db, body.services)
    models = normalize_model_allowlist(db, services, [tuple(m) for m in body.models])
    sync_user_grants(db, u, services)
    sync_user_models(db, u, models)
    write_audit(
        db,
        actor=key.owner,
        action="admin_api.grant.update",
        entity_type="user",
        entity_id=u.id,
        detail=f"services={services} models={[list(m) for m in models]}",
    )
    db.commit()
    return {
        "ok": True,
        "id": u.id,
        "username": u.username,
        "services": services,
        "models": [list(m) for m in models],
    }


@router.get("/teams/{team_id}/grants")
def admin_team_grants_get(
    team_id: int,
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    t = db.get(Team, team_id)
    if t is None:
        raise HTTPException(status_code=404, detail="Team not found.")
    return {"id": t.id, "name": t.name, **_grant_payload(t)}


@router.put("/teams/{team_id}/grants")
def admin_team_grants_put(
    team_id: int,
    body: GrantUpdate,
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    from ..data.grants import normalize_model_allowlist
    from .shared import _sync_team_grants, _sync_team_models

    t = db.get(Team, team_id)
    if t is None:
        raise HTTPException(status_code=404, detail="Team not found.")
    services = _check_services(db, body.services)
    models = normalize_model_allowlist(db, services, [tuple(m) for m in body.models])
    _sync_team_grants(db, t, services)
    _sync_team_models(db, t, models)
    write_audit(
        db,
        actor=key.owner,
        action="admin_api.grant.update",
        entity_type="team",
        entity_id=t.id,
        detail=f"services={services} models={[list(m) for m in models]}",
    )
    db.commit()
    return {
        "ok": True,
        "id": t.id,
        "name": t.name,
        "services": services,
        "models": [list(m) for m in models],
    }


@router.get("/keys/{key_id}/grants")
def admin_key_grants_get(
    key_id: int,
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    k = db.get(ApiKey, key_id)
    if k is None:
        raise HTTPException(status_code=404, detail="API key not found.")
    return {"id": k.id, "label": k.label, **_grant_payload(k)}


@router.put("/keys/{key_id}/grants")
def admin_key_grants_put(
    key_id: int,
    body: GrantUpdate,
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    from ..data.grants import (
        ceiling_for_key,
        clamp_models,
        clamp_services,
        normalize_model_allowlist,
    )
    from .shared import _sync_key_grants, _sync_key_models

    k = db.get(ApiKey, key_id)
    if k is None:
        raise HTTPException(status_code=404, detail="API key not found.")
    # A key can never exceed its owner's (or team's) ceiling — clamp like the UI.
    ceil = ceiling_for_key(db, k)
    services = clamp_services(_check_services(db, body.services), ceil, db)
    models = clamp_models([tuple(m) for m in body.models], ceil)
    models = normalize_model_allowlist(db, services, models)
    _sync_key_grants(db, k, services)
    _sync_key_models(db, k, models)
    write_audit(
        db,
        actor=key.owner,
        action="admin_api.grant.update",
        entity_type="api_key",
        entity_id=k.id,
        detail=f"services={services} models={[list(m) for m in models]}",
    )
    db.commit()
    return {
        "ok": True,
        "id": k.id,
        "label": k.label,
        "services": services,
        "models": [list(m) for m in models],
    }


# ---------------------------------------------------------------------------
# Source start/stop control (mirrors the web UI /services/{id}/control)
# ---------------------------------------------------------------------------
@router.post("/sources/{source_id}/control")
def admin_source_control(
    source_id: int,
    body: ControlAction,
    db: Annotated[Session, Depends(get_db)],
    key: Annotated[ApiKey, Depends(require_admin_api_key)],
):
    """POST the configured start/stop endpoint of a source.

    The gateway never interprets the response beyond the HTTP status — the
    host-side controller does the actual work. Hard 10 s timeout, redirects are
    not followed, and every attempt (success or failure) is audited.
    """
    action = (body.action or "").strip().lower()
    src = db.get(BackendSource, source_id)
    if src is None:
        raise HTTPException(status_code=404, detail="Source not found.")
    if action not in ("start", "stop"):
        raise HTTPException(
            status_code=400, detail="action must be 'start' or 'stop'."
        )
    url = (src.control_start_url if action == "start" else src.control_stop_url) or ""
    if not url:
        raise HTTPException(
            status_code=400,
            detail=f"No {action} endpoint configured for '{src.name}'.",
        )

    headers: dict[str, str] = {}
    if src.control_token:
        try:
            token = decrypt_secret(src.control_token, get_settings().session_secret)
        except ValueError as exc:
            raise HTTPException(status_code=500, detail=f"Control token error: {exc}")
        if token:
            headers["Authorization"] = f"Bearer {token}"

    try:
        resp = httpx.post(url, timeout=10.0, follow_redirects=False, headers=headers)
        status = resp.status_code
    except httpx.HTTPError as exc:
        write_audit(
            db,
            actor=key.owner,
            action="admin_api.source.control",
            entity_type="backend_source",
            entity_id=src.id,
            detail=f"{src.name} {action} -> error ({exc.__class__.__name__})",
        )
        db.commit()
        raise HTTPException(
            status_code=502,
            detail=f"Control call to '{src.name}' failed: {exc.__class__.__name__}",
        )

    ok = status < 300
    write_audit(
        db,
        actor=key.owner,
        action="admin_api.source.control",
        entity_type="backend_source",
        entity_id=src.id,
        detail=f"{src.name} {action} -> HTTP {status}",
    )
    db.commit()
    return {"ok": ok, "source": src.name, "action": action, "status": status}