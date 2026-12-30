import argparse
import hashlib
import os
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Thread

from dotenv import dotenv_values
from waitress import serve

from .app import Inbox, create_app
from .chrome import Chrome, prepare
from .codex import check_login
from .graph import Graph


def samples(inbox):
    for i, (author, channel, body, draft, evidence) in enumerate(
        [
            (
                "Maya Chen",
                "Engineering",
                "Do we retry failed webhook deliveries? A customer saw a 503 earlier and wants to know if they need to resend.",
                "Yes, we retry 5xx responses up to three times. They don’t need to resend unless all three retries fail.",
                [
                    "gateway/webhooks.py:48  if 500 <= response.status_code < 600:",
                    "gateway/webhooks.py:49      retry(max_retries=3)",
                ],
            ),
            (
                "Leo Cruz",
                "Direct chat",
                "Can you check why the export timed out?",
                "Could you share the export ID and when it timed out? I can use those to check the logs.",
                [],
            ),
            (
                "Sam Kim",
                "Platform",
                "Where do we configure the cache TTL?",
                "Set CACHE_TTL_SECONDS in the service environment. It defaults to 300 seconds.",
                ["api/settings.py:12  ttl = int(getenv('CACHE_TTL_SECONDS', 300))"],
            ),
            (
                "Monitor",
                "Alerts",
                "Checkout latency above 2 seconds",
                "",
                ["No matching request ID in the available logs."],
            ),
        ]
    ):
        inbox.add(
            dict(
                source=str(i),
                version="1",
                kind="question" if draft else "alert",
                author=author,
                channel=channel,
                body=body,
                url="",
                created=(datetime.now(UTC) - timedelta(minutes=5 + i * 14)).isoformat(),
            ),
            "review" if draft else "held",
            draft,
            "" if draft else "Cause unconfirmed. No reply sent.",
            evidence,
        )


def load_credentials(cfg, *, graph=False):
    """Keep optional .env credentials out of sessions that do not use them."""
    names = set()
    if cfg.get("provider", "openai") == "openai":
        names.add("OPENAI_API_KEY")
    if graph:
        names.add("MS_CLIENT_ID")
    for service in cfg.get("services", []):
        if "datadog_query" in service and "datadog_mcp" not in service:
            names.update(("DD_API_KEY", "DD_APP_KEY"))
        if "app_id" in service:
            names.add("APPINSIGHTS_TOKEN")
    missing = names.difference(os.environ)
    if missing:
        values = dotenv_values(".env")
        for name in missing:
            if values.get(name):
                os.environ[name] = values[name]


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--chrome", action="store_true")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--reanalyze", type=int, nargs="+", metavar="ID")
    args = parser.parse_args()
    if args.reanalyze and not args.chrome:
        parser.error("--reanalyze requires --chrome")
    os.umask(0o077)
    Path(".local").mkdir(exist_ok=True)
    if args.chrome or args.live:
        cfg = tomllib.loads(Path(".local/config.toml").read_text())
        if args.live and cfg.get("approval_only"):
            parser.error(
                "approval_only requires --chrome. For Graph, disable approval_only and use draft_only to prevent delivery."
            )
        if args.live and not cfg.get("tenant"):
            parser.error("Set tenant in .local/config.toml for Graph")
        load_credentials(cfg, graph=args.live)
        provider = cfg.get("provider", "openai")
        if provider == "codex":
            check_login()
        elif provider != "openai":
            parser.error("Choose provider codex or openai")
        manual = provider == "openai" and not os.getenv("OPENAI_API_KEY")
        if provider == "openai" and not manual and not cfg.get("model"):
            parser.error("Set model in .local/config.toml for the Responses API")
    if args.chrome:
        profile = cfg.get("chrome_profile", "")
        if not profile.strip() or profile == "Your Teams display name":
            parser.error("Set chrome_profile in .local/config.toml")
        account = hashlib.sha256(
            (cfg.get("tenant", "") + "/" + profile).encode()
        ).hexdigest()[:20]
        path = f".local/chrome-{account}.sqlite"
        if args.reanalyze:
            inbox = Inbox(path, cfg)
            for key in args.reanalyze:
                count = inbox.reanalyze(key)
                print(
                    f"Item {key}: analysis complete with {count} evidence entries",
                    flush=True,
                )
            return
        bridge = Chrome(cfg, prepare(args.port, profile, cfg))
        bridge.manual = manual
        inbox = Inbox(path, cfg, bridge)
    elif args.live:
        if manual or not os.getenv("MS_CLIENT_ID"):
            parser.error("Set MS_CLIENT_ID and configure an analysis provider")
        graph = Graph(cfg)
        inbox = Inbox(f".local/{graph.me}.sqlite", cfg, graph)
        Thread(target=inbox.sync, daemon=True).start()
    else:
        inbox = Inbox(".local/demo.sqlite", {})
        samples(inbox)
    print(f"Visit http://127.0.0.1:{args.port}", flush=True)
    app = create_app(inbox)
    if args.chrome:
        bridge.attach(app, inbox)
    serve(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
