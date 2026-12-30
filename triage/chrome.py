"""Loopback transport for the Teams Web extension."""

import hashlib
import json
import re
import secrets
import shutil
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from queue import Full, Queue
from threading import Event, Lock, Thread
from urllib.parse import unquote

from flask import abort, request

from .analysis import clean, local_analysis
from .graph import segment
from .recovery import is_recovered


def conversation_context(row, direct):
    sections = []
    for field, title, limit in (
        ("earlier", "Earlier messages", 10 if direct else 15),
        ("quoted", "Quoted or forwarded message", 1),
        ("later", "Later messages from others", 6),
    ):
        quoted = field == "quoted"
        values = [row.get(field, "")] if quoted else row.get(field, [])
        if not isinstance(values, list) or len(values) > limit:
            raise ValueError("Invalid conversation window")
        for value in values:
            if not isinstance(value, str) or len(value) > (4000 if quoted else 600):
                raise ValueError("Invalid message excerpt")
        excerpts = [clean(v.strip()) for v in values if v.strip()]
        if excerpts:
            sections.append("\n".join([title, *excerpts]))
    return "\n\n".join(sections)


def prepare(port, profile, cfg=None):
    folder = Path(".local/relay-chrome")
    folder.mkdir(exist_ok=True, mode=0o700)
    key = Path(".local/bridge.key")
    if not key.exists():
        key.write_text(secrets.token_urlsafe(32))
    secret = key.read_text().strip()
    if len(secret) < 32 or not profile.strip():
        raise ValueError("Check .local/bridge.key and chrome_profile")
    for path in Path("extension").iterdir():
        if path.suffix in {".js", ".json"}:
            shutil.copyfile(path, folder / path.name)
    config = {"secret": secret, "port": port, "profile": profile}
    if cfg and cfg.get("approval_only") is True and not cfg.get("draft_only"):
        config["approvalOnly"] = True
    if cfg and cfg.get("watch_mentions") and local_analysis(cfg):
        config.update(
            since=cfg.get("mentions_since_ms", 1), hours=cfg.get("lookback_hours", 12)
        )
    (folder / "local.js").write_text("const local = " + json.dumps(config) + ";\n")
    print("Load unpacked:", folder.resolve(), flush=True)
    return secret


class NotDispatched(RuntimeError):
    """The approved reply did not reach a Send click."""


def destination(item):
    match = re.fullmatch(
        r"https://teams\.cloud\.microsoft/l/message/([^/?#]+)/(\d{13})",
        item.get("url", ""),
    )
    if not match or is_recovered(item):
        return None
    thread, mid = unquote(match[1]), match[2]
    if not re.fullmatch(r"19:[\w.:-]+@[\w.]+", thread):
        return None
    if item["source"] != item["url"] and not unquote(item["source"]).endswith(
        "/" + thread + "/messages/" + mid
    ):
        return None
    return dict(thread=thread, mid=mid, chat=not thread.endswith("@thread.tacv2"))


