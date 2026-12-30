"""Read indexed logs via the OAuth connector registered in Codex."""

import csv
import json
import re
import subprocess
from datetime import datetime
from tempfile import TemporaryDirectory
from threading import Timer
from urllib.parse import urlsplit

import yaml

from .codex import CodexError, environment, rpc

TOOL = "search_datadog_logs"
METRIC = "get_datadog_metric"
TRACE = "get_datadog_trace"
SPANS = "search_datadog_spans"
EVENTS = "search_datadog_events"
READ_TOOLS = (TOOL, METRIC, TRACE, SPANS, EVENTS)


class DatadogError(RuntimeError):
    """Keep MCP diagnostics and raw logs out of the web response."""


def command(server, tool=TOOL):
    if tool not in READ_TOOLS:
        raise DatadogError("Unsupported tool")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", server):
        raise DatadogError("Invalid MCP name")
    listed = subprocess.run(
        ["codex", "mcp", "list", "--json"],
        env=environment(),
        capture_output=True,
        timeout=20,
        check=False,
    )
    if listed.returncode:
        raise DatadogError("MCP configuration unavailable")
    entries = []
    found = False
    for entry in json.loads(listed.stdout):
        name = entry["name"]
        transport = entry["transport"]
        if name == server:
            url = transport.get("url", "")
            parts = urlsplit(url)
            if (
                not entry["enabled"]
                or entry["auth_status"] != "o_auth"
                or parts.scheme != "https"
                or not re.fullmatch(
                    r"mcp\.(?:(?:us3|us5|ap1|ap2|uk1)\.)?datadoghq\.(com|eu)",
                    parts.netloc,
                )
                or parts.path != "/v1/mcp"
                or parts.query
                or parts.fragment
            ):
                raise DatadogError("Expected an enabled Datadog OAuth connector")
            value = "{url=" + json.dumps(url) + ',enabled_tools=["' + tool + '"]}'
            found = True
        elif transport["type"] == "stdio":
            value = '{enabled=false,command="disabled"}'
        else:
            value = '{enabled=false,url="https://disabled.invalid"}'
        entries.append(json.dumps(name) + "=" + value)
    if not found:
        raise DatadogError("Connector not found")
    return [
        "codex",
        "app-server",
        "--disable",
        "apps",
        "--disable",
        "plugins",
        "--disable",
        "hooks",
        "-c",
        "mcp_servers={" + ",".join(entries) + "}",
    ]


def call(process, number, method, params):
    try:
        return rpc(process, number, method, params)
    except CodexError as exc:
        raise DatadogError(method) from exc


def search(process, server, arguments, tool=TOOL):
    if tool not in READ_TOOLS:
        raise DatadogError("Unsupported tool")
    call(
        process,
        1,
        "initialize",
        {
            "clientInfo": {"name": "relay", "version": "0.1.0"},
            "capabilities": {"experimentalApi": True},
        },
    )
    print('{"method":"initialized"}', file=process.stdin, flush=True)
    status = call(process, 2, "mcpServerStatus/list", {})
    tools = [
        (entry["name"], tool) for entry in status["data"] for tool in entry["tools"]
    ]
    if status.get("nextCursor") or tools != [(server, tool)]:
        raise DatadogError("Unexpected MCP tool set")
    # Start an ephemeral thread for the MCP transport only. No model turn is started.
    thread = call(
        process, 3, "thread/start", {"permissions": ":read-only", "ephemeral": True}
    )
    result = call(
        process,
        4,
        "mcpServer/tool/call",
        dict(
            threadId=thread["thread"]["id"],
            server=server,
            tool=tool,
            arguments=arguments,
        ),
    )
    if tool == METRIC:
        # The connector may also return a chart alongside the data.
        result["content"] = [
            part for part in result["content"] if "<JSON_DATA>" in part.get("text", "")
        ]
    if result.get("isError") or len(result["content"]) != 1:
        raise DatadogError("Search failed")
    return result["content"][0]["text"]


