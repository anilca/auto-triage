"""Bounded read-only correlation of indexed spans, traces and cluster events."""

import json
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import yaml

from . import datadog as dd


def token(value):
    return (
        str(value)
        if re.fullmatch(r"[a-zA-Z0-9._:-]{1,100}", str(value or ""))
        else "unknown"
    )


def request(server, tool, **args):
    return dd.invoke(
        server,
        dict(
            max_tokens=26000,
            telemetry={
                "intent": "Review service failures for a local alert investigation."
            },
            **args,
        ),
        tool,
    )


def table(raw, fmt):
    data = re.search(f"<{fmt}_DATA>(.*?)</{fmt}_DATA>", raw, re.S)
    count = re.search(r"<count>(\d+)</count>", raw)
    if count and count[1] == "0":
        return [], 0
    if not data:
        raise dd.DatadogError("Missing table")
    rows = (json.loads if fmt == "JSON" else yaml.safe_load)(data[1])
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise dd.DatadogError("Malformed table")
    return rows, int(count[1]) if count else None


def identifier(row):
    key = str(row.get("trace_id", ""))
    return key if re.fullmatch("[0-9a-fA-F]{1,32}", key) and int(key, 16) else None


def breakdown(counts, limit):
    return (
        ", ".join(
            f"{n} × {' / '.join(parts)}" for parts, n in counts.most_common(limit)
        )
        or "none"
    )


def spans(server, query, bounds):
    raw = request(server, dd.SPANS, query=query, limit=40, **bounds)
    rows, total = table(raw, "YAML")
    counts = Counter(
        (token(r.get("env")), token((r.get("error") or {}).get("type"))) for r in rows
    )
    return (
        rows,
        f"APM · {query} · {total if total is not None else 'unknown'} indexed spans. Sample of {len(rows)} by environment and error: {breakdown(counts, 6)}",
    )


def events(server, query, bounds):
    rows, total = table(
        request(server, dd.EVENTS, query=query, use_event_patterns=False, **bounds),
        "JSON",
    )
    changes = []
    for row in rows:
        title = row.get("title", "")
        match = re.search(
            r"^Pod ([\w./-]+): (Killing|Unhealthy|Evicted|BackOff|Failed|Started|Preempting)\b",
            title,
        )
        if match:
            changes.append(
                f"{datetime.fromisoformat(row['timestamp']):%H:%M:%S} {match[2]} {match[1][:120]}"
            )
    deployments = sum(
        "kubernetes deployment updated" in r.get("title", "").lower() for r in rows
    )
    return (
        f"Kubernetes · {query} · reviewed {len(rows)} of {total if total is not None else 'unknown'} events. Deployment updates {deployments}. Pod lifecycle events (UTC): "
        + (", ".join(changes[:10]) or "none identified in sample")
    )


def replicas(server, scope, bounds):
    raw = request(
        server,
        dd.METRIC,
        queries=["max:kubernetes_state.hpa.desired_replicas{" + scope + "}"],
        interval=30000,
        raw_data=True,
        **bounds,
    )
    rows, _ = table(raw, "JSON")
    if len(rows) != 1:
        raise dd.DatadogError("Expected one HPA series")
    row = rows[0]
    start = datetime.fromisoformat(row["start_time"])
    changes = []
    values = row["values"].split(",")
    if len(values) != row["point_count"] or any(not v for v in values):
        raise dd.DatadogError("Missing HPA samples")
    for i, v in enumerate(values):
        if not i or values[i - 1] != v:
            changes.append(f"{start + timedelta(seconds=i * 30):%H:%M:%S}={float(v):g}")
    return (
        f"Kubernetes · {scope} · HPA desired replicas (30s buckets, UTC): "
        + ", ".join(changes[:20])
    )


