import hashlib
import json
import re
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from threading import Lock

from flask import Flask, abort, redirect, render_template, request

from . import codex, confluence, macos, recovery
from .analysis import analyze, local_analysis, rewrite
from .chrome import Chrome, NotDispatched, destination


def error_name(exc):
    code = getattr(getattr(exc, "response", None), "status_code", "")
    return f"{type(exc).__name__} {code}".strip()


class Inbox:
    def __init__(self, path, cfg, graph=None):
        self.path, self.cfg, self.graph = path, cfg, graph
        self.health = "Starting sync" if graph else "Sample data"
        self.execute("""CREATE TABLE IF NOT EXISTS items(
            id INTEGER PRIMARY KEY, source TEXT UNIQUE, data TEXT, status TEXT,
            draft TEXT, reason TEXT, evidence TEXT, updated REAL)""")

        self.execute("""CREATE TABLE IF NOT EXISTS question_suggestions(
            item_id INTEGER PRIMARY KEY, version TEXT, draft TEXT, reason TEXT, evidence TEXT, updated REAL)""")

        # Retire pending recovery drafts without changing sent or dismissed history.
        for row in self.execute("""SELECT id,data FROM items WHERE
            status IN ('local_draft','review','held','ready') AND json_extract(data,'$.kind')='alert'"""):
            if recovery.is_recovered(json.loads(row["data"])):
                self.execute(
                    """UPDATE items SET status='recovered',draft=''
                    WHERE id=? AND data=? AND status IN ('local_draft','review','held','ready')""",
                    (row["id"], row["data"]),
                )

        self.settings_lock = Lock()
        if cfg.get("provider") == "codex":
            self.execute("""CREATE TABLE IF NOT EXISTS codex_settings(
                id INTEGER PRIMARY KEY CHECK(id=1), codex_model TEXT NOT NULL,
                codex_reasoning_effort TEXT NOT NULL)""")
            saved = self.execute("SELECT * FROM codex_settings")
            options = codex.settings(dict(saved[0]) if saved else cfg)
            self.cfg = {**cfg, **options}

    def save_settings(self, options):
        with self.settings_lock:
            self.execute(
                "INSERT OR REPLACE INTO codex_settings VALUES(1,?,?)",
                (options["codex_model"], options["codex_reasoning_effort"]),
            )
            self.cfg = {**self.cfg, **options}

    def execute(self, sql, args=()):
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            cur = db.execute(sql, args)
            return cur.fetchall() if cur.description else cur.rowcount

    def add(self, item, state, draft, reason, evidence):
        return self.execute(
            "INSERT OR IGNORE INTO items VALUES(NULL,?,?,?,?,?,?,?)",
            (
                item["source"],
                json.dumps(item),
                state,
                draft,
                reason,
                json.dumps(evidence),
                time.time(),
            ),
        )

    def analyze_item(self, item, *, requested=False):
        if (
            local_analysis(self.cfg)
            and (key := recovery.monitor(item))
            and key[1] == "Recovered"
        ):
            rows = self.execute(
                "SELECT id,data,evidence FROM items WHERE json_extract(data,'$.kind')='alert' AND status!='ignored'"
            )
            prior = recovery.previous(
                item,
                (
                    {
                        **json.loads(r["data"]),
                        "id": r["id"],
                        "logs": json.loads(r["evidence"]),
                    }
                    for r in rows
                ),
            )
            if prior:
                item = dict(item, comparison=recovery.comparison(item, prior))
        return analyze(self.cfg, item, requested=requested)

    def save_suggestion(self, row, result):
        state, draft, reason, evidence = result
        item = json.loads(row["data"])
        if item["kind"] != "question" or state != "local_draft" or not draft:
            raise ValueError("No question draft available")
        return self.execute(
            """INSERT OR REPLACE INTO question_suggestions
            SELECT id, ?, ?, ?, ?, ? FROM items WHERE id=? AND status='local_draft'
            AND data=? AND draft=? AND updated=?""",
            (
                item["version"],
                draft,
                reason,
                json.dumps(evidence),
                time.time(),
                row["id"],
                row["data"],
                row["draft"],
                row["updated"],
            ),
        )

    def reanalyze(self, key):
        if not local_analysis(self.cfg):
            raise ValueError("Enable draft_only or approval_only first")
        rows = self.execute(
            "SELECT data,status,updated,draft FROM items WHERE id=?", (key,)
        )
        if not rows or rows[0]["status"] not in (
            "held",
            "error",
            "local_draft",
            "recovered",
        ):
            raise ValueError("Expected an unsent local item")
        row = rows[0]
        item = json.loads(row["data"])
        if item["kind"] not in ("alert", "question"):
            raise ValueError("Expected an alert or question")
        state, draft, reason, evidence = self.analyze_item(item, requested=True)
        if state not in ("local_draft", "recovered"):
            raise RuntimeError(reason)
        if not self.execute(
            """UPDATE items SET status=?,draft=?,reason=?,evidence=?,updated=?
            WHERE id=? AND status=? AND updated=? AND data=? AND draft=?""",
            (
                state,
                draft,
                reason,
                json.dumps(evidence),
                time.time(),
                key,
                row["status"],
                row["updated"],
                row["data"],
                row["draft"],
            ),
        ):
            raise RuntimeError("Item changed during analysis")
        return len(evidence)

    @property
    def approval_only(self):
        return isinstance(self.graph, Chrome) and self.graph.approval_only

    def send_approved(self, row, item, draft):
        if not self.approval_only or not destination(item):
            return False
        if not self.execute(
            """UPDATE items SET status='sending', draft=? WHERE id=? AND status=?
            AND data=? AND draft=? AND updated=?""",
            (
                draft,
                row["id"],
                row["status"],
                row["data"],
                row["draft"],
                row["updated"],
            ),
        ):
            return False
        failure = ""
        try:
            self.graph.send_approved(item, draft)
        except NotDispatched as exc:
            status = row["status"]
            failure = str(exc)
        except Exception:
            status = "check"
        else:
            status = "sent"
        self.execute(
            "UPDATE items SET status=? WHERE id=? AND status='sending'",
            (status, row["id"]),
        )
        return status, failure

    def deliver(self, key, expected, draft, version):
        if local_analysis(self.cfg):
            return False
        if not self.execute(
            "UPDATE items SET status='sending', draft=? WHERE id=? AND status=? AND json_extract(data,'$.version')=?",
            (draft, key, expected, version),
        ):
            return False
        row = self.execute("SELECT data FROM items WHERE id=?", (key,))[0]
        try:
            if self.graph:
                self.graph.send(json.loads(row["data"]), draft)
        except Exception as exc:
            self.execute(
                "UPDATE items SET status='check', reason=? WHERE id=?",
                ("Check Teams before replying manually. " + error_name(exc), key),
            )
        else:
            self.execute("UPDATE items SET status='sent' WHERE id=?", (key,))
        return True

    def process(self, item):
        source = item["source"]
        found = self.execute("SELECT * FROM items WHERE source=?", (source,))
        if found:
            old = found[0]
            previous = json.loads(old["data"])
            if previous.get("personal") and not item.get("personal"):
                return
            if previous.get("personal") and old["status"] == "answered":
                return
            changed = previous["version"] != item["version"]
            if (
                isinstance(self.graph, Chrome)
                and not self.graph.manual
                and json.loads(old["data"]).get("manual")
            ):
                changed = True
            retry = (
                old["status"] == "analyzing"
                or (old["status"] == "error" and time.time() - old["updated"] > 120)
                or (
                    old["status"] == "held"
                    and time.time() - old["updated"] > 300
                    and datetime.fromisoformat(item["created"])
                    > datetime.now(UTC) - timedelta(minutes=30)
                )
            )
            refresh = (item.get("personal") or item.get("conversation_scan")) and old[
                "status"
            ] == "local_draft"
            if not (changed or retry) or (
                not refresh
                and old["status"]
                not in (
                    "analyzing",
                    "review",
                    "error",
                    "ignored",
                    "recovered",
                    "held",
                )
            ):
                return
        try:
            if (
                recovery.is_recovered(item)
                and isinstance(self.graph, Chrome)
                and self.graph.manual
            ):
                state, draft, reason, evidence = (
                    "recovered",
                    "",
                    "Monitor recovery recorded.",
                    [],
                )
            elif isinstance(self.graph, Chrome) and self.graph.manual:
                state = "review" if item["kind"] == "question" else "held"
                draft, reason, evidence = (
                    "",
                    "Set OPENAI_API_KEY and restart to enable analysis.",
                    [],
                )
                item["manual"] = True
            else:
                state, draft, reason, evidence = self.analyze_item(item)
            if item.get("personal") and state == "review":
                state = "local_draft"
        except Exception as exc:
            if found and old["status"] == "local_draft":
                return
            state, draft, reason, evidence = "error", "", error_name(exc), []
        item.pop("replies", None)
        # Approval forms must match both the message ID and its version.
        if found:
            if not self.execute(
                "UPDATE items SET data=?, status=?, draft=?, reason=?, evidence=?, updated=? WHERE id=? AND status=? AND draft=? AND updated=?",
                (
                    json.dumps(item),
                    state,
                    draft,
                    reason,
                    json.dumps(evidence),
                    time.time(),
                    old["id"],
                    old["status"],
                    old["draft"],
                    old["updated"],
                ),
            ):
                return
        elif not self.add(item, state, draft, reason, evidence):
            return
        if (
            self.cfg.get("desktop_notifications") is True
            and state in ("local_draft", "review")
            and draft.strip()
            and (not found or old["status"] not in ("review", "local_draft"))
        ):
            macos.notify(item["kind"])
        if state == "ready":
            key = self.execute("SELECT id FROM items WHERE source=?", (source,))[0][
                "id"
            ]
            self.deliver(key, state, draft, item["version"])

    def sync(self):
        while True:
            errors = []
            since = datetime.now(UTC) - timedelta(
                hours=self.cfg.get("lookback_hours", 12)
            )
            try:
                for path, channel, direct in self.graph.sources():
                    try:
                        for item in self.graph.scan(path, channel, direct, since):
                            self.process(item)
                    except Exception as exc:
                        errors.append(error_name(exc))
            except Exception as exc:
                errors.append(error_name(exc))
            self.health = (
                ("Sync issue · " + ", ".join(sorted(set(errors))))
                if errors
                else time.strftime("Synced at %H:%M")
            )
            time.sleep(max(30, self.cfg.get("interval", 120)))


