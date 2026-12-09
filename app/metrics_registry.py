"""In-process Prometheus text metrics for GET /metrics.

Callers: app/main.py GET /metrics; app/auth/check.py log_usage via record_request.
No existing metrics module (grep empty). In-memory counters only — no DB schema.
User: "jo kannst du alles implementieren?"
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict

_lock = threading.Lock()
_started = time.time()

_counters: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
_hist_sum: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
_hist_count: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))


def _lab(labels: dict[str, str] | None) -> str:
    if not labels:
        return ""
    parts = [f'{k}="{str(v).replace(chr(34), "")}"' for k, v in sorted(labels.items())]
    return ",".join(parts)


def inc(name: str, amount: float = 1.0, **labels: str) -> None:
    key = _lab(labels)
    with _lock:
        _counters[name][key] += amount


def observe(name: str, value: float, **labels: str) -> None:
    key = _lab(labels)
    with _lock:
        _hist_sum[name][key] += float(value)
        _hist_count[name][key] += 1.0


def record_request(
    *,
    result: str,
    status: int,
    service: str = "",
    duration_ms: float | None = None,
    tokens_in: int | None = None,
    tokens_out: int | None = None,
) -> None:
    r = (result or "unknown")[:32]
    svc = (service or "unknown")[:64]
    inc("onprem_requests_total", result=r, service=svc, status=str(int(status)))
    if duration_ms is not None and duration_ms >= 0:
        observe("onprem_request_duration_ms", float(duration_ms), service=svc, result=r)
    if tokens_in:
        inc("onprem_tokens_total", float(tokens_in), direction="in", service=svc)
    if tokens_out:
        inc("onprem_tokens_total", float(tokens_out), direction="out", service=svc)


def render_prometheus() -> str:
    lines: list[str] = [
        "# HELP onprem_up Gateway process is up",
        "# TYPE onprem_up gauge",
        "onprem_up 1",
        "# HELP onprem_process_uptime_seconds Process uptime",
        "# TYPE onprem_process_uptime_seconds gauge",
        f"onprem_process_uptime_seconds {time.time() - _started:.3f}",
    ]
    with _lock:
        counters = {n: dict(v) for n, v in _counters.items()}
        hsum = {n: dict(v) for n, v in _hist_sum.items()}
        hcnt = {n: dict(v) for n, v in _hist_count.items()}

    for name, series in sorted(counters.items()):
        lines.append(f"# HELP {name} counter")
        lines.append(f"# TYPE {name} counter")
        for lab, val in sorted(series.items()):
            if lab:
                lines.append(f"{name}{{{lab}}} {val}")
            else:
                lines.append(f"{name} {val}")

    for name, series in sorted(hsum.items()):
        lines.append(f"# HELP {name} histogram-like sum/count")
        lines.append(f"# TYPE {name} summary")
        for lab, s in sorted(series.items()):
            c = hcnt.get(name, {}).get(lab, 0.0)
            suffix = f"{{{lab}}}" if lab else ""
            lines.append(f"{name}_sum{suffix} {s}")
            lines.append(f"{name}_count{suffix} {c}")

    lines.append("")
    return "\n".join(lines)


def reset_for_tests() -> None:
    with _lock:
        _counters.clear()
        _hist_sum.clear()
        _hist_count.clear()
