"""Run one isolated read-only Atlassian MCP profile per session."""

import json
import re
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Timer

from .codex import environment
from .codex import rpc as send_rpc


def rpc(process, number, method, params):
    return send_rpc(process, number, method, params, jsonrpc=True)


PROFILES = {
    "jira": ("jira_search", "jira_get_issue"),
    "confluence": ("confluence_search", "confluence_get_page"),
}


def connector_env(server, profile):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", server):
        raise ValueError("Invalid Atlassian connector")
    # Keep connection details in Codex. Never put credentials on the command line.
    names = subprocess.run(
        ["codex", "mcp", "list", "--json"],
        env=environment(),
        capture_output=True,
        timeout=15,
        check=True,
    )
    entries = json.loads(names.stdout)
    entry = next(e for e in entries if e["name"] == server and e["enabled"])
    transport = entry["transport"]
    if (
        transport["type"] != "stdio"
        or transport["command"] != "uvx"
        or transport["args"] != ["mcp-atlassian"]
    ):
        raise ValueError("Expected a configured uvx mcp-atlassian connector")
    env = environment()
    env.update(
        {
            k: v
            for k, v in transport["env"].items()
            if k.startswith(profile.upper() + "_")
        }
    )
    env.update(READ_ONLY_MODE="true", ENABLED_TOOLS=",".join(PROFILES[profile]))
    return env


def connect(process, profile):
    rpc(
        process,
        1,
        "initialize",
        {
            "clientInfo": {"name": "relay", "version": "0.1.0"},
            "capabilities": {},
            "protocolVersion": "2025-03-26",
        },
    )
    print(
        '{"jsonrpc":"2.0","method":"notifications/initialized"}',
        file=process.stdin,
        flush=True,
    )
    status = rpc(process, 2, "tools/list", {})
    if status.get("nextCursor") or {t["name"] for t in status["tools"]} != set(
        PROFILES[profile]
    ):
        raise RuntimeError("Unexpected Atlassian tools")


def read(process, profile, number, tool, **arguments):
    if tool not in PROFILES[profile]:
        raise ValueError("Unsupported Atlassian tool")
    result = rpc(process, number, "tools/call", dict(name=tool, arguments=arguments))
    if result.get("isError"):
        raise RuntimeError("Atlassian lookup failed")
    return json.loads(result["content"][0]["text"])


@contextmanager
def session(server, profile):
    uvx = shutil.which("uvx") or str(Path.home() / ".local/bin/uvx")
    with (
        TemporaryDirectory(prefix="relay-atlassian-") as cwd,
        subprocess.Popen(
            [uvx, "--offline", "mcp-atlassian"],
            cwd=cwd,
            env=connector_env(server, profile),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        ) as process,
    ):
        timer = Timer(90, process.kill)
        timer.start()
        try:
            connect(process, profile)
            yield process
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()
