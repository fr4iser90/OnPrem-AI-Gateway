"""OnPrem AI Gateway model aliases: auto / auto-quality / auto-long.

Clients send these ids; auth rewrites to real catalog names before
source pick, grants, and llama-router. Vision still uses Auto-VL after this.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from .fleet_follow import effective_auto_target
from .vision_route import rewrite_json_model

if TYPE_CHECKING:
    from .data.models import AuthSettings

_ALIASES = {
    "auto": "default",
    "auto-quality": "quality",
    "auto-long": "long",
}

_SLOT_LABEL = {
    "default": "Daily coding / chat (MoE + MTP)",
    "quality": "Higher quality MoE (Q5 MTP)",
    "long": "Higher quality MoE for agents (Q5 MTP, 128k ctx)",
}


def auto_alias_slot(model: str | None) -> str | None:
    """Return policy slot name, or None if this is a real model id."""
    if not model:
        return None
    return _ALIASES.get(model.strip().lower())


def target_for_slot(auth: AuthSettings | None, slot: str) -> str | None:
    """Return configured catalog id for this alias slot (or None)."""
    if auth is None:
        return None
    raw = {
        "default": getattr(auth, "auto_model_default", None),
        "quality": getattr(auth, "auto_model_quality", None),
        "long": getattr(auth, "auto_model_long", None),
    }.get(slot)
    mid = (raw or "").strip()
    return mid or None


def resolve_auto_model(
    auth: AuthSettings | None,
    model: str | None,
    db: Session | None = None,
) -> str | None:
    """Real model id if ``model`` is an auto alias with a configured (or followed) target."""
    slot = auto_alias_slot(model)
    if slot is None:
        return None
    configured = target_for_slot(auth, slot)
    effective, _ = effective_auto_target(db, auth, slot, configured)  # type: ignore[arg-type]
    return effective


def rewrite_auto_model(
    body: bytes | None,
    *,
    asked: str | None,
    auth: AuthSettings | None,
    db: Session | None = None,
) -> tuple[bytes | None, str | None]:
    """Rewrite JSON body when asked id is auto*. Returns (body, resolved_or_None)."""
    target = resolve_auto_model(auth, asked, db=db)
    if not target or not body:
        return body, None
    if asked and asked.strip() == target:
        return body, None
    return rewrite_json_model(body, target), target


def auto_alias_list_entries(
    auth: AuthSettings | None,
    db: Session | None = None,
) -> list[dict]:
    """Synthetic /v1/models rows so IDEs can pick auto without catalog sync."""
    if auth is None:
        return []
    out: list[dict] = []
    for alias, slot in (("auto", "default"), ("auto-quality", "quality"), ("auto-long", "long")):
        configured = target_for_slot(auth, slot)
        target, followed = effective_auto_target(db, auth, slot, configured)  # type: ignore[arg-type]
        if not target:
            continue
        label = _SLOT_LABEL[slot]
        arrow = f"→ {target}"
        if followed and configured and configured != target:
            arrow = f"→ {target} (was {configured})"
        entry: dict = {
            "id": alias,
            "object": "model",
            "owned_by": "onprem",
            "created": 0,
            "description": f"{label} {arrow}",
            "resolved_model": target,
        }
        if db is not None:
            from .data.catalog import (
                architecture_for_openai_payload,
                attach_client_context_fields,
                tags_for_openai_payload,
            )
            from .data.models import CatalogModel

            cat = (
                db.query(CatalogModel)
                .filter(
                    CatalogModel.model_id == target,
                    CatalogModel.enabled.is_(True),
                )
                .order_by(CatalogModel.source_name)
                .first()
            )
            if cat is not None:
                attach_client_context_fields(entry, cat)
                tags = tags_for_openai_payload(cat)
                if tags:
                    entry["tags"] = tags
                arch = architecture_for_openai_payload(cat)
                if arch:
                    entry["architecture"] = arch
        out.append(entry)
    return out
