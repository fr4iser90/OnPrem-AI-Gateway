"""Image generation service: OpenAI ``/v1/images/generations`` → ComfyUI.

ComfyUI speaks its own protocol (POST /prompt with a workflow graph, poll
/history, fetch bytes via /view), so this endpoint translates instead of
proxying. The workflow template is the graph the Qwen-Image-2.1-Turbo stack
accepts (ComfyUI 0.49); slots: prompt, negative, width, height, seed.

Metering reuses the deferred pattern: ``authorize()`` hands back a UsageEvent
id + concurrency lease (kind "image" is in _STREAM_KINDS), and
``finalize_usage_metering`` patches duration/Wh/cost after generation. Wh
comes from the TDP ladder — no sidecar sampling in v1, so the cost badge
stays honestly "estimated".
"""

from __future__ import annotations

import asyncio
import base64
import json
import secrets
import time
import uuid
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from .audit import finalize_usage_metering
from .auth.check import authorize
from .auth.concurrency import release_concurrency_lease
from .config import split_source_path
from .data.backends import address_for_source, get_source_by_name
from .data.db import get_db
from .routing import resolve_routed_source

router = APIRouter()

_TEMPLATE_PATH = Path(__file__).resolve().parent / "workflows" / "qwen_image_turbo.json"

POLL_INTERVAL_S = 1.0
DEADLINE_S = 300.0
SIZE_MIN, SIZE_MAX = 256, 2048
IMAGE_PATH = "/v1/images/generations"


class ImageGenError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


_ERROR_TYPES = {
    400: "invalid_request_error",
    401: "authentication_error",
    403: "permission_error",
    404: "invalid_request_error",
    429: "rate_limit_error",
    502: "upstream_error",
    503: "server_error",
    504: "server_error",
}


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"message": message, "type": _ERROR_TYPES.get(status, "api_error")}},
        status_code=status,
    )


def load_workflow_template() -> dict:
    return json.loads(_TEMPLATE_PATH.read_text(encoding="utf-8"))


def build_workflow(
    template: dict,
    *,
    prompt: str,
    negative: str = "",
    width: int = 1024,
    height: int = 1024,
    seed: int | None = None,
) -> dict:
    """Deep-copy the template and fill the parameter slots."""
    wf = json.loads(json.dumps(template))
    wf["pos"]["inputs"]["prompt"] = prompt
    wf["pos"]["inputs"]["negative_prompt"] = negative
    wf["latent"]["inputs"]["width"] = width
    wf["latent"]["inputs"]["height"] = height
    wf["noise"]["inputs"]["noise_seed"] = (
        seed if seed is not None else secrets.randbelow(2**31)
    )
    return wf


def _comfyui_error_message(entry: dict) -> str:
    for msg in (entry.get("status") or {}).get("messages") or []:
        if isinstance(msg, list) and len(msg) >= 2 and isinstance(msg[1], dict):
            data = msg[1]
            text = data.get("exception_message") or data.get("prompt")
            if text:
                return str(text)[:300]
    return "comfyui_workflow_error"


async def generate_image_bytes(
    base: str,
    workflow: dict,
    *,
    client: httpx.AsyncClient | None = None,
    deadline_s: float = DEADLINE_S,
) -> bytes:
    """POST /prompt → poll /history → fetch the first output image via /view.

    ``base`` may be bare ``host:port`` (source addresses are stored that way)
    or a full URL.
    """
    base = (base or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        base = f"http://{base}"
    owns_client = client is None
    client = client or httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0))
    try:
        try:
            res = await client.post(
                f"{base}/prompt",
                json={"prompt": workflow, "client_id": uuid.uuid4().hex},
            )
        except httpx.HTTPError as exc:
            raise ImageGenError(502, f"comfyui_unreachable: {exc}") from exc
        if res.status_code >= 400:
            raise ImageGenError(502, f"comfyui_rejected: {res.text[:300]}")
        prompt_id = (res.json() or {}).get("prompt_id")
        if not prompt_id:
            raise ImageGenError(502, "comfyui_no_prompt_id")

        deadline = time.monotonic() + deadline_s
        while time.monotonic() < deadline:
            await asyncio.sleep(POLL_INTERVAL_S)
            try:
                hist = await client.get(f"{base}/history/{prompt_id}")
            except httpx.HTTPError:
                continue
            if hist.status_code != 200:
                continue
            entry = (hist.json() or {}).get(prompt_id)
            if not entry:
                continue
            status = entry.get("status") or {}
            # ComfyUI sets completed=True even on execution errors — check
            # status_str first so the node message reaches the client.
            if status.get("status_str") == "error":
                raise ImageGenError(502, _comfyui_error_message(entry))
            if status.get("completed") or status.get("status_str") == "success":
                images: list[dict] = []
                for node_out in (entry.get("outputs") or {}).values():
                    images.extend(node_out.get("images") or [])
                if not images:
                    raise ImageGenError(502, "comfyui_no_images_in_output")
                img = images[0]
                view = await client.get(
                    f"{base}/view",
                    params={
                        "filename": img.get("filename"),
                        "subfolder": img.get("subfolder") or "",
                        "type": img.get("type") or "output",
                    },
                )
                if view.status_code != 200:
                    raise ImageGenError(
                        502, f"comfyui_view_failed: {view.status_code}"
                    )
                return view.content
        raise ImageGenError(504, f"comfyui_timeout_after_{int(deadline_s)}s")
    finally:
        if owns_client:
            await client.aclose()


