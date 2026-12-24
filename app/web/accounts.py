from __future__ import annotations

import hashlib
import re
import secrets
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from ..forgot_limit import forgot_limiter
from ..audit import write_audit
from ..config import get_settings
from ..crypto_util import encrypt_secret
from ..data.db import get_db, hash_password, verify_password
from ..password_policy import policy_for_template, validate_new_password
from ..mailer import MailError, send_mail, smtp_ready, get_smtp
from ..data.models import (
    WebUser,
    AuthSettings,
    PasswordResetToken,
    SmtpConfig,
    Team,
    TeamMember,
    dt_is_past,
    utcnow,
)
from .session import Forbidden, require_platform_admin, require_user, current_user
from .templating import make_templates

templates = make_templates()
router = APIRouter()

RESET_TTL = timedelta(hours=1)


def _token_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def create_reset_token(
    db: Session, user: WebUser, *, by_platform_admin: bool = False
) -> str:
    raw = secrets.token_urlsafe(32)
    db.query(PasswordResetToken).filter(
        PasswordResetToken.user_id == user.id,
        PasswordResetToken.used_at.is_(None),
    ).delete()
    db.add(
        PasswordResetToken(
            user_id=user.id,
            token_hash=_token_hash(raw),
            expires_at=utcnow() + RESET_TTL,
            created_by_platform_admin=by_platform_admin,
        )
    )
    return raw


PENDING_USERNAME_PREFIX = "pending-"


def is_pending_username(username: str | None) -> bool:
    return bool((username or "").startswith(PENDING_USERNAME_PREFIX))


def user_needs_username(user: WebUser) -> bool:
    return is_pending_username(user.username) or not (user.username or "").strip()


def user_needs_onboarding(user: WebUser) -> bool:
    """First-login gate: only forced password change (email is enough to identify)."""
    return bool(user.must_change_password)


def user_display_name(user: WebUser) -> str:
    if user_needs_username(user):
        return (user.email or user.username or f"user-{user.id}").strip()
    return (user.username or "").strip()


def pending_username_for_id(user_id: int) -> str:
    return f"{PENDING_USERNAME_PREFIX}{int(user_id)}"


def validate_username(username: str) -> str | None:
    """Return error message or None if OK."""
    name = (username or "").strip()
    if len(name) < 3:
        return "Username must be at least 3 characters."
    if len(name) > 64:
        return "Username must be at most 64 characters."
    if is_pending_username(name):
        return "That username is reserved."
    if "@" in name:
        return "Username cannot be an email address."
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
        return "Username may use letters, digits, '.', '_' and '-'."
    return None


def find_user_by_login(db: Session, login: str) -> WebUser | None:
    login = (login or "").strip()
    if not login:
        return None
    if "@" in login:
        return (
            db.query(WebUser)
            .filter(WebUser.email == login.lower())
            .first()
        )
    return db.query(WebUser).filter(WebUser.username == login).first()


DEFAULT_OPERATOR_EMAIL = "support@fr4iser.com"


def operator_public(auth: AuthSettings) -> dict:
    """Settings form if filled, else OPERATOR_* from the environment."""
    env = get_settings()

    def pick(*vals: str) -> str:
        for raw in vals:
            text = (raw or "").strip()
            if text:
                return text
        return ""

    db_email = pick(auth.operator_email)
    if db_email == DEFAULT_OPERATOR_EMAIL:
        db_email = ""
    name = pick(auth.operator_name, env.operator_name)
    address = pick(auth.operator_address, env.operator_address)
    email = pick(db_email, env.operator_email, DEFAULT_OPERATOR_EMAIL)
    phone = pick(auth.operator_phone, env.operator_phone)
    return {
        "name": name,
        "address": address,
        "email": email,
        "phone": phone,
        "complete": bool(name and address and email),
        "from_env": bool(
            (not pick(auth.operator_name) and pick(env.operator_name))
            or (not pick(auth.operator_address) and pick(env.operator_address))
        ),
    }


