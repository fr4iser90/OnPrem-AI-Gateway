"""Helpers for Playwright UI smoke (E2E=1).

Callers: tests/test_e2e_smoke.py. No prior e2e_helpers.
Spins uvicorn + seeds wizard-complete world. User: "bau smoke"
"""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

from app.data.backends import upsert_source
from app.data.db import hash_api_key
from app.data.models import ApiKey, AuthSettings, CatalogModel, WebUser
from tests.constants import BOOTSTRAP_USER


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def seed_smoke_world() -> None:
    """Source + key so setup wizard is complete; auto + catalog for /help."""
    from app.data import db as dbmod

    assert dbmod.SessionLocal is not None
    with dbmod.SessionLocal() as db:
        admin = db.query(WebUser).filter(WebUser.username == BOOTSTRAP_USER).first()
        assert admin is not None

        upsert_source(
            db,
            name="chat",
            kind="chat",
            address="127.0.0.1:1",
            is_default=True,
        )
        if (
            db.query(CatalogModel)
            .filter(
                CatalogModel.source_name == "chat",
                CatalogModel.model_id == "smoke-model",
            )
            .first()
            is None
        ):
            db.add(
                CatalogModel(
                    source_name="chat",
                    kind="chat",
                    model_id="smoke-model",
                    enabled=True,
                )
            )

        auth = db.query(AuthSettings).first()
        if auth is None:
            auth = AuthSettings()
            db.add(auth)
            db.flush()
        auth.auto_model_default = "smoke-model"
        auth.fleet_alias_follow = True

        if not db.query(ApiKey).filter(ApiKey.owner_user_id == admin.id).first():
            db.add(
                ApiKey(
                    label="smoke-seed",
                    key_hash=hash_api_key("gw_e2e_smoke_seed_key"),
                    key_prefix="gw_e2e",
                    owner_user_id=admin.id,
                    is_active=True,
                )
            )
        db.commit()


def start_uvicorn(app, host: str, port: int):
    import uvicorn

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="e2e-uvicorn", daemon=True)
    thread.start()
    deadline = time.time() + 15.0
    while time.time() < deadline:
        if server.started:
            return server, thread
        time.sleep(0.05)
    raise RuntimeError("uvicorn failed to start for e2e smoke")


def wait_http_ok(url: str, timeout: float = 15.0) -> None:
    import urllib.request

    deadline = time.time() + timeout
    last: Exception | None = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as resp:
                if resp.status < 500:
                    return
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(0.1)
    raise RuntimeError(f"server not ready at {url}: {last}")


def screenshot_dir() -> Path:
    root = Path(__file__).resolve().parents[1] / "artifacts" / "ui-smoke"
    root.mkdir(parents=True, exist_ok=True)
    return root