def parse(raw, *, page=False):
    count = re.search(r"<displayed_items>(\d+)</displayed_items>", raw)
    total = re.search(r"<count>(\d+)</count>", raw)
    if not count or not total or (not page and count[1] != total[1]):
        raise DatadogError("Incomplete search results")
    if int(count[1]) == 0:
        return []
    match = re.search(r"<(TSV|YAML)_DATA>\s*(.*?)\s*</\1_DATA>", raw, re.S)
    if not match:
        raise DatadogError("Missing log records")
    if match[1] == "TSV":
        rows = list(csv.DictReader(match[2].splitlines(), delimiter="\t"))
    else:
        rows = yaml.safe_load(match[2])
    if not isinstance(rows, list) or len(rows) != int(count[1]):
        raise DatadogError("Incomplete log records")
    return rows


def fetch(server, query, bounds):
    args = {
        "query": query,
        "from": bounds[0],
        "to": bounds[1],
        "limit": 100,
        "max_tokens": 12000,
        "extra_fields": ["Client", "Method", "StatusCode"],
        "use_log_patterns": False,
        "telemetry": {"intent": "Check service errors for a bounded incident window."},
    }
    rows = parse(invoke(server, args))
    result = []
    for row in rows:
        stamp = datetime.fromisoformat(str(row["timestamp"]))
        if (
            not datetime.fromisoformat(bounds[0])
            <= stamp
            <= datetime.fromisoformat(bounds[1])
        ):
            raise DatadogError("Unexpected timestamp")
        fields = {**row, **(row.get("attributes") or {}), **(row.get("custom") or {})}
        extras = " ".join(
            f"{key}={value}"
            for key, value in fields.items()
            if key.split(".")[-1] in args["extra_fields"]
            and re.fullmatch(r"[\w.:-]{1,80}", str(value))
        )
        result.append(
            f"Datadog {stamp.isoformat()} {extras} {str(row['message'])[:600]}"
        )
    return result


def invoke(server, args, tool=TOOL):
    with (
        TemporaryDirectory(prefix="relay-logs-") as cwd,
        subprocess.Popen(
            command(server, tool),
            cwd=cwd,
            env=environment(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        ) as process,
    ):
        timer = Timer(60, process.kill)
        timer.start()
        try:
            return search(process, server, args, tool)
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()


def records(server, query, start, end, fields):
    """Bounded pagination. Never present a partial result as a complete count."""
    rows = []
    total = None
    for _ in range(20):
        args = {
            "query": query,
            "from": start.isoformat(),
            "to": end.isoformat(),
            "limit": 100,
            "start_at": len(rows),
            "max_tokens": 18000,
            "extra_fields": fields,
            "use_log_patterns": False,
            "telemetry": {"intent": "Review log counts for a local alert draft."},
        }
        raw = invoke(server, args)
        batch = parse(raw, page=True)
        count = int(re.search(r"<count>(\d+)</count>", raw)[1])
        if total is not None and count != total:
            raise DatadogError("Unstable count")
        total = count
        for row in batch:
            stamp = datetime.fromisoformat(str(row["timestamp"]))
            if not start.replace(microsecond=0) <= stamp <= end:
                raise DatadogError("Out of range")
        rows.extend(batch)
        if len(rows) == total:
            return rows
        if not batch or total > 2000:
            break
    raise DatadogError("Incomplete log window")


def namespace_counts(server, bus, start, end):
    query = (
        "max:azure.servicebus_namespaces.count_of_dead_lettered_messages_in_a_topic_subscription"
        + "{name:"
        + bus["subscription"]
        + ",topic:"
        + bus["topic"]
        + "} by {namespace}"
    )
    raw = invoke(
        server,
        {
            "queries": [query],
            "from": start.isoformat(),
            "to": end.isoformat(),
            "interval": 60000,
            "raw_data": True,
            "max_tokens": 18000,
            "telemetry": {
                "intent": "Compare Service Bus dead-letter counts across namespaces."
            },
        },
        METRIC,
    )
    data = json.loads(raw.split("<JSON_DATA>")[1].split("</JSON_DATA>")[0])
    out = {}
    for row in data:
        if not row["scope"].startswith("namespace:"):
            continue
        name = row["scope"].split(":", 1)[1]
        values = [float(v) for v in row["values"].split(",")]
        if (
            not values
            or name in out
            or len(values) != row["point_count"]
            or len(values) != int((end - start).total_seconds() // 60)
            or not 0
            <= (datetime.fromisoformat(row["start_time"]) - start).total_seconds()
            <= 60
            or any(not v.is_integer() or v < 0 for v in values)
        ):
            raise DatadogError("Incomplete metric")
        out[name] = [int(v) for v in values]
    return out
