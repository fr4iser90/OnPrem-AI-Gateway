"""User help at GET /help. Mounted from portal/__init__.py.
No prior help route. Reads AuthSettings + ModelAlias (no writes).
User: "jo kannst du alles implementieren?"
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ...data.catalog import context_length_for_model, list_catalog
from ...data.db import get_db
from ...data.models import WebUser
from ...model_aliases import list_aliases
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
    auto_rows = []
    for alias, attr, label in (
        ("auto", "auto_model_default", "Daily chat / coding"),
        ("auto-quality", "auto_model_quality", "Higher quality"),
        ("auto-long", "auto_model_long", "Long context / agents"),
    ):
        target = (getattr(auth, attr, None) or "").strip()
        if target:
            auto_rows.append(
                {"id": alias, "label": label, "target": target,
                 "ctx": ctx_by_model.get(target)}
            )
    aliases = [
        {
            "id": a.alias_id,
            "target": (a.target_model_id or "").strip(),
            "description": (a.description or "").strip(),
            "ctx": ctx_by_model.get((a.target_model_id or "").strip()),
        }
        for a in list_aliases(db, enabled_only=True)
    ]
    return templates.TemplateResponse(
        request,
        "help.html",
        {
            "user": user,
            "nav": "help",
            "api_base": api_base_for_ui(request, db),
            "auto_rows": auto_rows,
            "aliases": aliases,
            "fleet_follow": bool(getattr(auth, "fleet_alias_follow", True)),
            "unknown_fallback": bool(
                getattr(auth, "unknown_model_fallback_auto", False)
            ),
        },
    )
