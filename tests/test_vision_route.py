"""Unit tests for optional VL auto-routing helpers."""

from __future__ import annotations

import json
from pathlib import Path

from app.auth.concurrency import ConcurrencyLease
from app.data.models import Base, CatalogModel, make_engine, make_session_factory
from app.vision_route import (
    mint_forward_ticket,
    model_is_vision,
    parse_forward_ticket,
    request_needs_vision,
    resolve_vl_model,
    rewrite_json_model,
)


def _session(tmp_path: Path):
    eng = make_engine(str(tmp_path / "vl.db"))
    Base.metadata.create_all(bind=eng)
    return make_session_factory(eng)()


def test_request_needs_vision_image_url():
    body = json.dumps(
        {
            "model": "qwen",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "what?"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/png;base64,xx"},
                        },
                    ],
                }
            ],
        }
    ).encode()
    assert request_needs_vision(body, "application/json") is True


def test_request_needs_vision_text_only():
    body = json.dumps(
        {
            "model": "qwen",
            "messages": [{"role": "user", "content": "hello"}],
        }
    ).encode()
    assert request_needs_vision(body, "application/json") is False


def test_request_needs_vision_large_body():
    """A megabyte-scale image part must not hide the vision detection (no truncated parse)."""
    huge = "A" * 2_100_000
    body = json.dumps(
        {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64," + huge},
                        }
                    ],
                }
            ],
            "model": "auto",
        }
    ).encode()
    assert len(body) > 2_000_000
    assert request_needs_vision(body, "application/json") is True


def test_resolve_vl_sibling(tmp_path: Path):
    db = _session(tmp_path)
    db.add(
        CatalogModel(
            source_name="chat",
            kind="chat",
            model_id="Qwen2.5-7B-Instruct",
            enabled=True,
            tags="",
        )
    )
    db.add(
        CatalogModel(
            source_name="chat",
            kind="chat",
            model_id="Qwen2.5-VL-7B-Instruct",
            enabled=True,
            tags="vision",
        )
    )
    db.commit()
    assert model_is_vision(db, "chat", "Qwen2.5-VL-7B-Instruct") is True
    assert model_is_vision(db, "chat", "Qwen2.5-7B-Instruct") is False
    assert (
        resolve_vl_model(db, "chat", "Qwen2.5-7B-Instruct")
        == "Qwen2.5-VL-7B-Instruct"
    )
    assert resolve_vl_model(db, "chat", "Qwen2.5-VL-7B-Instruct") is None


def test_resolve_vl_suffix(tmp_path: Path):
    db = _session(tmp_path)
    db.add(
        CatalogModel(
            source_name="chat", kind="chat", model_id="Foo-Q4_K_M", enabled=True
        )
    )
    db.add(
        CatalogModel(
            source_name="chat",
            kind="chat",
            model_id="Foo-VL-Q4_K_M",
            enabled=True,
            tags="vision",
        )
    )
    db.commit()
    assert resolve_vl_model(db, "chat", "Foo-Q4_K_M") == "Foo-VL-Q4_K_M"


def test_rewrite_json_model():
    raw = b'{"model":"a","messages":[]}'
    out = rewrite_json_model(raw, "a-VL")
    assert json.loads(out)["model"] == "a-VL"


def test_group_models_vl_pairs_suffix(tmp_path: Path):
    db = _session(tmp_path)
    a = CatalogModel(
        source_name="chat",
        kind="chat",
        model_id="Qwen3.6-35B-A3B-UD-Q4_K_M",
        enabled=True,
        tags="tools",
    )
    b = CatalogModel(
        source_name="chat",
        kind="chat",
        model_id="Qwen3.6-35B-A3B-UD-Q4_K_M-VL",
        enabled=True,
        tags="vision,tools",
    )
    c = CatalogModel(
        source_name="chat",
        kind="chat",
        model_id="GemCod-R-Sapphire-270M",
        enabled=True,
        tags="code",
    )
    db.add_all([a, b, c])
    db.commit()
    from app.vision_route import group_models_vl_pairs

    pairs = group_models_vl_pairs([a, b, c])
    assert len(pairs) == 2
    assert pairs[0][0].model_id == "Qwen3.6-35B-A3B-UD-Q4_K_M"
    assert pairs[0][1].model_id == "Qwen3.6-35B-A3B-UD-Q4_K_M-VL"
    assert pairs[1][0].model_id == "GemCod-R-Sapphire-270M"
    assert pairs[1][1] is None


def test_group_kind_rows_vl_pairs_per_source(tmp_path: Path):
    db = _session(tmp_path)
    a = CatalogModel(
        source_name="chat",
        kind="chat",
        model_id="Foo-Q4",
        enabled=True,
    )
    b = CatalogModel(
        source_name="chat",
        kind="chat",
        model_id="Foo-Q4-VL",
        enabled=True,
        modalities_in="text,image",
    )
    other = CatalogModel(
        source_name="other",
        kind="chat",
        model_id="Foo-Q4-VL",
        enabled=True,
        modalities_in="text,image",
    )
    db.add_all([a, b, other])
    db.commit()
    from app.vision_route import group_kind_rows_vl_pairs

    flat = group_kind_rows_vl_pairs([a, b, other], pair=False)
    assert len(flat) == 3
    assert all(vl is None for _, vl in flat)

    paired = group_kind_rows_vl_pairs([a, b, other], pair=True)
    assert len(paired) == 2
    assert paired[0][0].model_id == "Foo-Q4"
    assert paired[0][1].model_id == "Foo-Q4-VL"
    assert paired[0][1].source_name == "chat"
    assert paired[1][0].model_id == "Foo-Q4-VL"
    assert paired[1][0].source_name == "other"
    assert paired[1][1] is None


def test_forward_ticket_roundtrip():
    t = mint_forward_ticket(
        secret="s",
        service="chat",
        backend="10.0.0.1:1",
        rewrite_uri="/v1/chat/completions",
        rewrite_model="x-VL",
        usage_id=42,
    )
    p = parse_forward_ticket(t, "s")
    assert p is not None
    assert p["service"] == "chat"
    assert p["model"] == "x-VL"
    assert p["uid"] == 42
    assert parse_forward_ticket(t, "wrong") is None


def test_forward_ticket_carries_source_key():
    lease = ConcurrencyLease(key_id=3, user_id=9, model="m", source_key="10.0.0.2:8080")
    t = mint_forward_ticket(
        secret="s",
        service="chat",
        backend="10.0.0.2:8080",
        rewrite_uri="/v1/chat/completions",
        concurrency_lease=lease,
    )
    p = parse_forward_ticket(t, "s")
    assert p is not None
    assert p["sk"] == "10.0.0.2:8080"


def test_forward_ticket_passthrough_no_model():
    t = mint_forward_ticket(
        secret="s",
        service="chat",
        backend="10.0.0.1:1",
        rewrite_uri="/v1/chat/completions",
        usage_id=7,
    )
    p = parse_forward_ticket(t, "s")
    assert p is not None
    assert p["model"] == ""
    assert p["uid"] == 7
