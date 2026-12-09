"""Settings → Backup routes. Included from platform/__init__.py.
Uses app/backup_export.py. No prior backup routes. User: jo kannst du alles implementieren?
"""

from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from ...audit import write_audit
from ...backup_export import SCHEMA_VERSION, apply_import, build_export
from ...data.db import get_db
from ...data.models import WebUser
from ..session import require_platform_admin
from ..shared import templates

router = APIRouter()


@router.get("/settings/backup", response_class=HTMLResponse)
def backup_page(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_platform_admin)],
):
    return templates.TemplateResponse(
        request,
        "backup.html",
        {
            "user": user,
            "nav": "settings",
            "settings_tab": "backup",
            "is_admin": True,
            "schema_version": SCHEMA_VERSION,
            "flash_ok": request.session.pop("flash_ok", None),
            "flash_err": request.session.pop("flash_err", None),
        },
    )


@router.get("/settings/backup/export.json")
def backup_export_download(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_platform_admin)],
):
    payload = build_export(db)
    write_audit(
        db,
        actor=user,
        action="backup.export",
        entity_type="backup",
        detail=f"schema={SCHEMA_VERSION}",
    )
    db.commit()
    body = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    return Response(
        content=body,
        media_type="application/json",
        headers={
            "Content-Disposition": 'attachment; filename="onprem-gateway-backup.json"'
        },
    )


@router.post("/settings/backup/import")
async def backup_import(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_platform_admin)],
    file: UploadFile = File(...),
    dry_run: str = Form(""),
    conflict: str = Form("replace"),
):
    raw = await file.read()
    try:
        payload = json.loads(raw.decode("utf-8"))
    except Exception:
        request.session["flash_err"] = "Invalid JSON upload."
        return RedirectResponse("/settings/backup", status_code=303)
    is_dry = dry_run == "on"
    policy = "skip" if conflict == "skip" else "replace"
    try:
        stats = apply_import(db, payload, dry_run=is_dry, conflict=policy)
    except ValueError as exc:
        request.session["flash_err"] = str(exc)
        return RedirectResponse("/settings/backup", status_code=303)
    if not is_dry:
        write_audit(
            db,
            actor=user,
            action="backup.import",
            entity_type="backup",
            detail=f"conflict={policy} stats={stats}",
        )
        db.commit()
        request.session["flash_ok"] = f"Import applied: {stats}"
    else:
        request.session["flash_ok"] = f"Dry-run OK (rolled back): {stats}"
    return RedirectResponse("/settings/backup", status_code=303)
