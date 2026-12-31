"""User help at GET /help. Mounted from portal/__init__.py.

Reads AuthSettings + ModelAlias + grants (no writes). Everything the page
advertises — API examples, recommended ids, the alias list — is filtered by
the logged-in user's access ceiling, the same visibility family as GET /v1/help
(per key) and GET /v1/models, so a user never sees something they may not call.
Platform admins (unrestricted ceiling) keep the full page.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ...config import KINDS
from ...data.catalog import context_length_for_model, list_catalog
from ...data.db import get_db
from ...data.grants import (
    catalog_groups_for_ceiling,
    ceiling_from_user,
    load_user_with_grants,
    services_for_ceiling,
)
from ...data.models import CatalogModel, WebUser
from ...model_aliases import alias_visible_for_allow, list_aliases
from ..accounts import get_auth_settings
from ..session import require_user
from ..shared import api_base_for_ui, templates

router = APIRouter()


@router.get("/help", response_class=HTMLResponse)
def help_page(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_user)],
):
    auth = get_auth_settings(db)
    # Per-request context budget per model id, so help can tell clients what
    # context window to configure (first catalog row wins for dup ids).
    ctx_by_model: dict[str, int | None] = {}
    for row in list_catalog(db):
        mid = (row.model_id or "").strip()
        if mid and mid not in ctx_by_model:
            ctx_by_model[mid] = context_length_for_model(row)

    # --- What may this user actually call? ---------------------------------
    # Same primitives as the grant UIs (catalog_groups_for_ceiling) and
    # /v1/models (alias allow-union + target-source rule).
    ceil = ceiling_from_user(load_user_with_grants(db, user.id) or user)
    if ceil.unrestricted:
        visible_kinds = set(KINDS)
        visible_models = set()
        visible_chat_models: list[str] = []
        for r in list_catalog(db):
            if not r.enabled:
                continue
            mid = (r.model_id or "").strip()
            visible_models.add(mid)
            if r.kind == "chat":
                visible_chat_models.append(mid)
        visible_chat_models = sorted(set(visible_chat_models))
        allowed_sources: set[str] | None = None
        allow: set[str] | None = None
    else:
        allowed_sources = set(services_for_ceiling(db, ceil))
        visible_kinds = set()
        visible_models = set()
        visible_chat_models = []
        for _svc, rows in catalog_groups_for_ceiling(db, ceil):
            for row in rows:
                visible_kinds.add(row.kind)
                if (row.tags or "") != "alias":
                    mid = (row.model_id or "").strip()
                    visible_models.add(mid)
                    if row.kind == "chat":
                        visible_chat_models.append(mid)
        visible_chat_models = sorted(set(visible_chat_models))
        # Alias allow-union — mirrors _alias_ids_for_key in the v1 help API.
        allow = set()
        unrestricted_models = False
        for svc in allowed_sources:
            m = ceil.models_for(svc)
            if m is None:
                unrestricted_models = True
                break
            allow |= m
        if unrestricted_models:
            allow = None
        elif not allowed_sources:
            allow = set()  # no grants → nothing is visible

    auto_rows = []
    for alias, attr, label in (
        ("auto", "auto_model_default", "Daily chat / coding"),
        ("auto-quality", "auto_model_quality", "Higher quality"),
        ("auto-long", "auto_model_long", "Long context / agents"),
    ):
        target = (getattr(auth, attr, None) or "").strip()
        if not target:
            continue
        # A recommended id is only useful when the user may actually reach it.
        if ceil.unrestricted or target in visible_models:
            auto_rows.append(
                {"id": alias, "label": label, "target": target,
                 "ctx": ctx_by_model.get(target)}
            )

    aliases = []
    for a in list_aliases(db, enabled_only=True):
        if not alias_visible_for_allow(a, allow=allow):
            continue
        target = (a.target_model_id or "").strip()
        pref = (a.preferred_source or "").strip().lower()
        if allowed_sources is not None:
            if pref and pref not in allowed_sources:
                continue
            # Same source rule as alias_list_entries (/v1/models): an alias
            # whose target lives on an ungranted source is not callable.
            cat = (
                db.query(CatalogModel)
                .filter(
                    CatalogModel.model_id == target,
                    CatalogModel.enabled.is_(True),
                )
                .order_by(CatalogModel.source_name)
                .first()
            )
            if (
                cat is not None
                and cat.source_name not in allowed_sources
                and (not pref or pref not in allowed_sources)
            ):
                continue
        aliases.append(
            {
                "id": a.alias_id,
                "target": target,
                "description": (a.description or "").strip(),
                "ctx": ctx_by_model.get(target),
            }
        )

    # The chat example (and the Claude Code panel) suggest a model id the user
    # may actually call — same preference order as /v1/help: auto, then the
    # first chat model, then the first visible alias.
    if any(r["id"] == "auto" for r in auto_rows):
        example_model = "auto"
    elif visible_chat_models:
        example_model = visible_chat_models[0]
    elif aliases:
        example_model = aliases[0]["id"]
    else:
        example_model = "auto"

    api_base = api_base_for_ui(request, db)
    has_access = bool(visible_kinds or aliases or auto_rows)

    return templates.TemplateResponse(
        request,
        "help.html",
        {
            "user": user,
            "nav": "help",
            "api_base": api_base,
            # Claude Code appends /v1/messages itself → the base URL here.
            "anthropic_base": api_base[: -len("/v1")]
            if api_base.endswith("/v1")
            else api_base,
            "example_model": example_model,
            "auto_rows": auto_rows,
            "aliases": aliases,
            "visible_kinds": visible_kinds,
            "has_access": has_access,
            "fleet_follow": bool(getattr(auth, "fleet_alias_follow", True)),
            "unknown_fallback": bool(
                getattr(auth, "unknown_model_fallback_auto", False)
            ),
        },
    )