def trace(server, key, start, end):
    raw = request(server, dd.TRACE, trace_id=key, only_service_entry_spans=False)
    rows, _ = table(raw, "YAML")
    failures = []
    for r in rows:
        meta = r.get("meta") or {}
        status = str(meta.get("http.status_code", ""))
        if not (status.startswith(("4", "5")) or meta.get("error.type")):
            continue
        stamp = datetime.fromisoformat(r["end_time"])
        if not start <= stamp <= end:
            continue
        identity = (
            token(r.get("service")),
            token(r.get("name")),
            token(status or meta.get("error.type")),
            token(meta.get("http.host")),
        )
        failures.append(
            (identity, datetime.fromisoformat(r["start_time"]), float(r["duration_ms"]))
        )
    return failures


def investigate(service, start, end, logs, read):
    server = service["datadog_mcp"]
    bounds = {"from": start.isoformat(), "to": end.isoformat()}
    lines = []
    sample = read(
        "APM spans",
        lambda: spans(
            server, service.get("span_query", service["datadog_query"]), bounds
        ),
    )
    indexed = []
    if sample:
        indexed, summary = sample
        lines.append(summary)
    keys = list(dict.fromkeys(filter(None, map(identifier, logs))))
    origin = "logs"
    if not keys:
        keys = list(dict.fromkeys(filter(None, map(identifier, indexed))))
        origin = "indexed span sample, no direct log ID join"
    chosen = keys[:12] if origin == "logs" else keys[:4]
    groups = defaultdict(list)

    def inspect(key):
        return read("APM trace", lambda: trace(server, key, start, end))

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(inspect, chosen))
    lines.append(
        f"APM · Read {sum(r is not None for r in results)} of {len(keys)} distinct trace IDs from {origin}. Counts below cover visible error spans only."
    )
    for result in results:
        for identity, stamp, duration in result or []:
            groups[identity].append((stamp, duration))
    for (svc, op, status, host), values in sorted(
        groups.items(), key=lambda g: (not g[0][2].startswith("5"), -len(g[1]))
    )[:12]:
        times, durations = zip(*values, strict=True)
        target = f" to {host}" if host != "unknown" else ""
        lines.append(
            f"APM · {svc} {op}{target} · {len(values)} × {status}, {min(durations):.2f}–{max(durations):.2f} ms, started {min(times):%H:%M:%S}–{max(times):%H:%M:%S} UTC"
        )
    if service.get("gateway_query") and chosen and origin == "logs":
        query = service["gateway_query"] + " trace_id:(" + " OR ".join(chosen) + ")"
        gateway = read(
            "Gateway logs",
            lambda: dd.records(
                server,
                query,
                start,
                end,
                ["ServiceAddr", "DownstreamStatus", "ServiceName"],
            ),
        )
        if gateway is not None:
            counts = Counter()
            for row in gateway:
                attrs = row.get("attributes") or {}
                if identifier(row) in chosen:
                    counts[
                        tuple(
                            token(str(attrs.get("custom." + key, "")).split("@", 1)[0])
                            for key in (
                                "ServiceName",
                                "ServiceAddr",
                                "DownstreamStatus",
                            )
                        )
                    ] += 1
            lines.append(
                f"Gateway · Access logs sharing selected trace IDs by route, backend and response: {breakdown(counts, 8)}"
            )
    for query in service.get("event_queries", [service["name"]])[:4]:
        detail = read(
            "Kubernetes events", lambda query=query: events(server, query, bounds)
        )
        if detail:
            lines.append(detail)
    if scope := service.get("replica_scope"):
        summary = read("HPA metric", lambda: replicas(server, scope, bounds))
        if summary:
            lines.append(summary)
    site = service.get("trace_site")
    if site and re.fullmatch(
        r"(?:(?:us3|us5|ap1|ap2|uk1)\.)?datadoghq\.(com|eu)", site
    ):
        for key, result in zip(chosen, results, strict=True):
            if result:
                lines.append(f"https://app.{site}/apm/trace/{key}")
    return lines
