"""Bounded read-only searches for question evidence."""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from . import datadog, diagnostics, investigation

REFERENCE = re.compile(r"\b[A-Z]{2,8}\d{6,16}\b")


def environments(cfg, item):
    aliases = cfg.get("question_environments", {})
    for text in (item["body"], item.get("context", "")):
        matches = [
            tags
            for alias, tags in aliases.items()
            if re.search(r"\b" + re.escape(alias) + r"\b", text, re.I)
        ]
        if matches:
            return list(
                dict.fromkeys(
                    tag
                    for tags in matches
                    for tag in tags
                    if re.fullmatch(r"[a-zA-Z0-9._-]+", tag)
                )
            )[:4]
    return []


def describe(row, reference, clean):
    def field(name):
        return str(investigation.attribute(row, name) or "")

    message = str(row.get("message", ""))
    parts = [str(row["timestamp"])]
    trace = diagnostics.identifier(row)
    if trace:
        parts.append("trace=" + trace)
    status = field("StatusCode") or field("http.status_code")
    if re.fullmatch(r"[1-5]\d\d", status):
        parts.append("HTTP " + status)
    url = field("Url") or field("http.url") or field("RequestPath")
    if not url and (
        match := re.search(r"(?:GET|POST|PUT|PATCH|DELETE) (\S+)", message)
    ):
        url = match[1]
    if url:
        path = urlsplit(url).path
        parts.append(
            "/".join(
                segment
                if re.fullmatch(r"[a-zA-Z_.-]{0,40}|v[\d.]+", segment)
                else "[id]"
                for segment in path.split("/")
            )[:160]
        )
    if reference and (
        match := re.search(
            r"[?&]([\w.]{1,48})=" + reference + r"\b", url + " " + message
        )
    ):
        parts.append("reference sent as " + match[1])
    error = field("exception.message") or field("error.message") or field("error.kind")
    if error:
        error = re.sub(
            r"https?://\S+|\S+@\S+|\b\d{7,}\b|\b(?:\d{1,3}\.){3}\d{1,3}\b",
            "[redacted]",
            error,
        )
        parts.append(" ".join(error.split())[:300])
    return clean(REFERENCE.sub("[reference]", " · ".join(parts)))


def sample(job):
    service, scope, reference, start, end, clean = job
    label = f"Datadog · {service['name']} · {scope} · {start.isoformat()} to {end.isoformat()} · "
    label += (
        "reference lookup" if reference else "service errors (not necessarily related)"
    )
    try:
        raw = datadog.invoke(
            service["datadog_mcp"],
            {
                "query": f"({scope}) "
                + ("*:" + reference if reference else "status:error"),
                "from": start.isoformat(),
                "to": end.isoformat(),
                "limit": 60,
                "max_tokens": 18000,
                "extra_fields": [
                    "Url",
                    "StatusCode",
                    "error.kind",
                    "error.message",
                    "http.url",
                    "http.status_code",
                    "RequestPath",
                    "trace_id",
                    "exception.message",
                ],
                "use_log_patterns": False,
                "telemetry": {
                    "intent": "Investigate a reported service symptom within a bounded time window."
                },
            },
        )
        rows = datadog.parse(raw, page=True)
        details = []
        seen = set()
        for row in rows:
            if not start <= datetime.fromisoformat(str(row["timestamp"])) <= end:
                raise datadog.DatadogError("Unexpected timestamp")
            line = describe(row, reference, clean)
            signature = re.sub(r"^\S+( · trace=\w+)?", "", line)
            if signature not in seen:
                details.append(line)
                seen.add(signature)
        return [
            label
            + f" · sampled {len(rows)} logs, showing up to eight distinct examples",
            *details[:8],
        ]
    except Exception as exc:
        return [label + f" · unavailable ({type(exc).__name__})"]


def investigate(cfg, item, services, clean):
    created = datetime.fromisoformat(item["created"])
    start = created - timedelta(hours=1)
    end = min(datetime.now(UTC), created + timedelta(hours=6))
    tags = environments(cfg, item)
    references = REFERENCE.findall(item["body"]) or REFERENCE.findall(
        item.get("context", "")
    )
    jobs = []
    for service in services:
        scope = service["question_scope"]
        scopes = [f"({scope}) env:{tag}" for tag in tags] or [
            service.get("question_default_scope", service["datadog_query"])
        ]
        for scoped in scopes:
            for ref in ["", *references[:1]]:
                jobs.append((service, scoped, ref, start, end, clean))
    with ThreadPoolExecutor(max_workers=3) as pool:
        return [line for lines in pool.map(sample, jobs) for line in lines]
