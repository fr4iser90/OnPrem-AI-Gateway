"""Opt-in monthly usage/cost report e-mail (AuthSettings.monthly_usage_report).

Plain-text report for platform admins: per key — ok/denied requests, tokens,
watt-hours, frozen per-event cost snapshots and top models — plus totals and
the metered/estimated/unavailable mix. Scheduled send on the 1st of the month
around 06:00 UTC (previous calendar month); the /smtp page also offers a
manual send (current month, month-to-date). ``monthly_report_last_sent``
(YYYYMM) dedupes the scheduled send across restarts.

Reads the UsageDaily pre-aggregates (cheap) plus UsageEvent only for the
metering mix — no new schema beyond the two AuthSettings columns.
"""

from __future__ import annotations

import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from .cost import (
    STATUS_ESTIMATED,
    STATUS_METERED,
    STATUS_UNAVAILABLE,
    format_energy,
    price_snapshot,
)
from .data.models import ApiKey, UsageDaily, UsageEvent, WebUser, utcnow
from .mailer import MailError, get_smtp, send_mail, smtp_ready

_TRIGGER_HOUR_UTC = 6
_CHECK_INTERVAL_S = 15 * 60

_stop = threading.Event()
_thread: threading.Thread | None = None
_lock = threading.Lock()


def report_window(*, previous: bool, now: datetime | None = None) -> tuple[date, date, str]:
    """(start_day, end_day, label) — previous calendar month or month-to-date."""
    now = now or utcnow()
    today = now.date()
    first = today.replace(day=1)
    if previous:
        end = first - timedelta(days=1)
        start = end.replace(day=1)
        label = end.strftime("%B %Y")
    else:
        start, end = first, today
        label = f"{first.strftime('%B %Y')} (through {today.strftime('%d.%m.%Y')})"
    return start, end, label


def _owner_names(db: Session, key_ids: list[int]) -> dict[int, str]:
    if not key_ids:
        return {}
    keys = (
        db.query(ApiKey)
        .options(joinedload(ApiKey.owner))
        .filter(ApiKey.id.in_(key_ids))
        .all()
    )
    out: dict[int, str] = {}
    for k in keys:
        owner = k.owner
        if owner is None:
            name = f"user#{k.owner_user_id}" if k.owner_user_id else "—"
        else:
            uname = (owner.username or "").strip()
            if uname.startswith("pending-") or not uname:
                name = (owner.email or uname or f"user-{owner.id}").strip()
            else:
                name = uname
        out[k.id] = name
    return out