def draft_revision(row):
    return hashlib.sha256(
        json.dumps([row["updated"], row["draft"]]).encode()
    ).hexdigest()


def create_app(inbox):
    app = Flask(__name__)
    app.config.update(TRUSTED_HOSTS=["127.0.0.1", "localhost"], MAX_CONTENT_LENGTH=8192)
    token = secrets.token_urlsafe()

    @app.template_filter("page_url")
    def page_url(line):
        return confluence.page_url(inbox.cfg, line)

    @app.after_request
    def headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/settings")
    def save_settings():
        if request.form.get("token") != token or inbox.cfg.get("provider") != "codex":
            abort(403)
        try:
            options = codex.settings(
                {
                    "codex_model": request.form.get("codex_model", "").strip(),
                    "codex_reasoning_effort": request.form.get(
                        "codex_reasoning_effort", ""
                    ),
                }
            )
        except ValueError as exc:
            return str(exc), 400
        try:
            models = codex.list_models()
        except codex.CodexError:
            return "Codex models unavailable. Reload Settings and try again.", 503
        selected = models.get(options["codex_model"])
        if not selected or options["codex_reasoning_effort"] not in selected["efforts"]:
            return (
                "Unsupported model or reasoning effort. Reload Settings and try again.",
                400,
            )
        inbox.save_settings(options)
        return redirect("/?tab=Settings&saved=1", code=303)

    def question_revision(rows):
        return hashlib.sha256(
            repr(sorted((r["id"], r["status"], r["updated"]) for r in rows)).encode()
        ).hexdigest()

    @app.get("/activity")
    def activity():
        rows = inbox.execute("""SELECT id,status,updated FROM items
            WHERE json_extract(data,'$.kind')='question'
            AND status NOT IN ('ignored','answered','sent','dismissed')""")
        return {
            "questions": question_revision(rows),
            "health": inbox.graph.health()
            if isinstance(inbox.graph, Chrome)
            else inbox.health,
        }

    @app.get("/")
    def index():
        rows = inbox.execute(
            "SELECT * FROM items WHERE status NOT IN ('ignored','answered') ORDER BY json_extract(data,'$.created') DESC"
        )
        tabs = {"Questions": [], "Alerts": [], "History": []}
        for row in rows:
            item = json.loads(row["data"])
            tab = (
                "History"
                if row["status"] in ("sent", "dismissed")
                else ("Alerts" if item["kind"] == "alert" else "Questions")
            )
            tabs[tab].append(
                {
                    **item,
                    **dict(row),
                    "logs": json.loads(row["evidence"]),
                    "analyzed": datetime.fromtimestamp(row["updated"], UTC).strftime(
                        "%b %d · %H:%M UTC"
                    ),
                    "date": datetime.fromisoformat(item["created"])
                    .astimezone()
                    .strftime("%b %d · %H:%M"),
                }
            )
        current = request.args.get("tab", "Questions")
        options = (
            codex.settings(inbox.cfg) if inbox.cfg.get("provider") == "codex" else None
        )
        if current not in tabs and not (current == "Settings" and options):
            abort(404)
        models = {}
        if current == "Settings":
            try:
                models = codex.list_models()
            except codex.CodexError:
                pass
        items = tabs.get(current, [])
        selected = next(
            (i for i in items if i["id"] == request.args.get("id", type=int)),
            items[0] if items else None,
        )
        if (
            selected
            and selected["kind"] == "question"
            and selected["status"] == "local_draft"
        ):
            suggestions = inbox.execute(
                "SELECT * FROM question_suggestions WHERE item_id=? AND version=? AND updated>=?",
                (selected["id"], selected["version"], selected["updated"]),
            )
            if suggestions:
                suggestion = dict(suggestions[0])
                suggestion["logs"] = json.loads(suggestion["evidence"])
                suggestion["date"] = datetime.fromtimestamp(
                    suggestion["updated"], UTC
                ).strftime("%b %d · %H:%M UTC")
                selected["suggestion"] = suggestion
        if selected and selected["kind"] == "alert":
            selected["traces"] = [
                line
                for line in selected["logs"]
                if re.fullmatch(
                    r"https://app\.(?:(?:us3|us5|ap1|ap2|uk1)\.)?datadoghq\.(?:com|eu)/apm/trace/[a-fA-F0-9]{1,32}",
                    line,
                )
            ]
            selected["earlier"] = [
                line
                for line in selected["logs"]
                if line.startswith("Earlier evidence (")
            ]
            alerts = tabs["Alerts"] + tabs["History"]
            prior = recovery.previous(selected, alerts)
            if prior:
                selected["related"] = prior
                selected["relation"] = "Original alert"
            elif recovery.monitor(selected):
                for event in alerts:
                    if recovery.previous(event, alerts) is selected:
                        selected["related"] = event
                        selected["relation"] = "Recovery"
                        break
        return render_template(
            "index.html",
            tabs=tabs,
            questions=question_revision(tabs["Questions"]),
            options=options,
            models=models,
            current=current,
            items=items,
            s=selected,
            revision=draft_revision(selected) if selected else "",
            can_rewrite=bool(inbox.graph)
            and not (isinstance(inbox.graph, Chrome) and inbox.graph.manual),
            token=token,
            demo=not inbox.graph,
            chrome=isinstance(inbox.graph, Chrome),
            health=inbox.graph.health()
            if isinstance(inbox.graph, Chrome)
            else inbox.health,
            approval_only=inbox.approval_only,
            approval_connected=inbox.approval_only and inbox.graph.approval_connected,
            destination=destination(selected)
            if inbox.approval_only and selected
            else None,
            draft_only=local_analysis(inbox.cfg),
            auto=not local_analysis(inbox.cfg)
            and inbox.cfg.get("auto_reply")
            and not (isinstance(inbox.graph, Chrome) and inbox.graph.manual),
        )

    @app.post("/draft/<int:key>")
    def update_draft(key):
        if request.form.get("token") != token or not inbox.approval_only:
            abort(403)
        action = request.form.get("action")
        draft = request.form.get("draft", "").strip()
        if action not in ("save", "confirm_send") or not 0 < len(draft) <= 1000:
            abort(400)
        rows = inbox.execute(
            "SELECT * FROM items WHERE id=? AND status IN ('review','local_draft')",
            (key,),
        )
        if not rows or request.form.get("revision") != draft_revision(rows[0]):
            abort(409)
        row = rows[0]
        item = json.loads(row["data"])
        if request.form.get("version") != item["version"] or recovery.is_recovered(
            item
        ):
            abort(409)
        if action == "save":
            if not inbox.execute(
                """UPDATE items SET draft=? WHERE id=? AND status=? AND data=? AND draft=? AND updated=?""",
                (draft, key, row["status"], row["data"], row["draft"], row["updated"]),
            ):
                abort(409)
            return {
                "draft": draft,
                "revision": draft_revision(dict(row) | {"draft": draft}),
            }
        result = inbox.send_approved(row, item, draft)
        if not result:
            abort(409)
        status, failure = result
        return {
            "failure": failure,
            "status": status,
            "draft": draft,
            "revision": draft_revision(dict(row) | {"draft": draft}),
        }

    @app.post("/investigate/<int:key>")
    def investigate(key):
        if (
            request.form.get("token") != token
            or not inbox.graph
            or not local_analysis(inbox.cfg)
            or (isinstance(inbox.graph, Chrome) and inbox.graph.manual)
        ):
            abort(403)
        rows = inbox.execute(
            "SELECT * FROM items WHERE id=? AND status='local_draft'", (key,)
        )
        if not rows or request.form.get("revision") != draft_revision(rows[0]):
            abort(409)
        row = rows[0]
        item = json.loads(row["data"])
        if item["kind"] != "question" or request.form.get("version") != item["version"]:
            abort(409)
        try:
            saved = inbox.save_suggestion(row, inbox.analyze_item(item, requested=True))
        except Exception:
            abort(502)
        if not saved:
            abort(409)
        return "", 204

    @app.post("/rewrite/<int:key>")
    def regenerate(key):
        if request.form.get("token") != token:
            abort(403)
        if not inbox.graph or (isinstance(inbox.graph, Chrome) and inbox.graph.manual):
            abort(403)
        feedback = request.form.get("feedback", "").strip()
        if len(feedback) > 300:
            abort(400)
        rows = inbox.execute(
            "SELECT * FROM items WHERE id=? AND status IN ('review','local_draft')",
            (key,),
        )
        if not rows or request.form.get("revision") != draft_revision(rows[0]):
            abort(409)
        row = rows[0]
        item = json.loads(row["data"])
        if request.form.get("version") != item["version"] or not row["draft"]:
            abort(409)
        previous = (
            request.form.get("draft", row["draft"])
            if row["status"] == "review" or inbox.approval_only
            else row["draft"]
        )
        if not 0 < len(previous.strip()) <= 1000:
            abort(400)
        try:
            draft = rewrite(
                inbox.cfg,
                item,
                previous,
                row["reason"],
                json.loads(row["evidence"]),
                feedback,
            )
        except Exception:
            return {
                "error": "Could not generate an alternative. Your draft is unchanged."
            }, 502
        # The evidence and analysis timestamp belong to the original investigation.
        if not inbox.execute(
            """UPDATE items SET draft=? WHERE id=? AND status=? AND data=? AND updated=? AND draft=?""",
            (draft, key, row["status"], row["data"], row["updated"], row["draft"]),
        ):
            abort(409)
        return {
            "draft": draft,
            "revision": draft_revision(dict(row) | {"draft": draft}),
        }

    @app.post("/review/<int:key>")
    def review(key):
        if request.form.get("token") != token:
            abort(403)
        draft = request.form.get("draft", "").strip()
        action = request.form.get("action")
        version = request.form.get("version")
        if action == "dismiss":
            ok = inbox.execute(
                """UPDATE items SET status='dismissed' WHERE id=? AND status IN ('review','held','error','check','local_draft','recovered')
                AND json_extract(data,'$.version')=?""",
                (key, version),
            )
        elif action == "send" and 0 < len(draft) <= 1000:
            ok = inbox.deliver(key, "review", draft, version)
        else:
            abort(400)
        if not ok:
            abort(409, "This item changed. Refresh your inbox.")
        return redirect(
            "/?tab="
            + ("Alerts" if request.form.get("tab") == "Alerts" else "Questions"),
            303,
        )

    return app