def get_auth_settings(db: Session) -> AuthSettings:
    cfg = db.query(AuthSettings).first()
    if cfg is None:
        cfg = AuthSettings(
            allow_self_registration=False,
            require_email=True,
            teams_enabled=False,
            anonymize_client_ip=True,
            retention_days=30,
            monthly_usage_report=False,
            monthly_report_last_sent=0,
            auto_vl_routing=False,
            auto_model_default="",
            auto_model_quality="",
            auto_model_long="",
            fleet_alias_follow=True,
            unknown_model_fallback_auto=False,
            max_keys_per_user=3,
            pool_window_hours=5,
            pool_tokens_per_unit=1,
            pool_min_cost=1.0,
            pool_watt_weight=0.0,
            pool_tokens_per_sec=50.0,
            pool_model_weights_enabled=False,
            show_global_stats=False,
        )
        db.add(cfg)
        db.flush()
    return cfg


def teams_feature_enabled(db: Session) -> bool:
    return bool(get_auth_settings(db).teams_enabled)


def _legal_template(request: Request, db: Session, name: str):
    return templates.TemplateResponse(
        request,
        name,
        {"user": current_user(request, db), "nav": "legal"},
    )


@router.get("/legal/imprint", response_class=HTMLResponse)
def legal_imprint(request: Request, db: Annotated[Session, Depends(get_db)]):
    return _legal_template(request, db, "legal_imprint.html")


@router.get("/legal/privacy", response_class=HTMLResponse)
def legal_privacy(request: Request, db: Annotated[Session, Depends(get_db)]):
    return _legal_template(request, db, "legal_privacy.html")


@router.get("/legal/cookies", response_class=HTMLResponse)
def legal_cookies(request: Request, db: Annotated[Session, Depends(get_db)]):
    return _legal_template(request, db, "legal_cookies.html")


@router.get("/changelog", response_class=HTMLResponse)
def changelog_page(request: Request, db: Annotated[Session, Depends(get_db)]):
    from pathlib import Path

    from ..changelog_render import render_changelog_html

    md_path = Path(__file__).resolve().parents[2] / "CHANGELOG.md"
    try:
        md = md_path.read_text(encoding="utf-8")
    except OSError:
        md = ""
    return templates.TemplateResponse(
        request,
        "changelog.html",
        {
            "user": current_user(request, db),
            "nav": "changelog",
            "body_html": (
                render_changelog_html(md)
                if md.strip()
                else "<p>Changelog not available.</p>"
            ),
        },
    )


def active_key_count(db: Session, owner_user_id: int) -> int:
    from ..data.models import ApiKey

    return (
        db.query(ApiKey)
        .filter(
            ApiKey.owner_user_id == owner_user_id,
            ApiKey.is_active.is_(True),
        )
        .count()
    )


def max_keys_allowed(db: Session, owner: WebUser | None) -> int | None:
    """None = unlimited. Platform admins always unlimited."""
    if owner is None or owner.is_platform_admin:
        return None
    n = int(getattr(get_auth_settings(db), "max_keys_per_user", 3) or 0)
    return None if n <= 0 else n


def assert_can_create_key(db: Session, owner: WebUser | None) -> str | None:
    """Return error message if owner is at max keys, else None."""
    limit = max_keys_allowed(db, owner)
    if limit is None or owner is None:
        return None
    have = active_key_count(db, owner.id)
    if have >= limit:
        return (
            f"User '{owner.username}' already has {have} active key(s) "
            f"(limit {limit}). Raise Max keys in Settings or revoke an old key."
        )
    return None


# ---- Login helpers used from routes (re-export pattern via import) ----


@router.get("/register", response_class=HTMLResponse)
def register_page(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    invite: str = "",
):
    if current_user(request, db):
        return RedirectResponse("/me", status_code=303)
    auth = get_auth_settings(db)
    from .invites import lookup_valid_invite

    inv = lookup_valid_invite(db, invite)
    enabled = bool(auth.allow_self_registration or inv)
    if not enabled and invite.strip():
        error = "This invite link is invalid or expired. Ask an admin for a new one."
    elif not enabled:
        error = "Self-registration is disabled. Ask an admin for an invite link."
    else:
        error = None
    return templates.TemplateResponse(
        request,
        "register.html",
        {
            "error": error,
            "enabled": enabled,
            "invite_mode": bool(inv),
            "invite_token": invite.strip() if inv else "",
            "require_email": True,
            "pw_policy": policy_for_template() if enabled else None,
        },
        status_code=403 if not enabled else 200,
    )


