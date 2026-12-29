"""Admin backup: export/import gateway config (no secrets by default).

Callers: app/web/platform/backup.py (Settings → Backup).
No prior backup module. Schema: JSON object schema_version=1 with
auth_settings, backend_sources, model_aliases, catalog_models, users,
teams, smtp (no passwords/API keys). User: "jo kannst du alles implementieren?"
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload

from .data.models import (
    AuthSettings,
    BackendSource,
    CatalogModel,
    ModelAlias,
    ModelAllowlist,
    ServiceGrant,
    SmtpConfig,
    Team,
    TeamMember,
    WebUser,
)
from .model_aliases import candidate_model_ids, upsert_alias

SCHEMA_VERSION = 1

_AUTH_EXPORT_FIELDS = (
    "allow_self_registration",
    "require_email",
    "teams_enabled",
    "anonymize_client_ip",
    "retention_days",
    "monthly_usage_report",
    "auto_vl_routing",
    "auto_model_default",
    "auto_model_quality",
    "auto_model_long",
    "fleet_alias_follow",
    "unknown_model_fallback_auto",
    "max_keys_per_user",
    "pool_window_hours",
    "pool_tokens_per_unit",
    "pool_min_cost",
    "pool_watt_weight",
    "pool_tokens_per_sec",
    "pool_model_weights_enabled",
    "preflight_upstream",
    "load_aware_routing",
    "routing_strategy",
    "source_admission_enabled",
    "source_queue_timeout_sec",
    "source_admission_max_hold_sec",
    "catalog_prune_on_sync",
    "soft_sampling_defaults",
    "catalog_auto_sync",
    "catalog_auto_sync_minutes",
    "default_grant_sources",
    "default_grant_models",
    "show_global_stats",
    "operator_name",
    "operator_address",
    "operator_email",
    "operator_phone",
)


def _iso_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _user_ref(u: WebUser | None) -> str:
    if u is None:
        return ""
    return (u.email or "").strip().lower() or (u.username or "").strip()


def _grants_for(
    db: Session, *, user_id: int | None = None, team_id: int | None = None
) -> dict[str, Any]:
    sq = db.query(ServiceGrant)
    mq = db.query(ModelAllowlist)
    if user_id is not None:
        sq = sq.filter(ServiceGrant.user_id == user_id)
        mq = mq.filter(ModelAllowlist.user_id == user_id)
    elif team_id is not None:
        sq = sq.filter(ServiceGrant.team_id == team_id)
        mq = mq.filter(ModelAllowlist.team_id == team_id)
    else:
        return {"services": [], "models": []}
    return {
        "services": sorted(
            {(g.service or "").strip() for g in sq.all() if (g.service or "").strip()}
        ),
        "models": sorted(
            {
                f"{(m.service or '').strip()}:{(m.model_name or '').strip()}"
                for m in mq.all()
                if (m.service or "").strip() and (m.model_name or "").strip()
            }
        ),
    }


def build_export(db: Session) -> dict[str, Any]:
    auth = db.query(AuthSettings).first()
    auth_blob: dict[str, Any] = {}
    if auth is not None:
        for name in _AUTH_EXPORT_FIELDS:
            if hasattr(auth, name):
                auth_blob[name] = getattr(auth, name)

    sources = []
    for s in db.query(BackendSource).order_by(BackendSource.kind, BackendSource.name).all():
        sources.append(
            {
                "name": s.name,
                "kind": s.kind,
                "address": s.address or "",
                "is_default": bool(s.is_default),
                "route_models": s.route_models or "",
                "api_style": s.api_style or "auto",
                "hardware": s.hardware or "",
                "engine_override": s.engine_override or "",
                "max_concurrency": s.max_concurrency,
                "queue_timeout_sec": s.queue_timeout_sec,
                "temp_guard_enabled": bool(s.temp_guard_enabled),
                "disabled": bool(s.disabled),
                "control_start_url": s.control_start_url or "",
                "control_stop_url": s.control_stop_url or "",
            }
        )

    aliases = []
    for row in (
        db.query(ModelAlias)
        .options(joinedload(ModelAlias.candidates))
        .order_by(ModelAlias.sort_order, ModelAlias.alias_id)
        .all()
    ):
        aliases.append(
            {
                "alias_id": row.alias_id,
                "target_model_id": row.target_model_id or "",
                "preferred_source": row.preferred_source or "",
                "description": row.description or "",
                "show_backend": bool(row.show_backend),
                "enabled": bool(row.enabled),
                "kind": row.kind or "chat",
                "sort_order": int(row.sort_order or 0),
                "hide_candidates": bool(row.hide_candidates),
                "candidates": candidate_model_ids(row),
            }
        )

    catalog = []
    for c in (
        db.query(CatalogModel)
        .order_by(CatalogModel.source_name, CatalogModel.model_id)
        .all()
    ):
        catalog.append(
            {
                "source_name": c.source_name,
                "kind": c.kind,
                "model_id": c.model_id,
                "enabled": bool(c.enabled),
                "sort_order": int(c.sort_order or 0),
                "tags": c.tags or "",
                "short_note": c.short_note or "",
                "docs_url": c.docs_url or "",
                "recommended_sampling": c.recommended_sampling or "",
                "usage_weight": float(c.usage_weight or 1.0),
                "disabled_by": c.disabled_by or "",
            }
        )

    users = []
    for u in db.query(WebUser).order_by(WebUser.id).all():
        ref = _user_ref(u)
        if not ref:
            continue
        users.append(
            {
                "ref": ref,
                "username": u.username or "",
                "email": (u.email or "").strip().lower(),
                "is_platform_admin": bool(u.is_platform_admin),
                "is_active": bool(u.is_active),
                "grants": _grants_for(db, user_id=u.id),
            }
        )

    teams = []
    for t in db.query(Team).order_by(Team.name).all():
        member_refs = []
        for m in db.query(TeamMember).filter(TeamMember.team_id == t.id).all():
            wu = db.get(WebUser, m.user_id)
            r = _user_ref(wu)
            if r:
                member_refs.append(r)
        teams.append(
            {
                "name": t.name,
                "grants": _grants_for(db, team_id=t.id),
                "members": sorted(set(member_refs)),
            }
        )

    smtp = db.query(SmtpConfig).first()
    smtp_blob = {
        "enabled": bool(smtp.enabled) if smtp else False,
        "host": (smtp.host if smtp else "") or "",
        "port": int(smtp.port) if smtp else 587,
        "from_email": (smtp.from_email if smtp else "") or "",
        "from_name": (smtp.from_name if smtp else "") or "",
        "use_tls": bool(smtp.use_tls) if smtp else True,
        "use_ssl": bool(smtp.use_ssl) if smtp else False,
        "public_base_url": (smtp.public_base_url if smtp else "") or "",
    }

    return {
        "schema_version": SCHEMA_VERSION,
        "exported_at": _iso_now(),
        "auth_settings": auth_blob,
        "backend_sources": sources,
        "model_aliases": aliases,
        "catalog_models": catalog,
        "users": users,
        "teams": teams,
        "smtp": smtp_blob,
    }


def _find_user(db: Session, ref: str) -> WebUser | None:
    r = (ref or "").strip()
    if not r:
        return None
    low = r.lower()
    return (
        db.query(WebUser)
        .filter(or_(WebUser.email == low, WebUser.username == r, WebUser.username == low))
        .first()
    )


def _replace_user_grants(db: Session, user: WebUser, grants: dict[str, Any]) -> None:
    db.query(ServiceGrant).filter(ServiceGrant.user_id == user.id).delete()
    db.query(ModelAllowlist).filter(ModelAllowlist.user_id == user.id).delete()
    for svc in grants.get("services") or []:
        s = (svc or "").strip()
        if s:
            db.add(ServiceGrant(user_id=user.id, service=s[:64]))
    for raw in grants.get("models") or []:
        text = (raw or "").strip()
        if ":" not in text:
            continue
        svc, model = text.split(":", 1)
        svc, model = svc.strip(), model.strip()
        if svc and model:
            db.add(
                ModelAllowlist(
                    user_id=user.id, service=svc[:64], model_name=model[:256]
                )
            )


def _replace_team_grants(db: Session, team: Team, grants: dict[str, Any]) -> None:
    db.query(ServiceGrant).filter(ServiceGrant.team_id == team.id).delete()
    db.query(ModelAllowlist).filter(ModelAllowlist.team_id == team.id).delete()
    for svc in grants.get("services") or []:
        s = (svc or "").strip()
        if s:
            db.add(ServiceGrant(team_id=team.id, service=s[:64]))
    for raw in grants.get("models") or []:
        text = (raw or "").strip()
        if ":" not in text:
            continue
        svc, model = text.split(":", 1)
        svc, model = svc.strip(), model.strip()
        if svc and model:
            db.add(
                ModelAllowlist(
                    team_id=team.id, service=svc[:64], model_name=model[:256]
                )
            )


def apply_import(
    db: Session,
    payload: dict[str, Any],
    *,
    dry_run: bool = False,
    conflict: str = "replace",
) -> dict[str, int]:
    """Apply export payload. conflict: replace | skip."""
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    ver = int(payload.get("schema_version") or 0)
    if ver != SCHEMA_VERSION:
        raise ValueError(f"unsupported schema_version {ver} (want {SCHEMA_VERSION})")

    stats = {
        "sources": 0,
        "aliases": 0,
        "catalog": 0,
        "auth": 0,
        "users_grants": 0,
        "teams": 0,
        "smtp": 0,
        "skipped": 0,
    }
    skip = conflict == "skip"

    auth_blob = payload.get("auth_settings") or {}
    if auth_blob:
        auth = db.query(AuthSettings).first()
        if auth is None:
            auth = AuthSettings()
            db.add(auth)
            db.flush()
        for name in _AUTH_EXPORT_FIELDS:
            if name in auth_blob and hasattr(auth, name):
                setattr(auth, name, auth_blob[name])
        stats["auth"] = 1

    from .data.backends import get_source_by_name, upsert_source

    for raw in payload.get("backend_sources") or []:
        if not isinstance(raw, dict):
            continue
        name = (raw.get("name") or "").strip().lower()
        if not name:
            continue
        existing = get_source_by_name(db, name)
        if existing is not None and skip:
            stats["skipped"] += 1
            continue
        src = upsert_source(
            db,
            name=name,
            kind=(raw.get("kind") or "chat").strip() or "chat",
            address=(raw.get("address") or "").strip(),
            is_default=bool(raw.get("is_default")),
            route_models=raw.get("route_models") or "",
            api_style=(raw.get("api_style") or "auto").strip() or "auto",
            hardware=(raw.get("hardware") or "").strip() or None,
            temp_guard_enabled=bool(raw.get("temp_guard_enabled", True)),
        )
        src.engine_override = (raw.get("engine_override") or "")[:64]
        src.control_start_url = (raw.get("control_start_url") or "")[:512]
        src.control_stop_url = (raw.get("control_stop_url") or "")[:512]
        src.max_concurrency = raw.get("max_concurrency")
        src.queue_timeout_sec = raw.get("queue_timeout_sec")
        src.is_default = bool(raw.get("is_default"))
        src.disabled = bool(raw.get("disabled"))
        stats["sources"] += 1

    for raw in payload.get("model_aliases") or []:
        if not isinstance(raw, dict):
            continue
        aid = (raw.get("alias_id") or "").strip()
        target = (raw.get("target_model_id") or "").strip()
        if not aid or not target:
            continue
        existing = db.query(ModelAlias).filter(ModelAlias.alias_id == aid).first()
        if existing is not None and skip:
            stats["skipped"] += 1
            continue
        upsert_alias(
            db,
            alias_id=aid,
            target_model_id=target,
            preferred_source=raw.get("preferred_source") or "",
            description=raw.get("description") or "",
            show_backend=bool(raw.get("show_backend", True)),
            enabled=bool(raw.get("enabled", True)),
            kind=(raw.get("kind") or "chat").strip() or "chat",
            sort_order=int(raw.get("sort_order") or 0),
            hide_candidates=bool(raw.get("hide_candidates", True)),
            candidates=list(raw.get("candidates") or [target]),
        )
        stats["aliases"] += 1

    for raw in payload.get("catalog_models") or []:
        if not isinstance(raw, dict):
            continue
        src_name = (raw.get("source_name") or "").strip().lower()
        mid = (raw.get("model_id") or "").strip()
        if not src_name or not mid:
            continue
        row = (
            db.query(CatalogModel)
            .filter(CatalogModel.source_name == src_name, CatalogModel.model_id == mid)
            .first()
        )
        if row is None:
            row = CatalogModel(
                source_name=src_name,
                kind=(raw.get("kind") or "chat").strip() or "chat",
                model_id=mid,
            )
            db.add(row)
        elif skip:
            stats["skipped"] += 1
            continue
        row.kind = (raw.get("kind") or row.kind or "chat").strip() or "chat"
        row.enabled = bool(raw.get("enabled", True))
        row.sort_order = int(raw.get("sort_order") or 0)
        row.tags = (raw.get("tags") or "")[:512]
        row.short_note = (raw.get("short_note") or "")[:512]
        row.docs_url = (raw.get("docs_url") or "")[:512]
        row.recommended_sampling = raw.get("recommended_sampling") or ""
        try:
            row.usage_weight = float(raw.get("usage_weight") or 1.0)
        except (TypeError, ValueError):
            row.usage_weight = 1.0
        row.disabled_by = (raw.get("disabled_by") or "")[:16]
        stats["catalog"] += 1

    for raw in payload.get("users") or []:
        if not isinstance(raw, dict):
            continue
        user = _find_user(
            db, raw.get("ref") or raw.get("email") or raw.get("username") or ""
        )
        if user is None:
            stats["skipped"] += 1
            continue
        grants = raw.get("grants") or {}
        if skip and (
            db.query(ServiceGrant).filter(ServiceGrant.user_id == user.id).first()
            is not None
        ):
            stats["skipped"] += 1
            continue
        _replace_user_grants(db, user, grants)
        stats["users_grants"] += 1

    for raw in payload.get("teams") or []:
        if not isinstance(raw, dict):
            continue
        name = (raw.get("name") or "").strip()
        if not name:
            continue
        team = db.query(Team).filter(Team.name == name).first()
        if team is None:
            team = Team(name=name[:128])
            db.add(team)
            db.flush()
        elif skip:
            stats["skipped"] += 1
            continue
        _replace_team_grants(db, team, raw.get("grants") or {})
        for mref in raw.get("members") or []:
            wu = _find_user(db, mref)
            if wu is None:
                continue
            exists = (
                db.query(TeamMember)
                .filter(TeamMember.team_id == team.id, TeamMember.user_id == wu.id)
                .first()
            )
            if exists is None:
                db.add(TeamMember(team_id=team.id, user_id=wu.id))
        stats["teams"] += 1

    smtp_blob = payload.get("smtp") or {}
    if smtp_blob:
        smtp = db.query(SmtpConfig).first()
        if smtp is None:
            smtp = SmtpConfig()
            db.add(smtp)
        for key in (
            "enabled",
            "host",
            "port",
            "from_email",
            "from_name",
            "use_tls",
            "use_ssl",
            "public_base_url",
        ):
            if key in smtp_blob:
                setattr(smtp, key, smtp_blob[key])
        stats["smtp"] = 1

    if dry_run:
        db.rollback()
    else:
        db.flush()
    return stats
