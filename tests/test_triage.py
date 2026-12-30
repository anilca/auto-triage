import os
import re
import tempfile
import unittest
from datetime import UTC, datetime
from unittest.mock import Mock, patch

from triage.analysis import analyze, confirmed, logs
from triage.app import Inbox, create_app
from triage.graph import Graph, content

NOW = datetime.now(UTC).isoformat()
ITEM = dict(
    source="/teams/team/channels/channel/messages/1",
    version="a",
    author="Monitor",
    sender="bot",
    target="/teams/team/channels/channel/messages/1/replies",
    kind="alert",
    channel="Alerts",
    context="",
    body="Write failed id=abcdef123",
    created=NOW,
)
RULE = dict(
    alert="Write failed",
    signature="disk full",
    correlation=r"id=(\w+)",
    reply="The disk is full.",
)
SERVICE = dict(keywords=["Write"], rules=[RULE])
CFG = dict(
    model="example",
    services=[SERVICE],
    auto_reply=True,
    channels=[dict(id="channel", team="team", alerts=True, senders=["bot"])],
)
LINE = "disk full id=abcdef123"


class Tests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.graph = Mock()
        self.box = Inbox(directory.name + "/db", CFG, self.graph)
        self.client = create_app(self.box).test_client()

    def form(self):
        self.box.add(dict(ITEM, kind="question"), "review", "Original", "", [])
        token = re.search('name="token" value="([^"]+)"', self.client.get("/").text)[1]
        return dict(token=token, draft="Edited", version="a", action="send")

    def test_approval(self):
        form = self.form()
        for change, code in [
            ({"token": "bad"}, 403),
            ({"version": "old"}, 409),
            ({}, 303),
            ({}, 409),
        ]:
            self.assertEqual(
                self.client.post("/review/1", data=form | change).status_code, code
            )
        self.graph.send.assert_called_once_with(dict(ITEM, kind="question"), "Edited")
        self.assertIn("Edited", self.client.get("/?tab=History").text)

    def test_uncertain_delivery(self):
        self.graph.send.side_effect = TimeoutError
        form = self.form()
        for _ in range(2):
            self.client.post("/review/1", data=form)
        self.graph.send.assert_called_once()
        self.assertIn("Check delivery", self.client.get("/").text)

    def test_contradictory_or_missing(self):
        for rows in [[], ["disk full id=other1234"], [LINE, "timeout id=abcdef123"]]:
            self.assertFalse(confirmed(SERVICE, ITEM["body"], rows)[0])
        self.assertFalse(confirmed(dict(rules=[RULE, RULE]), ITEM["body"], [LINE])[0])

    @patch("triage.analysis.OpenAI")
    @patch("triage.analysis.logs", return_value=[LINE])
    def test_alert(self, fetch, ai):
        result = ai.return_value.responses.parse.return_value
        result.status = "completed"
        result.output_parsed.reason = "Confirmed"
        result.output_parsed.confirmed_active_cause = False
        self.assertEqual(analyze(CFG, ITEM)[0], "held")
        result.output_parsed.confirmed_active_cause = True
        self.assertEqual(analyze(CFG, dict(ITEM, sender="other"))[0], "held")
        self.assertEqual(analyze(dict(CFG, auto_reply=False), ITEM)[0], "held")
        self.box.process(ITEM)
        self.box.process(ITEM)
        self.graph.send.assert_called_once_with(ITEM, RULE["reply"])

    @patch("triage.analysis.requests.get")
    @patch.dict(os.environ, DD_API_KEY="a", DD_APP_KEY="b", APPINSIGHTS_TOKEN="c")
    def test_queries(self, get):
        get.return_value.json.side_effect = [
            {
                "meta": {"status": "done"},
                "data": [{"attributes": {"timestamp": NOW, "message": LINE}}],
            },
            {"tables": [{"rows": [[NOW, LINE]]}]},
        ]
        self.assertEqual(
            len(
                logs(dict(datadog_query="service:demo", app_id="app", role="demo"), NOW)
            ),
            2,
        )

    def test_card(self):
        self.assertEqual(
            content(dict(attachments=[dict(content='{"body":[{"text":"Alert"}]}')])),
            "Alert",
        )

    def test_channel(self):
        graph = Graph.__new__(Graph)
        graph.me = "me"
        root = dict(
            id="1",
            messageType="message",
            body={"content": "Hello"},
            createdDateTime=NOW,
            lastModifiedDateTime=NOW,
        )
        reply = dict(root, id="2", mentions=[{"mentioned": {"user": {"id": "me"}}}])
        graph.request = Mock(return_value={"value": [dict(root, replies=[reply])]})
        items = list(
            graph.scan(
                "/teams/t/channels/c/messages",
                dict(name="Dev"),
                False,
                datetime.fromisoformat(NOW),
            )
        )
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0]["target"].endswith("/1/replies"))
        graph.request.return_value = dict(reply, lastModifiedDateTime="updated")
        with self.assertRaises(ValueError):
            graph.send(items[0], "Yes")
        self.assertEqual(graph.request.call_count, 2)

    @patch("triage.analysis.OpenAI")
    @patch("triage.analysis.snippets")
    def test_question(self, search, ai):
        result = Mock(status="completed")
        result.output_parsed = Mock(directed_question_or_request=False)
        ai.return_value.responses.parse.return_value = result
        question = dict(ITEM, kind="question")
        self.assertEqual(analyze(CFG, question)[0], "ignored")
        search.assert_not_called()
        result.output_parsed = Mock(
            directed_question_or_request=True, draft="Sure!", reason="OK"
        )
        search.return_value = ["example.py:1"]
        self.box.process(question)
        self.graph.send.assert_not_called()
        self.assertIn("Sure!", self.client.get("/").text)

    @patch("triage.graph.requests.request")
    def test_graph_post(self, request):
        graph = Graph.__new__(Graph)
        graph.client = Mock()
        graph.client.acquire_token_silent.return_value = {"access_token": "test"}
        graph.account = {}
        request.return_value.status_code = 201
        graph.request("/chats/example/messages", {"body": {"content": "Hello"}})
        self.assertEqual(request.call_args.args[0], "POST")

    def test_local_draft_cannot_be_sent_or_reprocessed(self):
        self.box.add(
            ITEM, "local_draft", "Check the queue.", "Unconfirmed", ["Example"]
        )
        page = self.client.get("/?tab=Alerts").text
        self.assertIn("Local only · Not sent", page)
        self.assertIn("Check the queue.", page)
        self.assertNotIn("Approve &amp; send", page)
        self.assertNotIn('value="send"', page)
        token = re.search('name="token" value="([^"]+)"', page)[1]
        form = dict(token=token, version="a", action="send", draft="Check the queue.")
        self.assertEqual(self.client.post("/review/1", data=form).status_code, 409)
        with patch("triage.app.analyze") as analyze_item:
            self.box.process(dict(ITEM, version="b"))
            analyze_item.assert_not_called()
        self.graph.send.assert_not_called()
        self.assertEqual(
            self.client.post(
                "/review/1", data=dict(form, action="dismiss")
            ).status_code,
            303,
        )

    @patch("triage.analysis.structured")
    def test_rewrite_preserves_evidence_and_never_sends(self, model):
        model.return_value.draft = "Please retry."
        self.box.add(
            ITEM,
            "local_draft",
            "Try again.",
            "Assessment",
            ["Confirmed", "https://app.datadoghq.eu/apm/trace/abc"],
        )
        page = self.client.get("/?tab=Alerts").text
        data = dict(
            token=re.search('name="token" value="([^"]+)"', page)[1],
            version="a",
            revision=re.search('data-revision="([^"]+)"', page)[1],
            feedback="More polite",
        )
        self.assertIn('id="copy"', page)
        self.assertEqual(
            self.client.post("/rewrite/1", data=data | {"token": "wrong"}).status_code,
            403,
        )
        original = self.box.execute("SELECT * FROM items")[0]
        result = self.client.post("/rewrite/1", data=data)
        self.assertEqual(result.json["draft"], "Please retry.")
        self.assertIn("More polite", str(model.call_args))
        self.assertNotIn("/apm/trace", str(model.call_args))
        self.assertEqual(self.client.post("/rewrite/1", data=data).status_code, 409)
        data["revision"] = result.json["revision"]
        model.side_effect = TimeoutError
        self.assertEqual(self.client.post("/rewrite/1", data=data).status_code, 502)
        current = self.box.execute("SELECT * FROM items")[0]
        self.assertEqual(dict(current), dict(original) | {"draft": "Please retry."})
        self.graph.send.assert_not_called()

    def test_rewrite_race(self):
        data = self.form()
        data["revision"] = re.search(
            'data-revision="([^"]+)"', self.client.get("/").text
        )[1]

        def dismiss(*args):
            self.box.execute("UPDATE items SET status='dismissed'")
            return "Another version"

        with patch("triage.app.rewrite", side_effect=dismiss) as rewrite:
            self.assertEqual(self.client.post("/rewrite/1", data=data).status_code, 409)
            self.assertEqual(rewrite.call_args.args[2], "Edited")
        self.assertEqual(self.box.execute("SELECT draft FROM items")[0][0], "Original")
        self.graph.send.assert_not_called()
