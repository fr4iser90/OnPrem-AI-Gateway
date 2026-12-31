"""GET /v1/help — per-key capability document so agents and clients self-configure.

Reuses the same key auth and the same visibility primitives as GET /v1/models
(``models_visible_for_key``, ``_services_for_key`` / ``_models_for_key``,
``alias_list_entries``, ``hidden_catalog_ids``), so the document can never
advertise more than the calling key may actually use. Capabilities without a
visible model or alias are omitted entirely.
"""

from __future__ import annotations

from sqlalchemy.orm import Session


def _alias_ids_for_key(db: Session, api_key) -> list[str]:
    """Visible alias ids — same allow-union rules as GET /v1/models.

    Includes the synthetic auto* family (auto_alias_list_entries), which
    /v1/models prepends to the DB aliases — missing it here would make the
    help document under-report what the key may call.
    """
    from .auto_route import auto_alias_list_entries
    from .auth.check import _models_for_key, _services_for_key
    from .model_aliases import alias_list_entries
    from .web.accounts import get_auth_settings

    auth = get_auth_settings(db)
    allowed_sources = _services_for_key(api_key, db)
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
    entries = auto_alias_list_entries(auth, db=db) + alias_list_entries(
        db,
        allow=allow_union,
        allowed_sources=allowed_sources if allowed_sources else None,
        auth=auth,
    )
    # Order-preserving dedup (auto* ids are reserved, but be robust anyway).
    return list(dict.fromkeys(e["id"] for e in entries))


