"""Playwright UI smoke — Backup, Help, Key snippets, Alerts.

Requires E2E=1 + ``playwright install chromium``.
Uses tests/e2e_helpers.py. No prior e2e test file (TestClient UI is test_ui_flows).
User: "bau smoke"
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.constants import BOOTSTRAP_PASSWORD, BOOTSTRAP_USER
from tests.e2e_helpers import (
    free_port,
    screenshot_dir,
    seed_smoke_world,
    start_uvicorn,
    wait_http_ok,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        os.environ.get("E2E") != "1",
        reason="Set E2E=1 to run Playwright UI smoke (playwright install chromium)",
    ),
]


@pytest.fixture()
def smoke_base_url(data_dir: Path) -> str:
    pytest.importorskip("playwright.sync_api")

    from app.config import get_settings
    from app.main import create_app

    get_settings.cache_clear()
    app = create_app()
    seed_smoke_world()

    host = "127.0.0.1"
    port = free_port()
    server, _thread = start_uvicorn(app, host, port)
    base = f"http://{host}:{port}"
    wait_http_ok(f"{base}/healthz")
    try:
        yield base
    finally:
        server.should_exit = True
        get_settings.cache_clear()


@pytest.fixture()
def browser_page(smoke_base_url: str):
    from playwright.sync_api import sync_playwright

    # Nix may set PLAYWRIGHT_BROWSERS_PATH to a store that lacks this build.
    nix_browsers = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")
    if nix_browsers.startswith("/nix"):
        os.environ.pop("PLAYWRIGHT_BROWSERS_PATH", None)

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Chromium not installed (playwright install chromium): {exc}")
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        page.set_default_timeout(15_000)
        yield page, smoke_base_url
        context.close()
        browser.close()


def _shot(page, name: str) -> None:
    if os.environ.get("E2E_SCREENSHOTS", "1") == "0":
        return
    page.screenshot(path=str(screenshot_dir() / f"{name}.png"), full_page=True)


def _login(page, base: str) -> None:
    page.goto(f"{base}/login")
    page.fill("#username", BOOTSTRAP_USER)
    page.fill("#password", BOOTSTRAP_PASSWORD)
    page.click('button[type="submit"], input[type="submit"]')
    page.wait_for_url(lambda url: "/login" not in url)


def test_smoke_backup_help_alerts_and_key_snippets(browser_page):
    page, base = browser_page
    _login(page, base)
    _shot(page, "01-after-login")

    page.goto(f"{base}/settings/backup")
    page.wait_for_selector("h1")
    assert "Backup" in page.locator("h1").inner_text()
    assert page.locator('a[href="/settings/backup/export.json"]').count() == 1
    assert page.locator('form[action="/settings/backup/import"]').count() == 1
    assert page.locator("#backup-file").count() == 1
    _shot(page, "02-backup")

    page.goto(f"{base}/help")
    page.wait_for_selector("h1")
    assert "Getting started" in page.locator("h1").inner_text()
    assert page.get_by_text("auto", exact=False).count() >= 1
    assert page.get_by_text("Base URL").count() >= 1
    _shot(page, "03-help")

    page.goto(f"{base}/alerts")
    page.wait_for_selector("h1")
    assert page.locator('input[name="alert_on_thermal"]').count() == 1
    assert page.locator('input[name="alert_on_source_down"]').count() == 1
    assert page.locator('input[name="alert_on_admission"]').count() == 1
    _shot(page, "04-alerts")

    page.goto(f"{base}/keys/new")
    page.wait_for_selector("#key-label")
    page.fill("#key-label", "e2e-smoke-key")
    # Do not use **/keys** — that also matches /keys/new before navigation.
    with page.expect_navigation(wait_until="domcontentloaded"):
        page.locator('form.wizard-form input[type="submit"]').click()
    page.wait_for_selector("text=Copy this key now")
    assert page.get_by_text("Copy this key now").count() >= 1
    details = page.locator("details")
    assert details.count() >= 1
    details.first.click()
    body = page.content()
    assert "curl" in body.lower() or "Client snippets" in body
    _shot(page, "05-key-flash")
