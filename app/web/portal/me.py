from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session, joinedload

from ...data.db import get_db
from ...data.models import WebUser, ApiKey
from ..accounts import get_auth_settings
from ..session import require_user, scope_keys_query
from ..shared import api_base_for_ui, templates, _teams_on

router = APIRouter()


@router.post("/me/notify")
def me_notify(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_user)],
    notify_quota_email: str | None = Form(None),
):
    """Self-service opt-in for quota-warning mail (PR 7)."""
    user.notify_quota_email = notify_quota_email is not None
    db.commit()
    request.session["flash_ok"] = (
        "Quota-warning emails on."
        if user.notify_quota_email
        else "Quota-warning emails off."
    )
    return RedirectResponse("/me", status_code=303)


@router.get("/me", response_class=HTMLResponse)
def me_page(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_user)],
):
    from ...stats import area_chart_svg, pulse_stats

    teams_on = _teams_on(db)
    keys_q = scope_keys_query(
        db.query(ApiKey).options(
            joinedload(ApiKey.team),
        ),
        user,
        teams_enabled=teams_on,
    )
    keys = keys_q.order_by(ApiKey.label).all()
    key_ids = [k.id for k in keys]
    api_base = api_base_for_ui(request, db)
    flash_ok = request.session.pop("flash_ok", None)
    pulse = pulse_stats(db, key_ids=key_ids)
    from datetime import timedelta

    from ...data.models import utcnow
    from ...stats import usage_stats, week_window_start, zone_from_request
    from ..shared import _gpu_power_enabled

    from ...mailer import get_smtp, smtp_ready

    zone = zone_from_request(request, user)
    now = utcnow()
    week = usage_stats(
        db, since=week_window_start(zone), key_ids=key_ids, tz=zone
    )
    day = usage_stats(db, since=now - timedelta(days=1), key_ids=key_ids, tz=zone)
    gpu_on = _gpu_power_enabled(request, db)
    auth = get_auth_settings(db)

    from ...stats import month_summary

    month = month_summary(db, key_ids=key_ids, tz=zone)

    from ..access_view import keys_access_summary

    access_rows = keys_access_summary(db, keys)

    # Token-budget headroom (pool) — None when the user has no budget set.
    budget = None
    pool_limit = user.pool_limit
    if pool_limit and pool_limit > 0:
        pool_used = float(user.pool_used or 0.0)
        budget = {
            "limit": pool_limit,
            "used": round(pool_used, 1),
            "remaining": round(max(0.0, pool_limit - pool_used), 1),
            "window_hours": int(getattr(auth, "pool_window_hours", 0) or 0),
        }

    return templates.TemplateResponse(
        request,
        "me.html",
        {
            "user": user,
            "api_base": api_base,
            "keys": keys,
            "flash_ok": flash_ok,
            "pulse": pulse,
            "pulse_status": "Healthy" if pulse["count"] else "Idle",
            "pulse_cta": {"href": "/keys/new", "label": "New key"},
            "chart_pulse": area_chart_svg(
                pulse["series"], fill_id="gw-pulse", aria="Throughput last 60 minutes"
            ),
            "watt_hours_day": day["watt_hours"],
            "watt_hours_week": week["watt_hours"],
            "cost_day": day["cost"],
            "cost_week": week["cost"],
            "month": month,
            "budget": budget,
            "access_rows": access_rows,
            "smtp_ok": smtp_ready(get_smtp(db)),
            "auth": auth,
            "gpu_power_enabled": gpu_on,
            "nav": "me",
            "is_admin": user.is_platform_admin,
            "teams_enabled": teams_on,
        },
    )
