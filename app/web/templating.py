"""Jinja helpers — inject teams_enabled into every logged-in page."""

from __future__ import annotations

from fastapi.templating import Jinja2Templates
from pathlib import Path


def make_templates() -> Jinja2Templates:
    templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

    def _display_name(user) -> str:
        try:
            from .accounts import user_display_name

            return user_display_name(user)
        except Exception:
            return getattr(user, "username", "") or getattr(user, "email", "") or ""

    templates.env.filters["display_name"] = _display_name

    def _compact_number(value) -> str:
        """Short token/metric counts: 96000 → '96k', 1250000 → '1.25M'."""
        try:
            n = float(value or 0)
        except (TypeError, ValueError):
            return "0"
        sign = "-" if n < 0 else ""
        n = abs(n)
        if n >= 1_000_000:
            return f"{sign}{n / 1_000_000:.2f}".rstrip("0").rstrip(".") + "M"
        if n >= 1_000:
            return f"{sign}{n / 1_000:.1f}".rstrip("0").rstrip(".") + "k"
        return f"{sign}{n:.0f}"

    templates.env.globals["compact_number"] = _compact_number

    # Cost display helpers (0.4): formulas stay in app/cost.py, templates
    # only format. Registered as globals so every page can call them.
    from ..cost import (
        energy_unit,
        energy_value,
        format_cost,
        format_energy,
        format_money,
    )

    templates.env.globals["format_cost"] = format_cost
    templates.env.globals["format_money"] = format_money
    templates.env.globals["format_energy"] = format_energy
    templates.env.globals["energy_value"] = energy_value
    templates.env.globals["energy_unit"] = energy_unit

    original = templates.TemplateResponse

    def TemplateResponse(request, name, context=None, status_code=200, **kwargs):
        context = dict(context or {})
        if "teams_enabled" not in context:
            try:
                from ..data.db import SessionLocal
                from .accounts import get_auth_settings, operator_public

                if SessionLocal is not None:
                    db = SessionLocal()
                    try:
                        auth = get_auth_settings(db)
                        context["teams_enabled"] = bool(auth.teams_enabled)
                        context.setdefault("operator", operator_public(auth))
                        context.setdefault("auth", auth)
                    finally:
                        db.close()
                else:
                    context["teams_enabled"] = False
            except Exception:
                context["teams_enabled"] = False
        if "operator" not in context:
            context["operator"] = {
                "name": "",
                "address": "",
                "email": "support@fr4iser.com",
                "phone": "",
                "complete": False,
                "from_env": False,
            }
        if "display_tz" not in context and context.get("user") is not None:
            try:
                from ..stats import zone_from_request

                context["display_tz"] = str(
                    zone_from_request(request, context.get("user"))
                )
            except Exception:
                context["display_tz"] = "UTC"
        if context.get("user") is not None and "display_name" not in context:
            try:
                from .accounts import user_display_name

                context["display_name"] = user_display_name(context["user"])
            except Exception:
                context["display_name"] = getattr(context["user"], "username", "") or ""
        if "setup_incomplete" not in context:
            context["setup_incomplete"] = bool(
                getattr(request.state, "setup_incomplete", False)
            )
        if "pw_policy" not in context:
            try:
                from ..password_policy import policy_for_template

                context["pw_policy"] = policy_for_template()
            except Exception:
                context["pw_policy"] = {"min_len": 8, "max_len": 72}
        if "app_version" not in context:
            try:
                from .. import __version__

                context["app_version"] = __version__
            except Exception:
                context["app_version"] = ""
        return original(
            request, name, context, status_code=status_code, **kwargs
        )

    templates.TemplateResponse = TemplateResponse  # type: ignore[method-assign]
    return templates
