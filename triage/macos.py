"""Per-user macOS startup and privacy-preserving desktop notifications."""

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from tempfile import NamedTemporaryFile

LABEL = "local.relay.triage"
AGENT = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
MESSAGES = {
    "question": "A new question draft is ready for review.",
    "alert": "A new alert draft is ready for review.",
    "test": "Desktop notifications are ready.",
}


def notify(kind):
    # Only fixed strings are passed to AppleScript. Never show private content.
    if sys.platform != "darwin" or kind not in MESSAGES:
        return False
    try:
        result = subprocess.run(
            [
                "/usr/bin/osascript",
                "-e",
                f'display notification "{MESSAGES[kind]}" with title "auto triage"',
            ],
            capture_output=True,
            timeout=5,
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def agent_config(root, port):
    paths = [
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ]
    # The offline Atlassian connector needs the same uvx cache as the installer.
    for tool in ("codex", "az", "uvx"):
        executable = shutil.which(tool)
        if executable and os.path.isabs(executable):
            paths.insert(0, str(Path(executable).parent))
    return {
        "Label": LABEL,
        "ProgramArguments": [
            str(root / ".venv/bin/python"),
            "-m",
            "triage",
            "--chrome",
            "--port",
            str(port),
        ],
        "WorkingDirectory": str(root),
        "EnvironmentVariables": {"PATH": os.pathsep.join(dict.fromkeys(paths))},
        "Umask": 0o077,
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 30,
        "ProcessType": "Background",
        "StandardOutPath": str(root / ".local/relay.log"),
        "StandardErrorPath": str(root / ".local/relay-error.log"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("install", "uninstall", "status", "test-notification")
    )
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("This command requires macOS.")
    if args.action == "test-notification":
        if not notify("test"):
            parser.error("Could not request a notification.")
        print("Notification submitted to macOS.")
        return
    root = Path(__file__).resolve().parents[1]
    domain = f"gui/{os.getuid()}"
    service = f"{domain}/{LABEL}"
    if args.action == "status":
        subprocess.run(["/bin/launchctl", "print", service], check=True)
        return
    if AGENT.exists():
        previous = plistlib.loads(AGENT.read_bytes())
        if previous.get("Label") != LABEL or previous.get("WorkingDirectory") != str(
            root
        ):
            parser.error("A different installation owns this agent.")
    if args.action == "install":
        if not 1024 <= args.port <= 65535:
            parser.error("Choose a port between 1024 and 65535.")
        if not (root / ".venv/bin/python").is_file():
            parser.error("Run uv sync --locked first.")
        cfg = tomllib.loads((root / ".local/config.toml").read_text())
        if not cfg.get("chrome_profile") or not (
            cfg.get("draft_only") is True or cfg.get("approval_only") is True
        ):
            parser.error(
                "Set chrome_profile and enable draft_only or approval_only first."
            )
        AGENT.parent.mkdir(parents=True, exist_ok=True)
        os.umask(0o077)
        for name in ("relay.log", "relay-error.log"):
            log = root / ".local" / name
            if log.is_symlink():
                parser.error("Expected a regular log file.")
            log.touch(mode=0o600, exist_ok=True)
            log.chmod(0o600)
        with NamedTemporaryFile(dir=AGENT.parent, delete=False) as tmp:
            plistlib.dump(agent_config(root, args.port), tmp)
        Path(tmp.name).replace(AGENT)
    loaded = subprocess.run(
        ["/bin/launchctl", "print", service], capture_output=True, check=False
    )
    if loaded.returncode == 0:
        subprocess.run(["/bin/launchctl", "bootout", service], check=True)
    if args.action == "uninstall":
        AGENT.unlink(missing_ok=True)
        print("auto triage login agent removed.")
        return
    subprocess.run(["/bin/launchctl", "bootstrap", domain, str(AGENT)], check=True)
    print(f"auto triage login agent installed on port {args.port}.")


if __name__ == "__main__":
    main()
