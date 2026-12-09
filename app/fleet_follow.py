"""Fleet auto-follow: retarget auto* / aliases when the configured model vanishes.

When a box is swapped (gufo/qwen4 → halogenflash/qwen3.6) catalog prune disables
the old id. With ``fleet_alias_follow`` on, resolve-time picks a live chat model
and catalog sync can persist the new target so Settings UI stays honest.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.orm import Session

from .data.models import AuthSettings, BackendSource, CatalogModel, ModelAlias

FleetSlot = Literal["default", "quality", "long"]

_QUANT_RE = re.compile(
    r"(?:UD-)?(?:IQ|Q)(\d)(?:_[A-Z0-9]+)?|(?:UD-)?(?:IQ|Q)(\d)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FleetPick:
    model_id: str
    source_name: str


def fleet_follow_enabled(auth: AuthSettings | None) -> bool:
    if auth is None:
        return False
    return bool(getattr(auth, "fleet_alias_follow", True))


def catalog_model_available(
    db: Session,
    model_id: str | None,
    *,
    kind: str | None = None,
) -> bool:
    mid = (model_id or "").strip()
    if not mid:
        return False
    q = db.query(CatalogModel.id).filter(
        CatalogModel.model_id == mid,
        CatalogModel.enabled.is_(True),
    )
    if kind:
        q = q.filter(CatalogModel.kind == kind)
    return q.first() is not None


def _quant_rank(model_id: str) -> int:
    """Higher is better (F16/BF16 > Q8 > Q5 > Q4 …). Unknown → 0."""
    mid = model_id or ""
    if re.search(r"(?i)(?:^|[-_/])(?:F16|BF16|FP16)(?:$|[-_/])", mid):
        return 16
    best = 0
    for m in _QUANT_RE.finditer(mid):
        digit = m.group(1) or m.group(2)
        if digit:
            best = max(best, int(digit))
    return best


def _ctx_rank(row: CatalogModel) -> int:
    for v in (row.ctx_size, row.n_ctx, row.n_ctx_train):
        if v is not None and int(v) > 0:
            return int(v)
    return 0


def _params_rank(row: CatalogModel) -> int:
    return int(row.n_params or 0)


def _enabled_rows(
    db: Session,
    *,
    kind: str = "chat",
    source_name: str | None = None,
) -> list[CatalogModel]:
    q = db.query(CatalogModel).filter(
        CatalogModel.enabled.is_(True),
        CatalogModel.kind == kind,
    )
    if source_name:
        q = q.filter(CatalogModel.source_name == source_name.strip().lower())
    return q.order_by(CatalogModel.sort_order, CatalogModel.model_id).all()


def _chat_sources_with_models(db: Session, *, kind: str = "chat") -> list[str]:
    rows = (
        db.query(CatalogModel.source_name)
        .filter(CatalogModel.enabled.is_(True), CatalogModel.kind == kind)
        .distinct()
        .all()
    )
    return sorted({(r[0] or "").strip().lower() for r in rows if (r[0] or "").strip()})


def _preferred_fleet_source(
    db: Session,
    *,
    kind: str = "chat",
    preferred_source: str | None = None,
) -> str | None:
    pref = (preferred_source or "").strip().lower() or None
    sources = _chat_sources_with_models(db, kind=kind)
    if not sources:
        return None
    if pref and pref in sources:
        return pref
    if len(sources) == 1:
        return sources[0]
    default = (
        db.query(BackendSource)
        .filter(
            BackendSource.kind == kind,
            BackendSource.is_default.is_(True),
        )
        .first()
    )
    if default is not None:
        name = (default.name or "").strip().lower()
        if name in sources:
            return name
    return sources[0]


def _score_row(row: CatalogModel, slot: FleetSlot | None) -> tuple:
    """Sort key: higher is better."""
    mid = row.model_id or ""
    # Soft-prefer non-VL for plain chat fleet picks.
    vl_penalty = 1 if re.search(r"(?i)(^|[-_/])vl($|[-_/])", mid) else 0
    if slot == "quality":
        return (_quant_rank(mid), _params_rank(row), _ctx_rank(row), -vl_penalty, mid)
    if slot == "long":
        return (_ctx_rank(row), _quant_rank(mid), _params_rank(row), -vl_penalty, mid)
    # default: balanced — params, then quant, then ctx
    return (_params_rank(row), _quant_rank(mid), _ctx_rank(row), -vl_penalty, mid)


def pick_fleet_model(
    db: Session,
    *,
    slot: FleetSlot | None = "default",
    kind: str = "chat",
    preferred_source: str | None = None,
) -> FleetPick | None:
    """Pick a live catalog model for the fleet slot."""
    src = _preferred_fleet_source(db, kind=kind, preferred_source=preferred_source)
    rows = _enabled_rows(db, kind=kind, source_name=src)
    if not rows and src:
        rows = _enabled_rows(db, kind=kind)
    if not rows:
        return None
    best = max(rows, key=lambda r: _score_row(r, slot))
    return FleetPick(model_id=best.model_id, source_name=best.source_name)


def effective_auto_target(
    db: Session | None,
    auth: AuthSettings | None,
    slot: FleetSlot,
    configured: str | None,
) -> tuple[str | None, bool]:
    """Return (model_id, followed). followed=True when fleet replaced a stale target."""
    mid = (configured or "").strip() or None
    if not mid:
        return None, False
    if db is None or not fleet_follow_enabled(auth):
        return mid, False
    if catalog_model_available(db, mid, kind="chat"):
        return mid, False
    pick = pick_fleet_model(db, slot=slot, kind="chat")
    if pick is None:
        return mid, False
    return pick.model_id, True


def _normalized_pref(db: Session, model_id: str, preferred: str | None) -> str | None:
    from .model_aliases import normalize_preferred_source

    cleared = normalize_preferred_source(db, model_id, preferred)
    return cleared or None


def effective_alias_target(
    db: Session,
    auth: AuthSettings | None,
    row: ModelAlias,
) -> tuple[str | None, str | None, bool]:
    """Return (target_model_id, preferred_source, followed)."""
    target = (row.target_model_id or "").strip() or None
    pref = (row.preferred_source or "").strip().lower() or None
    if not target:
        return None, pref, False
    if not fleet_follow_enabled(auth):
        return target, pref, False
    kind = (row.kind or "chat").strip().lower() or "chat"
    if catalog_model_available(db, target, kind=kind):
        return target, _normalized_pref(db, target, pref), False
    # Prefer next live candidate in the pool.
    from .model_aliases import candidate_model_ids

    for mid in candidate_model_ids(row):
        if mid == target:
            continue
        if catalog_model_available(db, mid, kind=kind):
            return mid, _normalized_pref(db, mid, pref), True
    if kind not in ("chat", "embed", "extractor"):
        return target, pref, False
    pick = pick_fleet_model(db, slot="default", kind=kind, preferred_source=pref)
    if pick is None:
        return target, pref, False
    return pick.model_id, pick.source_name, True


def apply_fleet_follow_persist(db: Session) -> dict[str, int]:
    """Rewrite stale auto* settings and alias targets after catalog sync."""
    auth = db.query(AuthSettings).first()
    if auth is None or not fleet_follow_enabled(auth):
        return {"auto": 0, "aliases": 0}

    auto_n = 0
    for slot, attr in (
        ("default", "auto_model_default"),
        ("quality", "auto_model_quality"),
        ("long", "auto_model_long"),
    ):
        configured = (getattr(auth, attr, None) or "").strip()
        if not configured:
            continue
        effective, followed = effective_auto_target(db, auth, slot, configured)  # type: ignore[arg-type]
        if followed and effective and effective != configured:
            setattr(auth, attr, effective[:256])
            auto_n += 1

    alias_n = 0
    rows = db.query(ModelAlias).filter(ModelAlias.enabled.is_(True)).all()
    for row in rows:
        new_target, new_pref, followed = effective_alias_target(db, auth, row)
        if not followed or not new_target:
            continue
        old = (row.target_model_id or "").strip()
        if new_target == old:
            continue
        row.target_model_id = new_target[:256]
        from .model_aliases import candidate_model_ids, normalize_preferred_source, set_candidates

        row.preferred_source = normalize_preferred_source(
            db, new_target, new_pref or row.preferred_source
        )[:64]
        ids = candidate_model_ids(row)
        if new_target not in ids:
            ids.insert(0, new_target)
        set_candidates(db, row, ids, ensure_target=True)
        alias_n += 1

    if auto_n or alias_n:
        db.flush()
    return {"auto": auto_n, "aliases": alias_n}