@router.post("/register")
def register_submit(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    username: str = Form(...),
    password: str = Form(...),
    password2: str = Form(...),
    email: str = Form(""),
    invite: str = Form(""),
):
    auth = get_auth_settings(db)
    from .invites import consume_invite, lookup_valid_invite

    inv = lookup_valid_invite(db, invite)
    if not auth.allow_self_registration and not inv:
        return templates.TemplateResponse(
            request,
            "register.html",
            {
                "error": "Self-registration is disabled.",
                "enabled": False,
                "invite_mode": False,
                "invite_token": "",
                "require_email": auth.require_email,
            },
            status_code=403,
        )

    client_ip = request.client.host if request.client else "unknown"
    # reuse forgot limiter buckets (5/h IP) under a register: prefix via login key
    allowed, limit_msg = forgot_limiter.allow(ip=client_ip, login=f"register:{username}")
    if not allowed:
        return templates.TemplateResponse(
            request,
            "register.html",
            {
                "error": limit_msg,
                "enabled": True,
                "invite_mode": bool(inv),
                "invite_token": invite.strip() if inv else "",
                "require_email": auth.require_email,
                "pw_policy": policy_for_template(),
            },
            status_code=429,
        )

    username = username.strip()
    email_n = email.strip().lower() or None
    if len(username) < 3:
        return templates.TemplateResponse(
            request,
            "register.html",
            {
                "error": "Username must be at least 3 characters.",
                "enabled": True,
                "invite_mode": bool(inv),
                "invite_token": invite.strip() if inv else "",
                "require_email": auth.require_email,
                "pw_policy": policy_for_template(),
            },
            status_code=400,
        )
    err = validate_new_password(password, password2)
    if err:
        return templates.TemplateResponse(
            request,
            "register.html",
            {
                "error": err,
                "enabled": True,
                "invite_mode": bool(inv),
                "invite_token": invite.strip() if inv else "",
                "require_email": auth.require_email,
                "pw_policy": policy_for_template(),
            },
            status_code=400,
        )
    if not email_n:
        return templates.TemplateResponse(
            request,
            "register.html",
            {
                "error": "Email is required.",
                "enabled": True,
                "invite_mode": bool(inv),
                "invite_token": invite.strip() if inv else "",
                "require_email": True,
                "pw_policy": policy_for_template(),
            },
            status_code=400,
        )
    if db.query(WebUser).filter(WebUser.username == username).first():
        return templates.TemplateResponse(
            request,
            "register.html",
            {
                "error": "Username already taken.",
                "enabled": True,
                "invite_mode": bool(inv),
                "invite_token": invite.strip() if inv else "",
                "require_email": auth.require_email,
                "pw_policy": policy_for_template(),
            },
            status_code=400,
        )
    if email_n and db.query(WebUser).filter(WebUser.email == email_n).first():
        return templates.TemplateResponse(
            request,
            "register.html",
            {
                "error": "Email already in use.",
                "enabled": True,
                "invite_mode": bool(inv),
                "invite_token": invite.strip() if inv else "",
                "require_email": auth.require_email,
                "pw_policy": policy_for_template(),
            },
            status_code=400,
        )

    user = WebUser(
        username=username,
        email=email_n,
        password_hash=hash_password(password),
        is_active=True,
        is_platform_admin=False,
        must_change_password=False,
    )
    db.add(user)
    db.flush()
    if auth.teams_enabled and auth.default_team_id:
        team = db.get(Team, auth.default_team_id)
        if team:
            db.add(TeamMember(team_id=team.id, user_id=user.id, role="member"))
    elif not auth.teams_enabled:
        from ..data.grants import apply_default_grant

        apply_default_grant(db, user)
    if inv:
        inv = lookup_valid_invite(db, invite)
        if not inv:
            return templates.TemplateResponse(
                request,
                "register.html",
                {
                    "error": "This invite link is no longer valid.",
                    "enabled": False,
                    "invite_mode": False,
                    "invite_token": "",
                    "require_email": auth.require_email,
                },
                status_code=403,
            )
        consume_invite(db, inv, user)
    write_audit(
        db,
        actor=user,
        action="auth.register_invite" if invite.strip() else "auth.register",
        entity_type="user",
        entity_id=user.id,
        detail=username,
    )
    db.commit()
    request.session["user_id"] = user.id
    return RedirectResponse("/me", status_code=303)


