"""Collect scoped evidence for a local alert draft."""

import re
import subprocess
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import azure, datadog, diagnostics


def window(item):
    end = datetime.fromisoformat(item["created"]).astimezone(UTC)
    match = re.search(r'last[ _("]+(\d+)([mh])', item["body"], re.I)
    minutes = 60 if "last hour" in item["body"].lower() else 15
    if match:
        minutes = int(match[1]) * (60 if match[2].lower() == "h" else 1)
    return end - timedelta(minutes=max(1, min(minutes, 180))), end


def code(cfg, service):
    paths = {
        Path(p).name.casefold(): Path(p).expanduser() for p in cfg.get("repos", [])
    }
    sources = service.get(
        "sources", [dict(repo=service["name"], terms=[service["name"]])]
    )
    for source in sources:
        name = source["repo"]
        path = paths.get(name.casefold())
        if not path or not path.is_dir():
            yield f"Repository · {name} unavailable"
            continue

        def git(*args, path=path):
            return subprocess.run(
                ["git", "-C", str(path), *args],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=10,
            )

        rev = git("rev-parse", "--verify", "HEAD").stdout.strip()
        if not re.fullmatch("[a-f0-9]{40,64}", rev):
            yield f"Repository · {name} unavailable"
            continue
        for term in source["terms"][:6]:
            result = git(
                "grep",
                "-n",
                "-I",
                "-i",
                "-F",
                "--no-textconv",
                "-m",
                "1",
                "-e",
                term,
                rev,
                "--",
                *source.get(
                    "paths", ["*.py", "*.ts", "*.cs", "*.go", "*.tf", "*.yaml", "*.yml"]
                ),
            )
            for line in result.stdout.splitlines():
                if re.search(
                    r"secret|password|token|key[ :=]|appsettings|\.env|credential|connectionstring",
                    line,
                    re.I,
                ):
                    continue
                _, file, num, text = line.split(":", 3)
                yield f"Repository · {name}@{rev[:8]} · {file}:{num}  {text.strip()[:260]}"
                break
            else:
                yield f"Repository · {name}@{rev[:8]} · no usable match for {term}"


def attribute(row, key):
    return (
        (row.get("attributes") or {}).get("custom." + key)
        or (row.get("custom") or {}).get(key)
        or row.get("custom." + key)
        or row.get(key)
    )


def label(value):
    return (
        str(value)
        if re.fullmatch(r"[a-zA-Z0-9_.-]{1,48}", str(value or ""))
        else "unknown"
    )


def summarize(rows):
    counts = Counter(
        (label(attribute(r, "Client")), label(attribute(r, "StatusCode"))) for r in rows
    )
    return ", ".join(
        f"{n} {client} {status}" for (client, status), n in counts.most_common(6)
    )


def collect(cfg, service, item):
    start, end = window(item)
    evidence = [f"UTC · {start.isoformat()} to {end.isoformat()} · {service['name']}"]

    def read(source, fn):
        try:
            return fn()
        except Exception as exc:
            evidence.append(
                f"{source} · unavailable ({type(exc).__name__}). No conclusion from this source."
            )
            return None

    server = service.get("datadog_mcp")

    def logs(query, fields):
        return datadog.records(server, query, start, end, fields)

    rows = None
    if server and service.get("datadog_query"):
        rows = read(
            "Datadog logs",
            lambda: logs(service["datadog_query"], ["Client", "Method", "StatusCode"]),
        )
    else:
        evidence.append(
            "Datadog · Local alert analysis requires datadog_mcp and datadog_query."
        )
    if rows is not None:
        evidence.append(
            f"Datadog · {service['datadog_query']} · {len(rows)} matches. "
            + summarize(rows)
        )
    available = rows is not None
    trace_logs = list(rows or [])
    bus = service.get("service_bus")
    if bus and re.search(
        r"dead[ -]?letter|\bdlq\b", item["body"].splitlines()[0], re.I
    ):
        evidence.append(f"Service Bus · {bus['topic']} / {bus['subscription']}")
        metrics = read(
            "Datadog metric",
            lambda: datadog.namespace_counts(server, bus, start - (end - start), end),
        )
        failures = read(
            "Datadog processing", lambda: logs(bus["failure_query"], ["messageId"])
        )
        available |= failures is not None
        trace_logs.extend(failures or [])
        ids = Counter()
        if failures is not None:
            ids.update(str(k) for row in failures if (k := attribute(row, "messageId")))
            envs = Counter(label(attribute(row, "env")) for row in failures)
            distribution = ", ".join(
                f"{n} IDs with {count} errors"
                for count, n in Counter(ids.values()).most_common(5)
            )
            evidence.append(
                f"Datadog · {len(failures)} processing errors {dict(envs.most_common(8))}. {len(ids)} unique IDs. {distribution}"
            )
        clients = read(
            "Datadog clients",
            lambda: logs(bus["client_query"], ["Client", "StatusCode"]),
        )
        if clients is not None:
            available = True
            trace_logs.extend(clients)
            evidence.append(
                f"Datadog · {len(clients)} client errors in the same window (aggregate, no ID join). "
                + summarize(clients)
            )
        for target in bus["targets"]:
            name = target["namespace"]
            values = (metrics or {}).get(name)
            if values:
                available = True
                if item.get("comparison"):
                    mid = len(values) // 2
                    before, after = max(values[:mid]), max(values[mid:])
                    evidence.append(
                        f"Datadog · {name} · previous window peak {before}, recovery window peak {after}, change {after - before:+d}."
                    )
                changes = list(dict.fromkeys(values))
                evidence.append(
                    f"Datadog · {name} · DLQ from {(start - (end - start)).isoformat()} through alert · {len(values)} samples, min {min(values)}, max {max(values)}, last {values[-1]}, first distinct values {changes[:6]}"
                )
            else:
                evidence.append(f"Datadog · {name} · metric unavailable")
            detail = read(
                f"Azure · {name}",
                lambda target=target: azure.inspect_queue(
                    bus, target, start, end, set(ids)
                ),
            )
            if detail:
                available = True
                evidence.append(detail)
    if cfg.get("deep_analysis") and server:
        evidence.extend(
            read(
                "Diagnostics",
                lambda: diagnostics.investigate(service, start, end, trace_logs, read),
            )
            or []
        )
    evidence.extend(read("Repository", lambda: list(code(cfg, service))) or [])
    evidence.extend(item.get("comparison", []))
    return available, evidence
