import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from triage.analysis import trusted
from triage.app import Inbox, create_app
from triage.chrome import Chrome


class ChromeTest(unittest.TestCase):
    def setUp(self):
        self.channel = dict(
            team="example",
            id="19:alerts@thread.tacv2",
            name="Alerts",
            alerts=True,
            chrome_senders=["28:monitor"],
        )
        self.cfg = dict(chrome_profile="Reviewer", channels=[self.channel])
        self.bridge = Chrome(self.cfg, "secret")
        self.bridge.manual = True
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.box = Inbox(Path(folder.name) / "test.db", self.cfg, self.bridge)
        self.app = create_app(self.box)
        self.bridge.attach(self.app, self.box)
        self.client = self.app.test_client()
        self.row = dict(
            mid=str(int(time.time() * 1000)),
            profile="Reviewer",
            thread="19:abc_def@unq.gbl.spaces",
            author="Colleague",
            chat=True,
            bot=False,
            sender="",
            body="Where is the setting?",
        )

    def exchange(self, **data):
        return self.client.post(
            "/chrome", json=data, headers={"X-Relay-Key": "secret"}
        ).get_json()

    def test_question_visible_while_analysis_is_blocked(self):
        from threading import Event
        from unittest.mock import patch

        started, release = Event(), Event()
        self.bridge.manual = False
        self.bridge.watching = True
        self.cfg.update(watch_mentions=True, approval_only=True)

        def blocked(item):
            started.set()
            release.wait(5)
            return "local_draft", "New reply", "Evidence", []

        before = self.client.get("/activity").json["questions"]
        with patch.object(self.box, "analyze_item", side_effect=blocked):
            try:
                self.exchange(
                    watch=True,
                    status="watching",
                    rows=[
                        dict(
                            self.row,
                            personal=True,
                            mention=True,
                            replies=["private response"],
                        )
                    ],
                )
                self.assertTrue(started.wait(2))
                page = self.client.get("/").text
                self.assertIn("Analyzing", page)
                during = self.client.get("/activity").json["questions"]
                self.assertNotEqual(before, during)
                self.assertIn(during, page)
                self.assertNotIn(
                    "private response",
                    self.box.execute("SELECT data FROM items")[0]["data"],
                )
                self.assertNotIn('id="approve"', page)
            finally:
                release.set()
                self.bridge.queue.join()
        self.assertIn("New reply", self.client.get("/").text)
        self.assertNotEqual(during, self.client.get("/activity").json["questions"])
        self.assertEqual(len(self.box.execute("SELECT id FROM items")), 1)

    def test_interrupted_question_recovers_on_rediscovery(self):
        from unittest.mock import patch

        self.cfg.update(approval_only=True, watch_mentions=True)
        bridge = Chrome(self.cfg, "secret")
        self.box = Inbox(self.box.path, self.cfg, bridge)
        item = bridge.convert(dict(self.row, personal=True, mention=True))
        self.box.add(item, "analyzing", "", "", [])
        app = create_app(self.box)
        bridge.attach(app, self.box)
        self.assertIn("Analysis interrupted", app.test_client().get("/").text)
        with patch.object(
            self.box,
            "analyze_item",
            return_value=("local_draft", "Recovered draft", "", []),
        ):
            bridge.exchange(
                self.box,
                [dict(self.row, personal=True, mention=True)],
                "watching",
                True,
            )
            bridge.queue.join()
        self.assertIn("Recovered draft", app.test_client().get("/").text)
        self.assertEqual(len(self.box.execute("SELECT id FROM items")), 1)

    def test_watcher_startup_gap_and_reconnection(self):
        from unittest.mock import patch

        self.cfg.update(watch_mentions=True, approval_only=True)
        with patch("triage.chrome.time.monotonic", return_value=200) as clock:
            bridge = Chrome(self.cfg, "secret")
            self.assertIn("connecting", bridge.health())
            bridge.exchange(self.box, [], "watching", True)
            self.assertIn("watching", bridge.health())
            clock.return_value += 101
            self.assertIn("offline", bridge.health())
            bridge.exchange(self.box, [], "reading", True)
            self.assertIn("reading", bridge.health())

    def test_auth_and_manual(self):
        self.assertEqual(self.client.post("/chrome", json={}).status_code, 403)
        self.exchange(rows=[self.row, self.row], status="ok")
        self.bridge.queue.join()
        self.assertIn(self.row["body"], self.client.get("/").text)
        self.assertEqual(len(self.box.execute("SELECT id FROM items")), 1)

    def test_filters(self):
        for change in (
            dict(profile="Other"),
            dict(author="Reviewer"),
            dict(mid="123"),
            dict(thread="19:group@thread.v2"),
            dict(chat=False),
        ):
            self.assertIsNone(self.bridge.convert(self.row | change))
        group = self.row | dict(thread="19:group@thread.v2", mention=True)
        self.assertEqual(self.bridge.convert(group)["kind"], "question")

    def test_alert(self):
        row = self.row | dict(
            chat=False, thread=self.channel["id"], bot=True, sender="28:monitor"
        )
        alert = self.bridge.convert(row)
        self.assertEqual(alert["kind"], "alert")
        self.assertTrue(trusted(self.cfg, alert))
        self.assertFalse(
            trusted(self.cfg, self.bridge.convert(row | dict(sender="other")))
        )
        self.assertIsNone(self.bridge.convert(row | dict(bot=False)))

    def test_claim_once(self):
        item = self.bridge.convert(self.row)
        self.box.add(item, "review", "Draft", "", [])
        with ThreadPoolExecutor() as pool:
            result = pool.submit(
                self.box.deliver, 1, "review", "Approved", item["version"]
            )
            for _ in range(100):
                if self.bridge.jobs:
                    break
                time.sleep(0.01)
            self.assertEqual(self.exchange(rows=[self.row | dict(body="Edited")]), {})
            job = self.exchange(rows=[self.row])
            self.assertEqual(job["text"], "Approved")
            self.assertEqual(self.exchange(rows=[self.row]), {})
            self.exchange(ticket=job["ticket"], sent=True)
            self.assertTrue(result.result(timeout=2))
        self.bridge.queue.join()
        self.assertEqual(
            self.box.execute("SELECT status FROM items")[0]["status"], "sent"
        )

    def test_unlisted_channel_mention_and_later_answer(self):
        from unittest.mock import patch

        from triage.analysis import AlertDraft, MentionReview

        self.cfg.update(
            draft_only=True,
            watch_mentions=True,
            services=[
                dict(
                    name="example",
                    keywords=["setting"],
                    datadog_mcp="dd",
                    datadog_query="service:example",
                )
            ],
        )
        self.bridge.watching = True
        self.bridge.manual = False
        row = dict(
            self.row,
            personal=True,
            mention=True,
            chat=False,
            thread="19:other@thread.tacv2",
            channel="Other",
            body="Can you check this?",
            earlier=["Speaker · setting"],
            quoted="Original proposal",
            replies=[],
        )
        review = MentionReview(
            directed=True, answered=False, services=["not-allowed"], terms=["setting"]
        )
        with (
            patch(
                "triage.analysis.structured",
                side_effect=[
                    review,
                    AlertDraft(draft="Try the setting.", reason="From code"),
                    review.model_copy(update={"answered": True}),
                ],
            ) as model,
            patch("triage.analysis.datadog.records", return_value=[]) as records,
            patch("triage.analysis.snippets", return_value=["repo/example.py:2"]),
        ):

            def scan():
                self.exchange(rows=[row, row], watch=True, status="watching")
                self.bridge.queue.join()

            scan()
            scan()
            self.assertEqual(model.call_count, 2)
            records.assert_called_once()
            self.assertEqual(records.call_args.args[1], "service:example")
            self.assertIn("Try the setting.", self.client.get("/").text)
            self.assertFalse(self.box.deliver(1, "local_draft", "unsafe", "one"))
            for call in model.call_args_list:
                self.assertIn("Original proposal", call.args[-1])
            self.assertIn("Conversation Context", self.client.get("/").text)
            self.assertIn("Original proposal", self.client.get("/").text)
            row["replies"] = ["My actual reply"]
            scan()
            self.assertNotIn("Try the setting.", self.client.get("/").text)
            result = self.box.execute("SELECT status,data FROM items")
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["status"], "answered")
            self.assertNotIn("My actual reply", result[0]["data"])
            self.assertFalse(self.bridge.jobs)

    def test_context_is_bounded_redacted_and_versioned(self):
        old = self.bridge.convert(self.row)
        row = dict(
            self.row, earlier=["email me at test@example.org"], later=["Follow-up"]
        )
        new = self.bridge.convert(row)
        self.assertNotEqual(old["version"], new["version"])
        self.assertNotIn("test@example.org", new["context"])
        self.assertTrue(new["has_followups"])
        for invalid in (
            dict(earlier=["a"] * 11),
            dict(quoted="x" * 4001),
            dict(later=[1]),
        ):
            with self.assertRaises(ValueError):
                self.bridge.convert(dict(row, **invalid))

    def test_an_answer_from_another_person_resolves_the_question(self):
        from unittest.mock import patch

        from triage.analysis import MentionReview, analyze

        cfg = dict(self.cfg, draft_only=True)
        item = Chrome(cfg, "secret").convert(
            dict(self.row, later=["Alex · Use the settings page."])
        )
        review = MentionReview(directed=True, answered=True, services=[], terms=[])
        with patch("triage.analysis.structured", return_value=review):
            self.assertEqual(analyze(cfg, item)[0], "answered")

    def test_watcher_requires_opt_in_and_verified_mention(self):
        row = dict(
            self.row,
            chat=False,
            thread="19:unlisted@thread.tacv2",
            personal=True,
            mention=True,
        )
        self.assertIsNone(self.bridge.convert(row))
        self.bridge.watching = True
        for change in (
            dict(bot=True),
            dict(mention=False),
            dict(profile="Other"),
            dict(replies=["a" * 601]),
        ):
            self.assertIsNone(self.bridge.convert(row | change))
        self.cfg["mentions_since_ms"] = int(row["mid"]) + 1
        self.assertIsNone(self.bridge.convert(row))

    def test_explicit_approval_round_trip(self):
        import re

        self.cfg.update(approval_only=True, auto_reply=True)
        self.assertEqual(self.exchange(approval="lookup"), {})
        for key, row in enumerate(
            [
                self.row,
                self.row
                | dict(
                    thread=self.channel["id"],
                    chat=False,
                    bot=True,
                    sender="28:monitor",
                    body="[Triggered] monitor",
                ),
            ],
            1,
        ):
            item = self.bridge.convert(row)
            self.box.add(item, "local_draft", "Draft", "", [])
            tab = "Questions" if key == 1 else "Alerts"
            page = self.client.get(f"/?tab={tab}&id={key}").text
            self.assertIn("Approve &amp; Send", page)
            self.assertIn('id="edit"', page)
            data = dict(
                token=re.search('name="token" value="([^"]+)"', page)[1],
                version=item["version"],
                revision=re.search('data-revision="([^"]+)"', page)[1],
                draft="Edited",
                action="save",
            )
            url = f"/draft/{key}"
            self.assertFalse(
                self.box.deliver(key, "local_draft", "Unsafe", item["version"])
            )
            self.assertEqual(
                self.client.post(url, data=data | dict(token="bad")).status_code, 403
            )
            saved = self.client.post(url, data=data)
            self.assertEqual(saved.json["draft"], "Edited")
            self.assertIsNone(self.bridge.approval)
            data["action"] = "confirm_send"
            self.assertEqual(self.client.post(url, data=data).status_code, 409)
            data["revision"] = saved.json["revision"]
            with ThreadPoolExecutor() as pool:
                future = pool.submit(self.app.test_client().post, url, data=data)
                for _ in range(100):
                    if self.bridge.approval or future.done():
                        break
                    time.sleep(0.01)
                try:
                    lookup = self.exchange(approval="lookup")
                    self.assertEqual(lookup["target"]["mid"], row["mid"])
                    self.assertNotIn("text", lookup)
                    self.assertEqual(self.client.post(url, data=data).status_code, 409)
                    for field in ["body", "author", "thread", "mid", "profile"]:
                        self.assertEqual(
                            self.exchange(
                                approval="claim", row=row | {field: "different"}
                            ),
                            {},
                        )
                    job = self.exchange(approval="claim", row=row)
                    self.assertEqual(job["text"], "Edited")
                    self.assertEqual(self.exchange(approval="claim", row=row), {})
                    self.exchange(
                        approval="result",
                        ticket=job["ticket"],
                        sent=key == 1,
                        attempted=True,
                    )
                    self.assertEqual(
                        future.result(timeout=2).json["status"],
                        "sent" if key == 1 else "check",
                    )
                finally:
                    if self.bridge.approval:
                        self.bridge.approval["done"].set()
            self.assertEqual(self.client.post(url, data=data).status_code, 409)
        self.assertIn("Edited", self.client.get("/?tab=History").text)

    def test_recovered_cannot_be_approved(self):
        from triage.chrome import destination

        self.cfg.update(approval_only=True)
        item = self.bridge.convert(
            self.row
            | dict(
                thread=self.channel["id"],
                chat=False,
                bot=True,
                sender="28:monitor",
                body="[Recovered] orders",
            )
        )
        self.assertIsNone(destination(item))
        self.box.process(item)
        self.assertNotIn('id="approve"', self.client.get("/?tab=Alerts").text)
        self.assertIsNone(self.bridge.approval)