class Chrome:
    def __init__(self, cfg, secret):
        self.cfg = cfg
        self.secret = secret
        self.queue = Queue(256)
        self.lock = Lock()
        self.pending = {}
        self.recent = {}
        self.jobs = {}
        self.approval = None
        self.approval_seen = 0
        self.last_seen = 0
        self.status = ""
        self.manual = False
        self.watching = bool(cfg.get("watch_mentions") and local_analysis(cfg))
        self.started = time.monotonic()
        self.watch_seen = 0
        self.watch_status = "waiting"

    def health(self):
        if self.watching:
            now = time.monotonic()
            status = "offline"
            if self.watch_seen and now - self.watch_seen < 100:
                status = self.watch_status
            elif not self.watch_seen and now - self.started < 60:
                status = "connecting"
            return (
                "Mentions · "
                + status
                + " · "
                + (
                    "Codex CLI"
                    if self.cfg.get("provider") == "codex"
                    else "Manual"
                    if self.manual
                    else "OpenAI API"
                )
            )
        if time.monotonic() - self.last_seen > 75 or not self.last_seen:
            return "Waiting for Teams in Chrome"
        return self.status + (
            " · Manual drafts"
            if self.manual
            else (
                " · Codex CLI"
                if self.cfg.get("provider") == "codex"
                else " · OpenAI API"
            )
        )

    def convert(self, row):
        if not isinstance(row, dict):
            raise ValueError()
        for key in ("thread", "mid", "author", "body", "profile"):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise ValueError()
        thread, mid = row["thread"], row["mid"]
        if (
            row["profile"] != self.cfg["chrome_profile"]
            or row["author"] == row["profile"]
        ):
            return
        if not re.fullmatch(r"19:[\w.:-]+@[\w.]+", thread) or not re.fullmatch(
            r"\d{13}", mid
        ):
            return
        if not isinstance(row.get("sender"), str) or len(row["body"]) > 4000:
            return
        created = datetime.fromtimestamp(int(mid) / 1000, UTC)
        age = datetime.now(UTC) - created
        if age < timedelta(seconds=-60) or age > timedelta(
            hours=self.cfg.get("lookback_hours", 12)
        ):
            return
        channel = next(
            (c for c in self.cfg.get("channels", []) if c["id"] == thread), None
        )
        chat = row.get("chat") is True
        personal = self.watching and row.get("personal") is True
        if personal and (
            row.get("mention") is not True
            or row.get("bot") is not False
            or int(mid) < self.cfg.get("mentions_since_ms", 1)
        ):
            return
        if not personal and not chat and not channel:
            return
        alert = (
            not personal
            and not chat
            and channel.get("alerts")
            and row.get("bot") is True
        )
        direct = chat and thread.endswith("@unq.gbl.spaces")
        if not (alert or direct or row.get("mention") is True):
            return
        context = "" if alert else conversation_context(row, direct)
        scan = not alert and bool(local_analysis(self.cfg))
        replies = []
        if personal or scan:
            replies = row.get("replies", [])
            if (
                not isinstance(replies, list)
                or len(replies) > 6
                or any(not isinstance(v, str) or len(v) > 600 for v in replies)
            ):
                return
        path = (
            (
                "/chats/"
                if chat
                else "/mentions/"
                if not channel
                else f"/teams/{segment(channel['team'])}/channels/"
            )
            + segment(thread)
            + "/messages"
        )
        source = path + "/" + mid
        fingerprint = json.dumps(
            [
                row[k]
                for k in (
                    "profile",
                    "thread",
                    "mid",
                    "author",
                    "body",
                    "chat",
                    "bot",
                    "sender",
                )
            ]
        )
        if context:
            fingerprint += json.dumps(context)
        if personal or scan:
            fingerprint += json.dumps(replies)
        return dict(
            personal=personal,
            replies=replies,
            conversation_scan=scan,
            has_followups=not alert and bool(row.get("later")),
            source=source,
            version=hashlib.sha256(fingerprint.encode()).hexdigest(),
            target=path if chat else source + "/replies",
            kind="alert" if alert else "question",
            channel=(str(row.get("channel", ""))[:100] or "Teams")
            + " · Personal mention"
            if personal
            else "Direct chat"
            if direct
            else ("Group chat" if chat else channel["name"]),
            author=row["author"],
            sender=row["sender"] if alert else "",
            body=row["body"],
            context=context,
            created=created.isoformat(),
            url="https://teams.cloud.microsoft/l/message/"
            + segment(thread)
            + "/"
            + mid,
            chrome=True,
        )

    def work(self, inbox):
        while True:
            item = self.queue.get()
            try:
                inbox.process(item)
            finally:
                with self.lock:
                    self.pending.pop(item["source"], None)
                    self.recent[item["source"]] = (item["version"], time.monotonic())
                self.queue.task_done()

    @property
    def approval_only(self):
        return self.cfg.get("approval_only") is True and not self.cfg.get("draft_only")

    @property
    def approval_connected(self):
        return bool(self.approval_seen and time.monotonic() - self.approval_seen < 100)

    def send_approved(self, item, draft):
        target = destination(item)
        if (
            not self.approval_only
            or not target
            or not draft.strip()
            or len(draft) > 1000
        ):
            raise NotDispatched()
        done = Event()
        started = time.monotonic()
        job = dict(
            ticket=secrets.token_urlsafe(24),
            target=target,
            claimed_event=Event(),
            item=item,
            text=draft,
            done=done,
            opened=False,
            claimed=False,
            sent=False,
            started=started,
        )
        with self.lock:
            if not self.approval_connected:
                raise NotDispatched(
                    "The Chrome bridge is offline. Reload auto triage and refresh Teams."
                )
            if self.approval or self.pending.get(item["source"]):
                raise NotDispatched(
                    "Another approval or analysis is in progress. Try again when it finishes."
                )
            self.approval = job
        try:
            job["claimed_event"].wait(60)
            with self.lock:
                if not job["claimed"]:
                    job["done"].set()
            done.wait(20)
        finally:
            with self.lock:
                self.approval = None
        if not job["claimed"]:
            raise NotDispatched(
                "Could not verify the original message. Open it in Teams Web and check the account and message text."
            )
        if job.get("blocked"):
            raise NotDispatched(
                {
                    "occupied": "The reply editor already contains a draft. Check it in Teams first.",
                    "insert": "Teams could not focus or fill the reply editor. Check the original thread.",
                    "verify": "Teams could not verify the reply or Send button. Check the editor for unsent text.",
                }.get(
                    job.get("failure"),
                    "Could not verify the reply editor. Open the original thread in Teams Web.",
                )
            )
        if not job["sent"]:
            raise RuntimeError("Delivery unconfirmed")

    def approval_exchange(self, data):
        with self.lock:
            if data.get("approval") == "lookup":
                self.approval_seen = time.monotonic()
            job = self.approval
            if not self.approval_only or not job or job["done"].is_set():
                return {}
            elapsed = time.monotonic() - job["started"]
            if data.get("approval") == "result":
                if job["claimed"] and data.get("ticket") == job["ticket"]:
                    job["sent"] = data.get("sent") is True
                    job["failure"] = str(data.get("failure", ""))
                    job["blocked"] = data.get("attempted") is False and not job["sent"]
                    job["done"].set()
                return {}
            if job["claimed"] or elapsed > 60:
                return {}
            item = job["item"]
            if data.get("approval") == "lookup":
                result = dict(target=job["target"])
                if (
                    elapsed >= 5
                    and not job["opened"]
                    and data.get("thread") != job["target"]["thread"]
                ):
                    result["open"] = item["url"]
                    job["opened"] = True
                return result
            row = data.get("row")
            if data.get("approval") != "claim" or not isinstance(row, dict):
                return {}
            if any(row.get(k) != v for k, v in job["target"].items()):
                return {}
            if (
                row.get("profile") != self.cfg["chrome_profile"]
                or row.get("author") != item["author"]
            ):
                return {}
            if (
                not isinstance(row.get("body"), str)
                or row["body"].split() != item["body"].split()
            ):
                return {}
            alert = item["kind"] == "alert"
            if alert and (
                row.get("bot") is not True or row.get("sender") != item.get("sender")
            ):
                return {}
            job["claimed"] = True
            job["claimed_event"].set()
            return dict(
                ticket=job["ticket"],
                text=job["text"],
                alert=alert,
                approved=True,
                expires=int(time.time() * 1000) + 15000,
            )

    def send(self, item, draft):
        if local_analysis(self.cfg):
            raise NotDispatched()
        ticket = secrets.token_urlsafe(20)
        done = Event()
        job = dict(
            ticket=ticket,
            text=draft,
            done=done,
            claimed=False,
            sent=False,
            source=item["source"],
            version=item["version"],
            alert=item["kind"] == "alert",
        )
        with self.lock:
            self.jobs[ticket] = job
        done.wait(25)
        with self.lock:
            self.jobs.pop(ticket)
        if not job["sent"]:
            raise RuntimeError("Delivery unconfirmed")

    def exchange(self, inbox, rows, status, watch=False):
        if watch:
            if not self.watching or status not in (
                "waiting",
                "profile",
                "paused",
                "reading",
                "unmatched",
                "watching",
            ):
                return {}
            self.watch_seen = time.monotonic()
            self.watch_status = status
        self.last_seen = time.monotonic()
        self.status = {
            "profile": "Check Chrome profile",
            "empty": "Chrome connected · No matching view",
            "ok": "Chrome connected",
        }.get(status, "Chrome connected")
        for row in rows:
            if not isinstance(row, dict) or (row.get("personal") is True) != watch:
                continue
            try:
                item = self.convert(row)
            except (KeyError, ValueError, TypeError):
                continue
            if not item:
                continue
            source = item["source"]
            with self.lock:
                for job in () if local_analysis(self.cfg) else self.jobs.values():
                    if (
                        not job["claimed"]
                        and job["source"] == source
                        and job["version"] == item["version"]
                    ):
                        job["claimed"] = True
                        return dict(
                            ticket=job["ticket"],
                            text=job["text"],
                            mid=row["mid"],
                            thread=row["thread"],
                            alert=job["alert"],
                        )
                version, stamp = self.recent.get(source, (None, 0))
                if version == item["version"] and time.monotonic() - stamp < 60:
                    continue
                if len(self.recent) > 1000:
                    self.recent.clear()
                if source in self.pending:
                    continue
                # Producers share this lock. Publish the placeholder before the
                # consumer can take the job, including jobs queued behind an alert.
                if self.queue.full():
                    self.status = "Chrome queue full"
                    return {}
                if item["kind"] == "question" and not self.manual:
                    preview = dict(item)
                    preview.pop("replies", None)
                    inbox.add(preview, "analyzing", "", "", [])
                self.pending[source] = True
                try:
                    self.queue.put_nowait(item)
                except Full:
                    self.pending.pop(source)
                    self.status = "Chrome queue full"
                    return {}
        if watch:
            return {"accepted": True}
        return {}

    def attach(self, app, inbox):
        # A previous process may have exited with a non-persistent queue.
        # Allow the next scan to retry interrupted questions immediately.
        inbox.execute("""UPDATE items SET status='error', updated=0,
            reason='Analysis interrupted. Waiting for the next scan.'
            WHERE status='analyzing'""")
        app.config["MAX_CONTENT_LENGTH"] = 512 * 1024

        @app.post("/chrome")
        def receive():
            if not secrets.compare_digest(
                request.headers.get("X-Relay-Key", "").encode(), self.secret.encode()
            ):
                abort(403)
            data = request.get_json()
            if not isinstance(data, dict):
                abort(400)
            if "approval" in data:
                return self.approval_exchange(data)
            if "ticket" in data:
                with self.lock:
                    job = self.jobs.get(str(data["ticket"]))
                    if job and job["claimed"] and not job["done"].is_set():
                        job["sent"] = data.get("sent") is True
                        job["done"].set()
                return {}
            rows = data.get("rows")
            if not isinstance(rows, list) or len(rows) > 30:
                abort(400)
            return self.exchange(
                inbox, rows, data.get("status"), data.get("watch") is True
            )

        Thread(target=self.work, args=(inbox,), daemon=True).start()