def build_report(db: Session, *, start_day: date, end_day: date, label: str) -> dict:
    """Per-key rollup + totals + metering mix for one [start_day, end_day] window."""
    rows = (
        db.query(UsageDaily)
        .filter(UsageDaily.day >= start_day, UsageDaily.day <= end_day)
        .all()
    )
    per_key: dict[int | None, dict] = {}
    for r in rows:
        b = per_key.setdefault(
            r.api_key_id,
            {
                "api_key_id": r.api_key_id,
                "key_label": (r.key_label or "").strip() or "(no key)",
                "ok": 0,
                "denies": 0,
                "rate_limited": 0,
                "tokens_in": 0,
                "tokens_out": 0,
                "watt_hours": 0.0,
                "cost": 0.0,
                "models": {},
            },
        )
        b["ok"] += int(r.ok_count or 0)
        b["denies"] += int(r.deny_count or 0)
        b["rate_limited"] += int(r.rate_limit_count or 0)
        b["tokens_in"] += int(r.tokens_in or 0)
        b["tokens_out"] += int(r.tokens_out or 0)
        b["watt_hours"] += float(r.watt_hours or 0.0)
        b["cost"] += float(r.cost_eur or 0.0)
        if int(r.ok_count or 0) > 0:
            mname = (r.model or "").strip() or "(no model)"
            b["models"][mname] = b["models"].get(mname, 0) + int(r.ok_count or 0)

    owners = _owner_names(db, [k for k in per_key if k is not None])
    out_rows: list[dict] = []
    for kid, b in per_key.items():
        if (
            b["ok"] <= 0
            and b["denies"] <= 0
            and b["rate_limited"] <= 0
            and b["watt_hours"] <= 0
        ):
            continue
        out_rows.append(
            {
                "owner_name": owners.get(kid, "—") if kid is not None else "—",
                "key_label": b["key_label"],
                "ok": b["ok"],
                "denies": b["denies"],
                "rate_limited": b["rate_limited"],
                "tokens_in": b["tokens_in"],
                "tokens_out": b["tokens_out"],
                "watt_hours": round(b["watt_hours"], 4),
                "cost": round(b["cost"], 6),
                "top_models": sorted(
                    b["models"].items(), key=lambda kv: (-kv[1], kv[0])
                )[:3],
            }
        )
    out_rows.sort(key=lambda r: (-r["cost"], -r["ok"], r["key_label"]))

    totals = {
        "ok": sum(r["ok"] for r in out_rows),
        "denies": sum(r["denies"] for r in out_rows),
        "rate_limited": sum(r["rate_limited"] for r in out_rows),
        "tokens_in": sum(r["tokens_in"] for r in out_rows),
        "tokens_out": sum(r["tokens_out"] for r in out_rows),
        "watt_hours": round(sum(r["watt_hours"] for r in out_rows), 4),
        "cost": round(sum(r["cost"] for r in out_rows), 6),
    }

    start_dt = datetime(start_day.year, start_day.month, start_day.day, tzinfo=timezone.utc)
    end_dt = datetime(
        (end_day + timedelta(days=1)).year,
        (end_day + timedelta(days=1)).month,
        (end_day + timedelta(days=1)).day,
        tzinfo=timezone.utc,
    )
    status_rows = (
        db.query(UsageEvent.cost_status, func.count(UsageEvent.id))
        .filter(
            UsageEvent.created_at >= start_dt,
            UsageEvent.created_at < end_dt,
            UsageEvent.result == "ok",
        )
        .group_by(UsageEvent.cost_status)
        .all()
    )
    metering = {STATUS_METERED: 0, STATUS_ESTIMATED: 0, STATUS_UNAVAILABLE: 0}
    for st, n in status_rows:
        key = (st or "").strip() or STATUS_UNAVAILABLE
        metering[key] = metering.get(key, 0) + int(n or 0)

    from .web.accounts import get_auth_settings

    _price, currency, _version = price_snapshot(get_auth_settings(db))
    return {
        "label": label,
        "rows": out_rows,
        "totals": totals,
        "metering": metering,
        "currency": currency or "EUR",
    }


def render_report_text(report: dict) -> str:
    cur = report["currency"]
    t = report["totals"]
    lines = [
        "OnPrem AI Gateway — monthly usage report",
        f"Window: {report['label']}",
        "",
    ]
    if not report["rows"]:
        lines.append("No usage recorded in this window.")
    for r in report["rows"]:
        models = ", ".join(f"{m} ({n})" for m, n in r["top_models"]) or "—"
        lines += [
            f"{r['owner_name']} · {r['key_label']}",
            f"  requests:   {r['ok']} ok / {r['denies']} denied / "
            f"{r['rate_limited']} rate-limited",
            f"  tokens:     {r['tokens_in']:,} in / {r['tokens_out']:,} out",
            f"  energy:     {format_energy(r['watt_hours'])}   "
            f"cost: {cur}{r['cost']:.4f}",
            f"  top models: {models}",
            "",
        ]
    lines += [
        f"Totals: {t['ok']} ok requests · {t['denies']} denied / "
        f"{t['rate_limited']} rate-limited · "
        f"{t['tokens_in']:,} / {t['tokens_out']:,} tokens · "
        f"{format_energy(t['watt_hours'])} · "
        f"{cur}{t['cost']:.4f}",
        f"Metering mix: {report['metering'].get(STATUS_METERED, 0)} metered / "
        f"{report['metering'].get(STATUS_ESTIMATED, 0)} estimated / "
        f"{report['metering'].get(STATUS_UNAVAILABLE, 0)} unavailable",
        "Costs are frozen per-event snapshots — an estimate, not a bill.",
    ]
    return "\n".join(lines) + "\n"