def _finalize(
    db: Session,
    result,
    duration_ms: float,
    src_row,
    *,
    status_code: int,
) -> None:
    if result.usage_event_id:
        finalize_usage_metering(
            db,
            result.usage_event_id,
            duration_ms=duration_ms,
            watts=None,
            watt_hours=None,
            tdp_watts=getattr(src_row, "tdp_watts", None),
            upstream_status=status_code,
        )
        db.commit()
    release_concurrency_lease(result.concurrency_lease)


@router.post("/v1/onprem/image")
async def onprem_image(request: Request, db: Annotated[Session, Depends(get_db)]):
    from .web.accounts import get_auth_settings

    try:
        payload = await request.json()
    except Exception:
        return _error(400, "request body must be JSON")
    if not isinstance(payload, dict):
        return _error(400, "request body must be a JSON object")

    prompt = (payload.get("prompt") or "").strip()
    if not prompt:
        return _error(400, "prompt is required")
    if payload.get("n", 1) != 1:
        return _error(400, "n > 1 is not supported yet — one image per request")
    size = (payload.get("size") or "1024x1024").strip().lower()
    try:
        w_text, h_text = size.split("x")
        width, height = int(w_text), int(h_text)
    except Exception:
        return _error(400, "size must be WxH, e.g. 1024x1024")
    if (
        not (SIZE_MIN <= width <= SIZE_MAX and SIZE_MIN <= height <= SIZE_MAX)
        or width % 16
        or height % 16
    ):
        return _error(
            400, f"size must be {SIZE_MIN}-{SIZE_MAX} per side and divisible by 16"
        )
    seed = payload.get("seed")
    if seed is not None:
        try:
            seed = int(seed)
        except Exception:
            return _error(400, "seed must be an integer")
    negative = (payload.get("negative_prompt") or "").strip()

    uri = request.headers.get("x-original-uri") or request.url.path
    host = request.headers.get("x-original-host") or request.headers.get("host") or ""
    client_ip = request.headers.get("x-real-ip") or (
        request.client.host if request.client else ""
    )
    raw_key = request.headers.get("x-api-key")
    if not raw_key:
        auth_h = request.headers.get("authorization") or ""
        if auth_h.lower().startswith("bearer "):
            raw_key = auth_h[7:].strip()
    body_bytes = json.dumps(payload).encode("utf-8")

    named, _ = split_source_path(uri)
    model = (payload.get("model") or "").strip()
    if named is not None:
        src = get_source_by_name(db, named)
        if src is None:
            return _error(404, f"unknown_source: {named}")
        if src.kind != "image":
            return _error(400, f"source {named} is kind {src.kind}, not image")
        service = src.name
        model = model or src.name
    else:
        src = resolve_routed_source(
            db, "image", model=model or None, raw_key=raw_key,
            auth=get_auth_settings(db),
        )
        if src is None:
            if not model:
                return _error(400, "model is required for image generation")
            # Same convention as /v1/onprem/entry: unmatched model → 404.
            return _error(404, f"unknown_model: {model}")
        service = src.name

    # authorize() reads the model from the body — keep the resolved model in
    # it so allowlist + catalog checks apply even on /s/{name} paths.
    if model and payload.get("model") != model:
        payload["model"] = model
        body_bytes = json.dumps(payload).encode("utf-8")

    result = authorize(
        db,
        raw_key=raw_key,
        service=service,
        kind="image",
        method="POST",
        path=IMAGE_PATH,
        host=host,
        client_ip=client_ip,
        body=body_bytes,
        content_type="application/json",
        defer_metering=True,
    )
    if result.status != 204:
        release_concurrency_lease(result.concurrency_lease)
        status = result.status if result.status in (401, 403, 429) else 401
        return _error(status, result.reason or "unauthorized")

    backend = address_for_source(db, service)
    if not backend:
        _finalize(db, result, 0.0, get_source_by_name(db, service), status_code=503)
        return _error(503, "backend_not_configured")
    src_row = get_source_by_name(db, service)

    workflow = build_workflow(
        load_workflow_template(),
        prompt=prompt,
        negative=negative,
        width=width,
        height=height,
        seed=seed,
    )
    started = time.perf_counter()
    data: bytes | None = None
    err_status, err_message = 502, "image_generation_failed"
    try:
        data = await generate_image_bytes(backend, workflow, deadline_s=DEADLINE_S)
    except ImageGenError as exc:
        err_status, err_message = exc.status, exc.message
    finally:
        _finalize(
            db,
            result,
            (time.perf_counter() - started) * 1000,
            src_row,
            status_code=200 if data is not None else err_status,
        )
    if data is None:
        return _error(err_status, err_message)
    return JSONResponse(
        {
            "created": int(time.time()),
            "data": [{"b64_json": base64.b64encode(data).decode("ascii")}],
        }
    )