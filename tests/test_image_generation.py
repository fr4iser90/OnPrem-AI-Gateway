"""Image generation service: workflow template, ComfyUI adapter, endpoint.

Covers the OpenAI-shaped /v1/images/generations → ComfyUI translator:
template slot filling, /prompt → /history → /view plumbing, request
validation, grants, and deferred metering finalization (TDP estimate).
"""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path

import httpx
import pytest

import app.image_route as ir
from app.config import kind_from_upstream_path
from app.data.backends import upsert_source
from app.data.catalog import sync_catalog_from_sources
from app.data.db import hash_api_key
from app.data.models import (
    ApiKey,
    Base,
    CatalogModel,
    ServiceGrant,
    UsageEvent,
    WebUser,
    make_engine,
    make_session_factory,
)
from tests.constants import BOOTSTRAP_USER

IMAGE_KEY = "gw_image_key_seed"


def _session(tmp_path: Path):
    eng = make_engine(str(tmp_path / "img.db"))
    Base.metadata.create_all(bind=eng)
    return make_session_factory(eng)()


# --- template / workflow building ---


def test_template_loads_with_turbo_graph():
    wf = ir.load_workflow_template()
    assert wf["unet"]["class_type"] == "UNETLoader"
    assert wf["pos"]["class_type"] == "TextEncodeQwenImage21"
    assert wf["guider"]["inputs"]["cfg"] == 1.0
    assert wf["latent"]["inputs"]["width"] == 1024


def test_build_workflow_fills_slots():
    template = ir.load_workflow_template()
    wf = ir.build_workflow(
        template, prompt="a red cube", negative="blur", width=512, height=768, seed=7
    )
    assert wf["pos"]["inputs"]["prompt"] == "a red cube"
    assert wf["pos"]["inputs"]["negative_prompt"] == "blur"
    assert wf["latent"]["inputs"]["width"] == 512
    assert wf["latent"]["inputs"]["height"] == 768
    assert wf["noise"]["inputs"]["noise_seed"] == 7
    # Template must not be mutated.
    assert template["pos"]["inputs"]["prompt"] == ""
    assert template["latent"]["inputs"]["width"] == 1024


def test_build_workflow_random_seed_in_range():
    wf = ir.build_workflow(ir.load_workflow_template(), prompt="x", seed=None)
    seed = wf["noise"]["inputs"]["noise_seed"]
    assert isinstance(seed, int) and 0 <= seed < 2**31


def test_kind_plumbing():
    from app.auth.check import _STREAM_KINDS
    from app.config import KINDS

    assert kind_from_upstream_path("/v1/images/generations") == "image"
    assert "image" in KINDS
    # Deferred metering + concurrency lease apply to image requests.
    assert "image" in _STREAM_KINDS


# --- catalog sync placeholder ---


def test_sync_seeds_image_placeholder(tmp_path: Path):
    db = _session(tmp_path)
    upsert_source(db, name="qwenimage", kind="image", address="127.0.0.1:8189")
    db.commit()
    sync_catalog_from_sources(db)
    db.commit()
    row = (
        db.query(CatalogModel)
        .filter(CatalogModel.source_name == "qwenimage")
        .one()
    )
    assert row.model_id == "qwenimage"
    assert row.kind == "image"
    assert row.enabled is True
    assert "ComfyUI" in (row.short_note or "")


# --- ComfyUI adapter (MockTransport) ---


def _adapter_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_generate_image_bytes_happy_path(monkeypatch):
    monkeypatch.setattr(ir, "POLL_INTERVAL_S", 0.01)
    png = b"\x89PNG\r\n\x1a\nfakebytes"
    polls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.scheme == "http"  # bare host:port gets normalized
        path = request.url.path
        if path == "/prompt":
            body = json.loads(request.content)
            assert body["prompt"]["pos"]["inputs"]["prompt"] == "hi"
            return httpx.Response(200, json={"prompt_id": "p1", "number": 1})
        if path == "/history/p1":
            polls["n"] += 1
            if polls["n"] == 1:
                return httpx.Response(200, json={})
            return httpx.Response(
                200,
                json={
                    "p1": {
                        "status": {"completed": True, "status_str": "success"},
                        "outputs": {
                            "9": {
                                "images": [
                                    {
                                        "filename": "onprem_001.png",
                                        "subfolder": "",
                                        "type": "output",
                                    }
                                ]
                            }
                        },
                    }
                },
            )
        if path == "/view":
            assert request.url.params["filename"] == "onprem_001.png"
            return httpx.Response(200, content=png)
        return httpx.Response(404)

    wf = ir.build_workflow(ir.load_workflow_template(), prompt="hi")
    out = asyncio.run(
        ir.generate_image_bytes(
            "127.0.0.1:8189", wf, client=_adapter_client(handler), deadline_s=5
        )
    )
    assert out == png


