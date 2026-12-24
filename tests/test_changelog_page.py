"""Public /changelog page: safe Markdown rendering + nav visibility.

The page renders the repo CHANGELOG.md for end users (landing page footer
and post-login sidebar). The converter escapes first, so the assertions
also prove no raw HTML from the markdown can reach the page.
"""

from __future__ import annotations

from app.changelog_render import render_changelog_html


def test_converter_escapes_html():
    out = render_changelog_html("- <script>alert(1)</script>")
    assert "<script>" not in out
    assert "&lt;script&gt;" in out


def test_converter_bold_links_lists_headings():
    md = (
        "# Changelog\n"
        "\n"
        "## [0.5.7] — 2026-12-24\n"
        "\n"
        "### Added\n"
        "\n"
        "- **Opt-in report**: see [the release](https://example.com/r) page.\n"
        "- Unsafe [link](javascript:alert(1)) stays text.\n"
        "\n"
        "Trailing paragraph.\n"
    )
    out = render_changelog_html(md)
    assert "<h1" not in out  # document title dropped, template owns the h1
    assert '<h2 class="changelog-version">' in out
    assert "<h3>Added</h3>" in out
    assert "<ul class=\"changelog-list\">" in out
    assert "<strong>Opt-in report</strong>" in out
    assert '<a href="https://example.com/r">the release</a>' in out
    assert 'href="javascript:' not in out
    assert "Unsafe link stays text." in out
    assert "<p>Trailing paragraph.</p>" in out


def test_changelog_page_public_and_links_present(gateway_client):
    resp = gateway_client.get("/changelog")
    assert resp.status_code == 200
    body = resp.text
    assert "What's new" in body
    assert "0.5.7" in body  # current release is listed
    assert "Opt-in monthly usage report" in body


def test_changelog_linked_from_login_page(gateway_client):
    login = gateway_client.get("/login")
    assert login.status_code == 200
    assert 'href="/changelog"' in login.text