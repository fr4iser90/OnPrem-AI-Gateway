"""Admin-only source start/stop control via configured HTTP endpoints.

Covers the /services control feature: per-source start/stop URLs (+ optional
Bearer token, encrypted at rest), the POST /services/{id}/control route (admin
only, hard timeout, no redirects, audited), button visibility and URL
validation on save.
"""

from __future__ import annotations

import httpx

from app.data import db as dbmod
from app.data.models import AuditLog, BackendSource

CTRL_PATH = "/services/1/control"


def _set_control(start: str = "", stop: str = "", token: str = "") -> None:
    with dbmod.SessionLocal() as db:
        src = db.get(BackendSource, 1)
        src.control_start_url = start
        src.control_stop_url = stop
        src.control_token = token
        db.commit()


def _audit_details() -> list[str]:
    with dbmod.SessionLocal() as db:
        return [
            a.detail
            for a in db.query(AuditLog)
            .filter(AuditLog.action == "source.control")
            .all()
        ]


def test_control_requires_login(gateway_client):
    resp = gateway_client.post(CTRL_PATH, data={"action": "start"}, follow_redirects=False)
    assert resp.status_code == 303
    assert "/login" in resp.headers.get("location", "")


def test_control_start_calls_endpoint(admin_client, monkeypatch):
    _set_control(start="http://controller.test:8123/start", stop="http://controller.test:8123/stop")
    captured: list[dict] = []

    def fake_post(url, **kwargs):
        captured.append({"url": url, **kwargs})
        return httpx.Response(200)

    monkeypatch.setattr(httpx, "post", fake_post)
    resp = admin_client.post(CTRL_PATH, data={"action": "start"}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/services"
    assert len(captured) == 1
    assert captured[0]["url"] == "http://controller.test:8123/start"
    assert captured[0]["timeout"] == 10.0
    assert captured[0]["follow_redirects"] is False
    assert "Authorization" not in captured[0]["headers"]
    assert "Start command sent" in admin_client.get("/services").text
    assert any("start -> HTTP 200" in d for d in _audit_details())


def test_control_token_encrypted_at_rest_and_sent(admin_client, monkeypatch):
    # Save through the form so the encryption path runs.
    resp = admin_client.post(
        "/services/1/save",
        data={
            "address": "127.0.0.1:9",
            "api_style": "auto",
            "name": "chat",
            "control_start_url": "http://controller.test/start",
            "control_stop_url": "http://controller.test/stop",
            "control_token": "secret123",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    with dbmod.SessionLocal() as db:
        stored = db.get(BackendSource, 1).control_token
    assert stored.startswith("enc:")
    assert "secret123" not in stored

    captured: list[dict] = []

    def fake_post(url, **kwargs):
        captured.append({"url": url, **kwargs})
        return httpx.Response(204)

    monkeypatch.setattr(httpx, "post", fake_post)
    admin_client.post(CTRL_PATH, data={"action": "stop"}, follow_redirects=False)
    assert captured[0]["url"] == "http://controller.test/stop"
    assert captured[0]["headers"]["Authorization"] == "Bearer secret123"


def test_control_error_path_is_audited(admin_client, monkeypatch):
    _set_control(start="http://controller.test/start")

    def fake_post(url, **kwargs):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx, "post", fake_post)
    resp = admin_client.post(CTRL_PATH, data={"action": "start"}, follow_redirects=False)
    assert resp.status_code == 303
    page = admin_client.get("/services")
    assert "ConnectError" in page.text
    assert any("start -> error" in d for d in _audit_details())


def test_control_without_url_does_not_call(admin_client, monkeypatch):
    _set_control()
    calls = []
    monkeypatch.setattr(
        httpx, "post", lambda *a, **k: calls.append(a) or httpx.Response(200)
    )
    resp = admin_client.post(CTRL_PATH, data={"action": "start"}, follow_redirects=False)
    assert resp.status_code == 303
    assert calls == []
    assert "No start endpoint configured" in admin_client.get("/services").text


def test_buttons_only_render_with_urls(admin_client):
    _set_control()
    page = admin_client.get("/services").text
    assert f'action="{CTRL_PATH}"' not in page
    _set_control(start="http://controller.test/start")
    page = admin_client.get("/services").text
    assert f'action="{CTRL_PATH}"' in page
    assert "Start" in page and "Stop" in page
    # Stop button disabled while no stop URL is configured.
    stop_idx = page.index('value="stop"')
    assert "disabled" in page[stop_idx : stop_idx + 400]


def test_save_rejects_non_http_urls(admin_client):
    resp = admin_client.post(
        "/services/1/save",
        data={
            "address": "127.0.0.1:9",
            "api_style": "auto",
            "name": "chat",
            "control_start_url": "ftp://controller.test/start",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "must start with http" in admin_client.get("/services").text
    with dbmod.SessionLocal() as db:
        assert db.get(BackendSource, 1).control_start_url == ""