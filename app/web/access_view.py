"""Read-only "what may this key call" views (/keys access expand, /me panel).

Renders what the API already computes for the same key — the same primitives
as ``GET /v1/models`` (``models_visible_for_key``, ``effective_services``,
alias gating, ``effective_routing_for_key``) — so the UI can never diverge
from what clients resolve. No grant re-derivation lives here.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from ..config import KINDS, MODEL_CHECK_KINDS
from ..data.models import ApiKey


def _alias_allow_union(db: Session, api_key: ApiKey, allowed_sources: set[str]):
    """The /v1/models handler's alias-visibility gate (mirrors app/main.py).

    Union of the key's per-source model allowlists; ``None`` when any granted
    source is unrestricted (or nothing is restricted).
    """
    from ..auth.check import _models_for_key

    allow_union: set[str] | None = None
    restricted = False
    for src in allowed_sources:
        mset = _models_for_key(api_key, src, db)
        if mset is None:
            allow_union = None
            restricted = False
            break
        restricted = True
        allow_union = (allow_union or set()) | set(mset)
    if not restricted:
        allow_union = None
    return allow_union


def _alias_entries(db: Session, api_key: ApiKey, allowed_sources: set[str], auth):
    """Aliases the key may pass as ``model``, with effective resolution.

    Same gating as ``alias_list_entries``, but always surfaces the resolved
    target (plus the fleet-follow "was" target) — that resolution is the
    point of this view.
    """
    from ..data.catalog import context_length_for_model
    from ..fleet_follow import effective_alias_target
    from ..model_aliases import (
        _catalog_row_for_target,
        alias_visible_for_allow,
        list_aliases,
    )

    allow_union = _alias_allow_union(db, api_key, allowed_sources)
    out: list[dict] = []
    for row in list_aliases(db, enabled_only=True):
        if not alias_visible_for_allow(row, allow=allow_union):
            continue
        configured = (row.target_model_id or "").strip()
        target, pref_eff, followed = effective_alias_target(db, auth, row)
        pref = (pref_eff or "").strip().lower()
        if pref and pref not in allowed_sources:
            continue
        if not target:
            continue
        cat = _catalog_row_for_target(db, target)
        if (
            cat is not None
            and cat.source_name not in allowed_sources
            and (not pref or pref not in allowed_sources)
        ):
            continue
        out.append(
            {
                "alias_id": row.alias_id,
                "resolved_model": target,
                "was_target": (
                    configured
                    if followed and configured and configured != target
                    else None
                ),
                "description": (row.description or "").strip(),
                "ctx": context_length_for_model(cat) if cat is not None else None,
            }
        )
    return out


def key_access_context(db: Session, api_key: ApiKey, *, auth=None) -> dict:
    """Everything ``_key_access_expand.html`` renders for one key."""
    from ..auth.check import _services_for_key
    from ..data.catalog import context_length_for_model, models_visible_for_key
    from ..data.grants import ceiling_for_key
    from ..data.routing_strategy import (
        ROUTING_STRATEGY_LABELS,
        effective_routing_for_key,
    )
    from .accounts import get_auth_settings
    from .ops import _format_model_limits

    if auth is None:
        auth = get_auth_settings(db)

    services = sorted(_services_for_key(api_key, db))
    allowed = set(services)
    rows = models_visible_for_key(db, api_key, kinds=set(MODEL_CHECK_KINDS))
    by_kind: dict[str, list[dict]] = {k: [] for k in KINDS}
    for row in rows:
        by_kind.setdefault(row.kind, []).append(
            {
                "model_id": row.model_id,
                "source_name": row.source_name,
                "ctx": context_length_for_model(row),
            }
        )
    model_groups = [
        (kind, sorted(by_kind[kind], key=lambda r: r["model_id"]))
        for kind in KINDS
        if by_kind.get(kind)
    ]
    strategy, preferred = effective_routing_for_key(auth, api_key)
    ceil = ceiling_for_key(db, api_key)
    return {
        "key": api_key,
        "services": services,
        "model_groups": model_groups,
        "model_total": sum(len(group_rows) for _, group_rows in model_groups),
        "aliases": _alias_entries(db, api_key, allowed, auth),
        "strategy_label": ROUTING_STRATEGY_LABELS.get(strategy, strategy),
        "strategy_from_key": bool((api_key.routing_strategy or "").strip()),
        "preferred_source": preferred,
        "sampling_profile": (api_key.sampling_profile or "").strip() or None,
        "rpm_limit": api_key.rpm_limit,
        "concurrency_limit": api_key.concurrency_limit,
        "daily_quota": api_key.daily_quota,
        "priority": api_key.priority,
        "model_limits_text": _format_model_limits(api_key.model_limits),
        "ceiling_label": ceil.label,
        "grant_empty": not services,
    }


def keys_access_summary(db: Session, keys: list[ApiKey]) -> list[dict]:
    """Compact per-key rows for /me — same primitives, counts only."""
    from .accounts import get_auth_settings

    auth = get_auth_settings(db)
    out: list[dict] = []
    for key in keys:
        ctx = key_access_context(db, key, auth=auth)
        out.append(
            {
                "key": key,
                "services": ctx["services"],
                "model_count": ctx["model_total"],
                "alias_count": len(ctx["aliases"]),
            }
        )
    return out