@router.get("/forgot", response_class=HTMLResponse)
def forgot_page(request: Request, db: Annotated[Session, Depends(get_db)]):
    if current_user(request, db):
        return RedirectResponse("/me", status_code=303)
    cfg = get_smtp(db)
    return templates.TemplateResponse(
        request,
        "forgot.html",
        {"error": None, "ok": None, "smtp_ok": smtp_ready(cfg)},
    )


@router.post("/forgot")
def forgot_submit(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    login: str = Form(...),
):
    cfg = get_smtp(db)
    client_ip = request.client.host if request.client else "unknown"
    allowed, limit_msg = forgot_limiter.allow(ip=client_ip, login=login)
    if not allowed:
        return templates.TemplateResponse(
            request,
            "forgot.html",
            {"error": limit_msg, "ok": None, "smtp_ok": smtp_ready(cfg)},
            status_code=429,
        )

    # Always show same message (no user enumeration)
    ok_msg = "If an account with that username/email exists and SMTP is configured, a reset link was sent."
    if not smtp_ready(cfg):
        return templates.TemplateResponse(
            request,
            "forgot.html",
            {
                "error": "Password reset is unavailable: admin has not configured SMTP yet.",
                "ok": None,
                "smtp_ok": False,
            },
            status_code=503,
        )

    user = find_user_by_login(db, login)
    if user and user.is_active and user.email:
        try:
            raw = create_reset_token(db, user, by_platform_admin=False)
            assert cfg is not None
            link = f"{cfg.public_base_url.rstrip('/')}/reset?token={raw}"
            send_mail(
                db,
                to_email=user.email,
                subject="Password reset — OnPrem AI Gateway",
                body_text=(
                    f"Hi {user.username},\n\n"
                    f"Reset your password (valid 1 hour):\n{link}\n\n"
                    f"If you did not request this, ignore this email.\n"
                ),
            )
            write_audit(
                db,
                actor=None,
                action="auth.forgot",
                entity_type="user",
                entity_id=user.id,
                detail="reset_mail_sent",
            )
            db.commit()
        except MailError as exc:
            db.rollback()
            return templates.TemplateResponse(
                request,
                "forgot.html",
                {"error": f"Could not send mail: {exc}", "ok": None, "smtp_ok": True},
                status_code=502,
            )
    else:
        db.commit()

    return templates.TemplateResponse(
        request, "forgot.html", {"error": None, "ok": ok_msg, "smtp_ok": True}
    )


@router.get("/reset", response_class=HTMLResponse)
def reset_page(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    token: str = "",
):
    return templates.TemplateResponse(
        request,
        "reset.html",
        {"token": token, "error": None, "pw_policy": policy_for_template()},
    )