def report_due(db: Session, now: datetime | None = None) -> bool:
    """Scheduled-send gate: flag on, 1st of month at/after 06:00 UTC, not sent."""
    from .web.accounts import get_auth_settings

    now = now or utcnow()
    auth = get_auth_settings(db)
    if not getattr(auth, "monthly_usage_report", False):
        return False
    if now.day != 1 or now.hour < _TRIGGER_HOUR_UTC:
        return False
    ym = now.year * 100 + now.month
    return int(getattr(auth, "monthly_report_last_sent", 0) or 0) != ym


def send_monthly_report(db: Session, *, manual: bool = False) -> tuple[int, str]:
    """Send the report; returns (recipients, label or skip-reason).

    Scheduled sends set ``monthly_report_last_sent`` (YYYYMM) so restarts on
    the 1st never double-mail. Manual sends never touch the marker.
    """
    from .web.accounts import get_auth_settings

    auth = get_auth_settings(db)
    now = utcnow()
    if not manual and not getattr(auth, "monthly_usage_report", False):
        return 0, "disabled"
    ym = now.year * 100 + now.month
    if not manual and int(getattr(auth, "monthly_report_last_sent", 0) or 0) == ym:
        return 0, "already-sent"

    start_day, end_day, label = report_window(previous=not manual, now=now)
    report = build_report(db, start_day=start_day, end_day=end_day, label=label)
    text = render_report_text(report)
    recipients = [
        (u.email or "").strip()
        for u in db.query(WebUser).filter(WebUser.is_platform_admin.is_(True)).all()
    ]
    recipients = [e for e in recipients if e]
    if not recipients:
        return 0, "no-admin-email"
    if not smtp_ready(get_smtp(db)):
        raise MailError("SMTP is not configured or disabled")

    subject = f"OnPrem AI Gateway — usage report {label}"
    for to in recipients:
        send_mail(db, to_email=to, subject=subject, body_text=text)
    if not manual:
        auth.monthly_report_last_sent = ym
        db.commit()
    return len(recipients), label


def _session_factory():
    from .data.db import SessionLocal

    return SessionLocal


def _run_once() -> None:
    SessionLocal = _session_factory()
    if SessionLocal is None:
        return
    db = SessionLocal()
    try:
        if not report_due(db):
            return
        n, label = send_monthly_report(db, manual=False)
        if n:
            print(
                f"monthly usage report sent to {n} admin(s) ({label})", flush=True
            )
        else:
            print(f"monthly usage report skipped ({label})", flush=True)
    except Exception as exc:
        db.rollback()
        print(f"monthly usage report failed: {exc}", flush=True)
    finally:
        db.close()


def _loop(sleep_fn: Callable[[float], None] = time.sleep) -> None:
    # Short initial delay so startup/logging finishes first.
    if _stop.wait(30):
        return
    while not _stop.is_set():
        _run_once()
        _stop.wait(_CHECK_INTERVAL_S)


def start_monthly_report_worker() -> None:
    """Idempotent: start daemon thread once per process."""
    global _thread
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        _stop.clear()
        _thread = threading.Thread(
            target=_loop,
            name="monthly-usage-report",
            daemon=True,
        )
        _thread.start()
        print(
            "monthly usage report worker started (honors Settings flag)", flush=True
        )


def stop_monthly_report_worker() -> None:
    global _thread
    with _lock:
        _stop.set()
        t = _thread
        _thread = None
    if t is not None:
        t.join(timeout=2.0)