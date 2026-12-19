"""Chart hover tooltips — data-tip markup from app/stats.py + script wiring.

Server-rendered SVG charts carry hover text (bars: full label + value; area:
one invisible zone per data point). charttip.js renders it near the cursor.
"""

from __future__ import annotations

from app.stats import area_chart_svg, bar_chart_svg, daily_traffic_chart_svg


def test_bar_chart_rows_carry_full_label_tip():
    svg = bar_chart_svg([("gpt-4o-mini", 12)], unit="requests")
    assert 'class="chart-row" data-tip="' in svg
    assert 'data-tip="gpt-4o-mini · 12 requests"' in svg


def test_bar_chart_truncates_axis_but_tip_keeps_full_label():
    label = "a" * 40
    svg = bar_chart_svg([(label, 5)])
    # Axis truncates at 26 chars; the tooltip carries the untruncated label.
    assert f'data-tip="{label} · 5 requests"' in svg
    assert f">{label[:26]}<" in svg


def test_bar_chart_empty_has_no_rows():
    svg = bar_chart_svg([])
    assert "chart-empty" in svg
    assert "data-tip" not in svg


def test_area_chart_one_hover_zone_per_point():
    series = [{"label": "", "total": n} for n in (0, 2, 5)]
    svg = area_chart_svg(series)
    assert svg.count('class="chart-hover-zone"') == 3
    assert 'data-tip="2 requests"' in svg
    assert 'data-tip="5 requests"' in svg


def test_area_chart_default_tip_includes_label_when_present():
    svg = area_chart_svg([{"label": "14:05", "total": 7}])
    assert 'data-tip="14:05 · 7 requests"' in svg


def test_area_chart_custom_tips_override_default():
    series = [{"label": "x", "total": 1}, {"label": "y", "total": 2}]
    svg = area_chart_svg(series, tips=["Alpha · 1", "Beta · 2"])
    assert 'data-tip="Alpha · 1"' in svg
    assert 'data-tip="Beta · 2"' in svg
    assert "1 requests" not in svg


def test_daily_chart_tips_match_exact_counts_breakdown():
    series = [{"label": "Dec 18", "ok": 3, "deny": 1, "rate_limit": 1, "total": 5}]
    svg = daily_traffic_chart_svg(series)
    assert 'data-tip="Dec 18 · 5 requests (3 ok · 1 deny · 1 429)"' in svg


def test_daily_chart_tip_escapes_special_chars():
    series = [{"label": 'A"<&', "ok": 1, "deny": 0, "rate_limit": 0, "total": 1}]
    svg = daily_traffic_chart_svg(series)
    assert 'data-tip="A&quot;&lt;&amp; · 1 requests' in svg


def test_dashboard_page_loads_charttip_script(admin_client):
    resp = admin_client.get("/")
    assert resp.status_code == 200
    assert "/static/charttip.js" in resp.text