@router.post("/reset")
def reset_submit(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    token: str = Form(...),
    password: str = Form(...),
    password2: str = Form(...),
):
    err = validate_new_password(password, password2)
    if err:
        return templates.TemplateResponse(
            request,
            "reset.html",
            {
                "token": token,
                "error": err,
                "pw_policy": policy_for_template(),
            },
            status_code=400,
        )
    row = (
        db.query(PasswordResetToken)
        .filter(PasswordResetToken.token_hash == _token_hash(token))
        .first()
    )
    if (
        row is None
        or row.used_at is not None
        or dt_is_past(row.expires_at)
    ):
        return templates.TemplateResponse(
            request,
            "reset.html",
            {"token": token, "error": "Invalid or expired reset link."},
            status_code=400,
        )
    user = db.get(WebUser, row.user_id)
    if user is None or not user.is_active:
        return templates.TemplateResponse(
            request,
            "reset.html",
            {"token": token, "error": "Invalid or expired reset link."},
            status_code=400,
        )
    user.password_hash = hash_password(password)
    user.must_change_password = False
    row.used_at = utcnow()
    write_audit(
        db,
        actor=user,
        action="auth.reset",
        entity_type="user",
        entity_id=user.id,
        detail="password_reset",
    )
    db.commit()
    return RedirectResponse("/login?reset=1", status_code=303)


@router.get("/account", response_class=HTMLResponse)
def account_page(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_user)],
):
    flash = request.session.pop("flash_ok", None)
    err = request.session.pop("flash_err", None)
    force_pw = bool(user.must_change_password)
    return templates.TemplateResponse(
        request,
        "account.html",
        {
            "user": user,
            "nav": "account",
            "flash_ok": flash,
            "flash_err": err,
            "is_admin": user.is_platform_admin,
            "force_pw": force_pw,
            "username_optional": user_needs_username(user),
            "display_name": user_display_name(user),
            "pw_policy": policy_for_template(),
        },
    )


@router.post("/account/timezone/auto")
async def account_timezone_auto(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_user)],
):
    """Silent browser → store. No UI, no flash. Called from base.html."""
    from fastapi.responses import JSONResponse

    from ..stats import is_valid_timezone

    raw = ""
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        try:
            body = await request.json()
            raw = str((body or {}).get("timezone") or "").strip()
        except Exception:
            raw = ""
    else:
        form = await request.form()
        raw = str(form.get("timezone") or form.get("tz") or "").strip()

    if not is_valid_timezone(raw):
        return JSONResponse({"ok": False, "error": "invalid"}, status_code=400)

    if (user.timezone or "") != raw:
        user.timezone = raw
        db.commit()

    resp = JSONResponse({"ok": True, "timezone": raw})
    resp.set_cookie(
        key="gw_tz",
        value=raw,
        max_age=60 * 60 * 24 * 365,
        httponly=False,
        samesite="lax",
        path="/",
    )
    return resp


def _apply_account_update(
    *,
    request: Request,
    db: Session,
    user: WebUser,
    email: str,
    current_password: str,
    password: str,
    password2: str,
    username: str = "",
) -> RedirectResponse:
    forced = bool(user.must_change_password)
    pending_name = user_needs_username(user)
    claimed = (username or "").strip()
    new_email = email.strip().lower() or None
    email_changed = not forced and new_email != (user.email or None)
    password_requested = bool(password or password2)
    username_requested = pending_name and bool(claimed)

    def _claim_username(name: str) -> str | None:
        err = validate_username(name)
        if err:
            return err
        taken = (
            db.query(WebUser)
            .filter(WebUser.username == name, WebUser.id != user.id)
            .first()
        )
        if taken:
            return "Username already taken."
        user.username = name
        write_audit(
            db,
            actor=user,
            action="auth.username_claim",
            entity_type="user",
            entity_id=user.id,
            detail=name,
        )
        return None

    if forced:
        if not password and not password2:
            request.session["flash_err"] = "Choose a new password."
            return RedirectResponse("/account", status_code=303)
        err = validate_new_password(password, password2)
        if err:
            request.session["flash_err"] = err
            return RedirectResponse("/account", status_code=303)
        if username_requested:
            err = _claim_username(claimed)
            if err:
                request.session["flash_err"] = err
                return RedirectResponse("/account", status_code=303)
        user.password_hash = hash_password(password)
        user.must_change_password = False
        write_audit(
            db,
            actor=user,
            action="auth.password_change",
            entity_type="user",
            entity_id=user.id,
        )
        db.commit()
        request.session["flash_ok"] = "Password updated — you can use OnPrem AI Gateway now."
        return RedirectResponse("/me", status_code=303)

    if not email_changed and not password_requested and not username_requested:
        request.session["flash_ok"] = "No changes to save."
        return RedirectResponse("/account", status_code=303)

    if not verify_password(current_password, user.password_hash):
        request.session["flash_err"] = "Current password is wrong."
        return RedirectResponse("/account", status_code=303)

    changed: list[str] = []

    if username_requested:
        err = _claim_username(claimed)
        if err:
            request.session["flash_err"] = err
            return RedirectResponse("/account", status_code=303)
        changed.append("username")

    if email_changed:
        if new_email:
            other = (
                db.query(WebUser)
                .filter(WebUser.email == new_email, WebUser.id != user.id)
                .first()
            )
            if other:
                request.session["flash_err"] = "Email already in use."
                return RedirectResponse("/account", status_code=303)
            user.email = new_email
        else:
            user.email = None
        write_audit(
            db,
            actor=user,
            action="auth.email_change",
            entity_type="user",
            entity_id=user.id,
            detail=new_email or "(cleared)",
        )
        changed.append("email")

    if password_requested:
        err = validate_new_password(password, password2)
        if err:
            request.session["flash_err"] = err
            return RedirectResponse("/account", status_code=303)
        user.password_hash = hash_password(password)
        user.must_change_password = False
        write_audit(
            db, actor=user, action="auth.password_change", entity_type="user", entity_id=user.id
        )
        changed.append("password")

    db.commit()
    if len(changed) == 1:
        request.session["flash_ok"] = f"{changed[0].capitalize()} updated."
    else:
        request.session["flash_ok"] = "Profile updated."
    return RedirectResponse("/account", status_code=303)