def build_help_payload(db: Session, api_key, base_url: str) -> dict:
    """Capability document for one API key, scoped to what that key may call."""
    from . import __version__
    from .config import MODEL_CHECK_KINDS
    from .data.catalog import models_visible_for_key
    from .model_aliases import hidden_catalog_ids

    rows = models_visible_for_key(db, api_key, kinds=frozenset(MODEL_CHECK_KINDS))
    hidden = hidden_catalog_ids(db)
    by_kind: dict[str, list[str]] = {}
    notes_by_kind: dict[str, dict[str, str]] = {}
    for r in rows:
        if r.model_id in hidden:
            continue
        by_kind.setdefault(r.kind, []).append(r.model_id)
        note = (r.short_note or "").strip()
        if note:
            notes_by_kind.setdefault(r.kind, {})[r.model_id] = note
    for ids in by_kind.values():
        ids.sort()

    alias_ids = _alias_ids_for_key(db, api_key)
    chat_models = by_kind.get("chat", [])
    caps: dict[str, dict] = {}

    if chat_models or alias_ids:
        pick = "auto" if "auto" in alias_ids else (
            chat_models[0] if chat_models else alias_ids[0]
        )
        caps["chat"] = {
            "endpoint": "POST /v1/chat/completions",
            "models": chat_models,
            "aliases": alias_ids,
            "args": {
                "model": "'auto' (recommended — follows your fleet) or one of models / aliases",
                "messages": (
                    'conversation history; each {"role", "content"}, '
                    "role = system | user | assistant"
                ),
                "stream": "optional — true for server-sent events",
            },
            "example": (
                f'curl -s "{base_url}/chat/completions" \\\n'
                '  -H "X-Api-Key: YOUR_KEY" \\\n'
                '  -H "Content-Type: application/json" \\\n'
                f'  -d \'{{"model":"{pick}","messages":[{{"role":"user","content":"Hello"}}]}}\''
            ),
        }
        caps["anthropic"] = {
            "endpoint": "POST /v1/messages",
            "models": chat_models,
            "aliases": alias_ids,
            "note": (
                "Anthropic Messages dialect (Claude Code compatible) — translated "
                "to chat upstream; same models and aliases as chat. Authenticate "
                "with x-api-key or Authorization: Bearer — either one works."
            ),
            "headers": {
                "x-api-key": "YOUR_KEY",
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            "headers_bearer": {
                "Authorization": "Bearer YOUR_KEY",
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            "args": {
                "model": "'auto' or a chat model id",
                "max_tokens": "required — cap on response tokens",
                "messages": (
                    "conversation; a system prompt may be top-level or a message"
                ),
            },
            "example": (
                f'curl -s "{base_url}/messages" \\\n'
                '  -H "x-api-key: YOUR_KEY" \\\n'
                '  -H "anthropic-version: 2023-06-01" \\\n'
                '  -H "Content-Type: application/json" \\\n'
                f'  -d \'{{"model":"{pick}","max_tokens":256,"messages":[{{"role":"user","content":"Hello"}}]}}\''
            ),
        }

    embed_models = by_kind.get("embed", [])
    if embed_models:
        caps["embed"] = {
            "endpoint": "POST /v1/embeddings",
            "models": embed_models,
            "args": {
                "model": "an embedding model id (see models)",
                "input": "a string, or an array of strings, to embed",
            },
            "example": (
                f'curl -s "{base_url}/embeddings" \\\n'
                '  -H "X-Api-Key: YOUR_KEY" \\\n'
                '  -H "Content-Type: application/json" \\\n'
                f'  -d \'{{"model":"{embed_models[0]}","input":"Hello"}}\''
            ),
        }

    extract_models = by_kind.get("extractor", [])
    if extract_models:
        caps["extractor"] = {
            "endpoint": "POST /v1/extract",
            "models": extract_models,
            "args": {
                "model": "an extractor model id (see models)",
                "messages": (
                    "same shape as chat completions — carry the schema and the "
                    "document in the message content / response_format as your "
                    "tool expects"
                ),
            },
            "example": (
                f'curl -s "{base_url}/extract" \\\n'
                '  -H "X-Api-Key: YOUR_KEY" \\\n'
                '  -H "Content-Type: application/json" \\\n'
                f'  -d \'{{"model":"{extract_models[0]}","messages":[{{"role":"user","content":"Extract the entities from this text."}}]}}\''
            ),
        }

    stt_models = by_kind.get("stt", [])
    if stt_models:
        caps["stt"] = {
            "endpoint": "POST /v1/audio/transcriptions",
            "content_type": "multipart/form-data",
            "models": stt_models,
            "args": {
                "file": "required — the audio file (mp3, wav, …)",
                "model": "your STT model id (see models)",
                "language": "optional",
                "response_format": "optional",
                "prompt": "optional",
            },
            "example": (
                f'curl -s "{base_url}/audio/transcriptions" \\\n'
                '  -H "X-Api-Key: YOUR_KEY" \\\n'
                '  -F "file=@audio.mp3" \\\n'
                f'  -F "model={stt_models[0]}"'
            ),
        }

    tts_models = by_kind.get("tts", [])
    if tts_models:
        caps["tts"] = {
            "endpoint": "POST /v1/audio/speech",
            "models": tts_models,
            "hint": (
                'model = the TTS voice / model id (see models) — not the word '
                '"tts"; the response is audio bytes, so save with -o'
            ),
            "args": {
                "model": "the voice id (see models)",
                "input": "required — the text to speak",
                "response_format": "optional — wav | mp3 | … (backend default)",
                "voice": "optional (used by some backends)",
                "speed": "optional",
            },
            "example": (
                f'curl -s "{base_url}/audio/speech" \\\n'
                '  -H "X-Api-Key: YOUR_KEY" \\\n'
                '  -H "Content-Type: application/json" \\\n'
                f'  -d \'{{"model":"{tts_models[0]}","input":"Hello world","response_format":"wav"}}\' \\\n'
                "  -o speech.wav"
            ),
        }

    image_models = by_kind.get("image", [])
    if image_models:
        caps["image"] = {
            "endpoint": "POST /v1/images/generations",
            "models": image_models,
            "note": "answers with base64 PNG in data[].b64_json",
            "args": {
                "model": "image model id (see models; optional with a single image source)",
                "prompt": "required — what to generate",
                "size": (
                    '"WIDTHxHEIGHT", 256–2048 per side, divisible by 16 '
                    '(e.g. "1024x1024")'
                ),
                "n": "images per call — must be 1",
                "negative_prompt": "optional — what to avoid",
                "seed": "optional integer — for reproducible results",
            },
            "example": (
                f'curl -s "{base_url}/images/generations" \\\n'
                '  -H "X-Api-Key: YOUR_KEY" \\\n'
                '  -H "Content-Type: application/json" \\\n'
                f'  -d \'{{"model":"{image_models[0]}","prompt":"a red fox in snow","size":"1024x1024","n":1}}\''
            ),
        }

    # Admin catalog notes surface as descriptions — the same text
    # /v1/models sends per model — so clients and agents learn what really
    # runs behind an id (model name, quantization, …). The anthropic block
    # mirrors chat like everything else.
    for name, cap in caps.items():
        notes = notes_by_kind.get("chat" if name == "anthropic" else name)
        if notes:
            cap["descriptions"] = notes

    return {
        "gateway": {
            "name": "OnPrem-AI-Gateway",
            "version": __version__,
            "base_url": base_url,
            "auth": (
                "Send your key as X-Api-Key or Authorization: Bearer. The "
                "examples use the YOUR_KEY placeholder — insert your own key at "
                "call time; never paste a real key into shared notes."
            ),
        },
        "capabilities": caps,
        "models": {
            "endpoint": "GET /v1/models",
            "kinds_param": (
                "default lists chat, embed and extractor models; add ?kinds=all "
                "(or ?kinds=stt,tts,image) to also list audio / image models"
            ),
            "example": f'curl -s "{base_url}/models?kinds=all" -H "X-Api-Key: YOUR_KEY"',
        },
        "usage": {
            "endpoint": "GET /v1/usage",
            "args": {"days": "lookback window in days (default 7)"},
            "note": "scoped to the calling key",
            "example": f'curl -s "{base_url}/usage?days=30" -H "X-Api-Key: YOUR_KEY"',
        },
    }