def test_generate_image_bytes_upstream_dead():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    wf = ir.build_workflow(ir.load_workflow_template(), prompt="hi")
    with pytest.raises(ir.ImageGenError) as ei:
        asyncio.run(
            ir.generate_image_bytes(
                "127.0.0.1:8189", wf, client=_adapter_client(handler), deadline_s=5
            )
        )
    assert ei.value.status == 502
    assert "comfyui_unreachable" in ei.value.message


def test_generate_image_bytes_workflow_error():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/prompt":
            return httpx.Response(200, json={"prompt_id": "p1"})
        return httpx.Response(
            200,
            json={
                "p1": {
                    "status": {
                        "completed": True,
                        "status_str": "error",
                        "messages": [
                            ["execution_error", {"exception_message": "node KSamplerSelect missing"}]
                        ],
                    },
                    "outputs": {},
                }
            },
        )

    wf = ir.build_workflow(ir.load_workflow_template(), prompt="hi")
    with pytest.raises(ir.ImageGenError) as ei:
        asyncio.run(
            ir.generate_image_bytes(
                "http://x:8189", wf, client=_adapter_client(handler), deadline_s=5
            )
        )
    assert ei.value.status == 502
    assert "KSamplerSelect" in ei.value.message


def test_generate_image_bytes_timeout(monkeypatch):
    monkeypatch.setattr(ir, "POLL_INTERVAL_S", 0.01)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/prompt":
            return httpx.Response(200, json={"prompt_id": "p1"})
        return httpx.Response(200, json={})  # never completes

    wf = ir.build_workflow(ir.load_workflow_template(), prompt="hi")
    with pytest.raises(ir.ImageGenError) as ei:
        asyncio.run(
            ir.generate_image_bytes(
                "http://x:8189", wf, client=_adapter_client(handler), deadline_s=0.05
            )
        )
    assert ei.value.status == 504


# --- endpoint (TestClient + admin_client fixture) ---


def _seed_image_world(*, grant_service: str = "qwenimage", tdp_watts: float | None = 120.0):
    from app.data import db as dbmod

    with dbmod.SessionLocal() as db:
        src = upsert_source(
            db, name="qwenimage", kind="image", address="127.0.0.1:8189"
        )
        if tdp_watts is not None:
            src.tdp_watts = tdp_watts
        db.commit()
        sync_catalog_from_sources(db)
        db.commit()
        admin = db.query(WebUser).filter(WebUser.username == BOOTSTRAP_USER).first()
        key = ApiKey(
            label="img-test",
            key_hash=hash_api_key(IMAGE_KEY),
            key_prefix="gw_img",
            owner_user_id=admin.id if admin else None,
            is_active=True,
        )
        db.add(key)
        db.flush()
        # Explicit key grants win over the admin ceiling — a key granted only
        # "chat" must NOT reach the image source.
        db.add(ServiceGrant(api_key_id=key.id, service=grant_service))
        db.commit()


def _latest_event():
    from app.data import db as dbmod

    with dbmod.SessionLocal() as db:
        return (
            db.query(UsageEvent)
            .filter(UsageEvent.path == ir.IMAGE_PATH)
            .order_by(UsageEvent.id.desc())
            .first()
        )


def test_image_endpoint_requires_prompt(admin_client):
    resp = admin_client.post(
        "/v1/onprem/image",
        headers={"X-Api-Key": IMAGE_KEY, "x-original-uri": "/v1/images/generations"},
        json={"model": "qwenimage"},
    )
    assert resp.status_code == 400
    assert "prompt" in resp.json()["error"]["message"]


def test_image_endpoint_rejects_bad_size(admin_client):
    for size in ("100x100", "1024x1023", "big", "1024"):
        resp = admin_client.post(
            "/v1/onprem/image",
            headers={"X-Api-Key": IMAGE_KEY, "x-original-uri": "/v1/images/generations"},
            json={"model": "qwenimage", "prompt": "x", "size": size},
        )
        assert resp.status_code == 400, size


def test_image_endpoint_rejects_n_gt_1(admin_client):
    resp = admin_client.post(
        "/v1/onprem/image",
        headers={"X-Api-Key": IMAGE_KEY, "x-original-uri": "/v1/images/generations"},
        json={"model": "qwenimage", "prompt": "x", "n": 2},
    )
    assert resp.status_code == 400