@router.post("/account/update")
def account_update(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_user)],
    email: str = Form(""),
    current_password: str = Form(""),
    password: str = Form(""),
    password2: str = Form(""),
    username: str = Form(""),
):
    return _apply_account_update(
        request=request,
        db=db,
        user=user,
        email=email,
        current_password=current_password,
        password=password,
        password2=password2,
        username=username,
    )


@router.post("/account/password")
def account_password(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_user)],
    current_password: str = Form(""),
    password: str = Form(...),
    password2: str = Form(...),
):
    return _apply_account_update(
        request=request,
        db=db,
        user=user,
        email=user.email or "",
        current_password=current_password,
        password=password,
        password2=password2,
    )


@router.post("/account/email")
def account_email(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_user)],
    email: str = Form(""),
    current_password: str = Form(""),
):
    return _apply_account_update(
        request=request,
        db=db,
        user=user,
        email=email,
        current_password=current_password,
        password="",
        password2="",
    )


@router.get("/privacy", response_class=HTMLResponse)
def privacy_page(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_user)],
):
    auth = get_auth_settings(db)
    flash = request.session.pop("flash_ok", None)
    err = request.session.pop("flash_err", None)
    return templates.TemplateResponse(
        request,
        "privacy.html",
        {
            "user": user,
            "nav": "privacy",
            "auth": auth,
            "flash_ok": flash,
            "flash_err": err,
            "is_admin": user.is_platform_admin,
        },
    )


@router.post("/privacy/wipe-usage")
def privacy_wipe_usage(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_user)],
    confirm: str = Form(""),
    current_password: str = Form(...),
):
    from ..data.models import ApiKey
    from ..privacy import wipe_usage_for_keys

    if not verify_password(current_password, user.password_hash):
        request.session["flash_err"] = "Password incorrect."
        return RedirectResponse("/privacy", status_code=303)
    if confirm.strip().upper() != "DELETE":
        request.session["flash_err"] = "Type DELETE to confirm."
        return RedirectResponse("/privacy", status_code=303)

    key_ids = [
        kid
        for (kid,) in db.query(ApiKey.id)
        .filter(ApiKey.owner_user_id == user.id)
        .all()
    ]
    n = wipe_usage_for_keys(db, key_ids)
    write_audit(
        db,
        actor=user,
        action="privacy.wipe_usage",
        entity_type="user",
        entity_id=user.id,
        detail=f"events={n} keys={len(key_ids)}",
    )
    db.commit()
    request.session["flash_ok"] = f"Deleted {n} usage events for your keys."
    return RedirectResponse("/privacy", status_code=303)


