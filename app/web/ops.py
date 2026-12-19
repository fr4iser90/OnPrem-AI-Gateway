"""Admin ops helpers + audit/alerts pages (You /me lives in portal)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from ..audit import verify_audit_chain, write_audit
from ..data.backends import source_names
from ..data.db import get_db
from ..data.models import (
    WebUser,
    AlertConfig,
    ApiKey,
    AuditLog,
    ModelLimit,
    Team,
)
from .session import require_platform_admin
from .templating import make_templates

templates = make_templates()
router = APIRouter()


def _parse_model_limits(raw: str, allowed: set[str] | list[str]) -> list[dict]:
    """
    Lines: source:model:rpm:concurrency:daily
    Example: chat:llama3.2:30:2:500
    """
    allowed_set = set(allowed)
    out = []
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split(":")]
        if len(parts) < 2:
            continue
        service, model = parts[0], parts[1]
        if service not in allowed_set:
            continue
        rpm = int(parts[2]) if len(parts) > 2 and parts[2] else None
        conc = int(parts[3]) if len(parts) > 3 and parts[3] else None
        daily = int(parts[4]) if len(parts) > 4 and parts[4] else None
        out.append(
            {
                "service": service,
                "model_name": model,
                "rpm_limit": rpm,
                "concurrency_limit": conc,
                "daily_quota": daily,
            }
        )
    return out


def _format_model_limits(limits: list[ModelLimit]) -> str:
    lines = []
    for lim in limits:
        lines.append(
            f"{lim.service}:{lim.model_name}:"
            f"{lim.rpm_limit or ''}:"
            f"{lim.concurrency_limit or ''}:"
            f"{lim.daily_quota or ''}"
        )
    return "\n".join(lines)


def sync_key_model_limits(db: Session, api_key: ApiKey, raw: str) -> None:
    db.query(ModelLimit).filter(ModelLimit.api_key_id == api_key.id).delete()
    for item in _parse_model_limits(raw, source_names(db)):
        db.add(ModelLimit(api_key_id=api_key.id, **item))


def sync_team_model_limits(db: Session, team: Team, raw: str) -> None:
    db.query(ModelLimit).filter(ModelLimit.team_id == team.id).delete()
    for item in _parse_model_limits(raw, source_names(db)):
        db.add(ModelLimit(team_id=team.id, **item))


@router.get("/audit", response_class=HTMLResponse)
def audit_page(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_platform_admin)],
):
    rows = db.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(200).all()
    chain_ok, chain_msg = verify_audit_chain(db)
    return templates.TemplateResponse(
        request,
        "audit.html",
        {
            "user": user,
            "rows": rows,
            "nav": "audit",
            "is_admin": True,
            "chain_ok": chain_ok,
            "chain_msg": chain_msg,
        },
    )


@router.get("/alerts", response_class=HTMLResponse)
def alerts_page(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_platform_admin)],
):
    cfg = db.query(AlertConfig).first()
    return templates.TemplateResponse(
        request,
        "alerts.html",
        {"user": user, "cfg": cfg, "nav": "alerts", "is_admin": True},
    )


@router.post("/alerts")
async def alerts_save(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_platform_admin)],
):
    form = await request.form()
    cfg = db.query(AlertConfig).first()
    if cfg is None:
        cfg = AlertConfig()
        db.add(cfg)
    # Alerts form → AlertConfig (0.3 thermal/source_down/admission). User: implement 0.3
    cfg.webhook_url = str(form.get("webhook_url") or "").strip()
    cfg.enabled = form.get("enabled") == "on"
    cfg.alert_on_quota = form.get("alert_on_quota") == "on"
    cfg.alert_on_rate_limit = form.get("alert_on_rate_limit") == "on"
    cfg.alert_on_thermal = form.get("alert_on_thermal") == "on"
    cfg.alert_on_source_down = form.get("alert_on_source_down") == "on"
    cfg.alert_on_admission = form.get("alert_on_admission") == "on"

    def _pcts_list(raw) -> str:
        out: list[int] = []
        for part in str(raw or "").split(","):
            p = part.strip()
            if not p:
                continue
            try:
                v = int(p)
            except ValueError:
                continue
            if 1 <= v <= 100 and v not in out:
                out.append(v)
        return ",".join(str(v) for v in sorted(out))

    cfg.quota_warn_pcts = _pcts_list(form.get("quota_warn_pcts"))
    raw_pct = str(form.get("quota_warn_pct") or "").strip()
    if raw_pct:
        try:
            cfg.quota_warn_pct = max(1, min(100, int(raw_pct)))
        except ValueError:
            pass  # garbage → keep the stored legacy value
    write_audit(
        db,
        actor=user,
        action="alerts.update",
        entity_type="alert_config",
        entity_id=cfg.id or 0,
        detail=(
            f"enabled={cfg.enabled} url_set={bool(cfg.webhook_url)} "
            f"pcts={cfg.quota_warn_pcts or 'legacy'}"
        ),
    )
    db.commit()
    return RedirectResponse("/alerts", status_code=303)


@router.post("/alerts/test")
def alerts_test(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_platform_admin)],
):
    from ..audit import maybe_alert

    cfg = db.query(AlertConfig).first()
    if cfg:
        # temporarily force enabled path
        was = cfg.enabled
        cfg.enabled = True
        db.flush()
        maybe_alert(db, event="quota", message=f"test webhook by {user.username}", quota_pct=100)
        cfg.enabled = was
        write_audit(db, actor=user, action="alerts.test", entity_type="alert_config", detail="sent")
        db.commit()
    return RedirectResponse("/alerts", status_code=303)