def test_image_endpoint_needs_service_grant(admin_client, monkeypatch):
    # Key granted "chat" only — the image source is not in its effective set.
    _seed_image_world(grant_service="chat")

    async def _never(base, workflow, **kw):  # pragma: no cover
        raise AssertionError("must not reach the backend without a grant")

    monkeypatch.setattr(ir, "generate_image_bytes", _never)
    # Named path: authorize() rejects with 403 (service explicitly granted-check).
    resp = admin_client.post(
        "/v1/onprem/image",
        headers={
            "X-Api-Key": IMAGE_KEY,
            "x-original-uri": "/s/qwenimage/v1/images/generations",
        },
        json={"prompt": "x"},
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["message"] == "service_not_allowed"
    # Routed path behaves the same: admin keys route without the grant filter,
    # but authorize() still enforces the key's explicit grants → 403.
    resp = admin_client.post(
        "/v1/onprem/image",
        headers={"X-Api-Key": IMAGE_KEY, "x-original-uri": "/v1/images/generations"},
        json={"model": "qwenimage", "prompt": "x"},
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["message"] == "service_not_allowed"


def test_image_endpoint_unknown_model_404(admin_client):
    _seed_image_world()
    resp = admin_client.post(
        "/v1/onprem/image",
        headers={"X-Api-Key": IMAGE_KEY, "x-original-uri": "/v1/images/generations"},
        json={"model": "does-not-exist", "prompt": "x"},
    )
    assert resp.status_code == 404


def test_image_endpoint_happy_path(admin_client, monkeypatch):
    _seed_image_world()
    png = b"\x89PNG\r\n\x1a\nfakebytes"
    seen: dict = {}

    async def fake_generate(base, workflow, *, client=None, deadline_s=ir.DEADLINE_S):
        seen["base"] = base
        seen["workflow"] = workflow
        return png

    monkeypatch.setattr(ir, "generate_image_bytes", fake_generate)
    resp = admin_client.post(
        "/v1/onprem/image",
        headers={"X-Api-Key": IMAGE_KEY, "x-original-uri": "/v1/images/generations"},
        json={
            "model": "qwenimage",
            "prompt": "a red cube",
            "size": "1024x1024",
            "seed": 42,
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert base64.b64decode(data["data"][0]["b64_json"]) == png
    assert seen["base"] == "127.0.0.1:8189"
    assert seen["workflow"]["pos"]["inputs"]["prompt"] == "a red cube"
    assert seen["workflow"]["noise"]["inputs"]["noise_seed"] == 42

    ev = _latest_event()
    assert ev is not None
    assert ev.result == "ok"
    assert ev.status == 200
    assert ev.service == "qwenimage"
    assert ev.duration_ms is not None and ev.duration_ms >= 0
    # TDP ladder produced a Wh estimate (no sidecar in tests).
    assert ev.watt_hours is not None and ev.watt_hours >= 0


def test_image_endpoint_named_source_path(admin_client, monkeypatch):
    _seed_image_world()
    png = b"\x89PNG\r\n\x1a\nnamed"
    seen: dict = {}

    async def fake_generate(base, workflow, *, client=None, deadline_s=ir.DEADLINE_S):
        seen["workflow"] = workflow
        return png

    monkeypatch.setattr(ir, "generate_image_bytes", fake_generate)
    resp = admin_client.post(
        "/v1/onprem/image",
        headers={
            "X-Api-Key": IMAGE_KEY,
            "x-original-uri": "/s/qwenimage/v1/images/generations",
        },
        json={"prompt": "via named path"},
    )
    assert resp.status_code == 200, resp.text
    # Model defaults to the source name and reaches authorize via the body.
    assert seen["workflow"]["pos"]["inputs"]["prompt"] == "via named path"
    ev = _latest_event()
    assert ev.model == "qwenimage"


def test_image_endpoint_timeout_maps_to_504(admin_client, monkeypatch):
    _seed_image_world()

    async def fake_generate(base, workflow, *, client=None, deadline_s=ir.DEADLINE_S):
        raise ir.ImageGenError(504, "comfyui_timeout_after_300s")

    monkeypatch.setattr(ir, "generate_image_bytes", fake_generate)
    resp = admin_client.post(
        "/v1/onprem/image",
        headers={"X-Api-Key": IMAGE_KEY, "x-original-uri": "/v1/images/generations"},
        json={"model": "qwenimage", "prompt": "x"},
    )
    assert resp.status_code == 504
    ev = _latest_event()
    assert ev is not None
    assert ev.status == 504
    assert ev.duration_ms is not None