# ---- Admin SMTP ----


@router.get("/smtp", response_class=HTMLResponse)
def smtp_page(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_platform_admin)],
):
    cfg = get_smtp(db)
    flash = request.session.pop("flash_ok", None)
    err = request.session.pop("flash_err", None)
    return templates.TemplateResponse(
        request,
        "smtp.html",
        {
            "user": user,
            "cfg": cfg,
            "auth": get_auth_settings(db),
            "nav": "smtp",
            "is_admin": True,
            "flash_ok": flash,
            "flash_err": err,
            "ready": smtp_ready(cfg),
        },
    )


@router.post("/smtp")
async def smtp_save(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_platform_admin)],
):
    form = await request.form()
    cfg = get_smtp(db) or SmtpConfig()
    if cfg.id is None:
        db.add(cfg)
    cfg.enabled = form.get("enabled") == "on"
    cfg.host = str(form.get("host") or "").strip()
    cfg.port = int(form.get("port") or 587)
    cfg.username = str(form.get("username") or "").strip()
    cfg.from_email = str(form.get("from_email") or "").strip()
    cfg.from_name = str(form.get("from_name") or "OnPrem AI Gateway").strip()
    cfg.use_tls = form.get("use_tls") == "on"
    cfg.use_ssl = form.get("use_ssl") == "on"
    cfg.public_base_url = str(form.get("public_base_url") or "").strip().rstrip("/")
    new_pw = str(form.get("password") or "")
    if new_pw:
        cfg.password = encrypt_secret(new_pw, get_settings().session_secret)
    elif cfg.password and not cfg.password.startswith("enc:"):
        # migrate legacy plaintext on save
        cfg.password = encrypt_secret(cfg.password, get_settings().session_secret)
    auth = get_auth_settings(db)
    auth.monthly_usage_report = form.get("monthly_usage_report") == "on"
    write_audit(
        db,
        actor=user,
        action="smtp.update",
        entity_type="smtp_config",
        detail=f"{cfg.host} monthly_report={auth.monthly_usage_report}",
    )
    db.commit()
    request.session["flash_ok"] = "SMTP settings saved (password stored encrypted)."
    return RedirectResponse("/smtp", status_code=303)


@router.post("/smtp/test")
def smtp_test(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_platform_admin)],
    to_email: str = Form(""),
):
    to = (to_email or user.email or "").strip()
    if not to:
        request.session["flash_err"] = "Set a destination email (or your user email)."
        return RedirectResponse("/smtp", status_code=303)
    try:
        send_mail(
            db,
            to_email=to,
            subject="OnPrem AI Gateway SMTP test",
            body_text=f"SMTP test OK from OnPrem AI Gateway (sent by {user.username}).\n",
        )
        write_audit(db, actor=user, action="smtp.test", detail=to)
        db.commit()
        request.session["flash_ok"] = f"Test mail sent to {to}."
    except MailError as exc:
        request.session["flash_err"] = f"SMTP test failed: {exc}"
    return RedirectResponse("/smtp", status_code=303)


@router.post("/smtp/monthly-report/send")
def smtp_monthly_report_send(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[WebUser, Depends(require_platform_admin)],
):
    from ..monthly_report import send_monthly_report

    try:
        n, label = send_monthly_report(db, manual=True)
    except MailError as exc:
        request.session["flash_err"] = f"Monthly report failed: {exc}"
        return RedirectResponse("/smtp", status_code=303)
    if n:
        write_audit(db, actor=user, action="smtp.monthly_report", detail=label)
        db.commit()
        request.session["flash_ok"] = (
            f"Monthly report ({label}) sent to {n} platform admin(s)."
        )
    else:
        request.session["flash_err"] = (
            "No platform admin with an email address found — nothing sent. "
            "Set your email under Account (/account), then send again."
        )
    return RedirectResponse("/smtp", status_code=303)
