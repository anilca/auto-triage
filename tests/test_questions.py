import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from triage import questions
from triage.analysis import AlertDraft, FollowUp, MentionReview, analyze, clean
from triage.app import Inbox, create_app, draft_revision

ITEM = dict(
    kind="question",
    source="q",
    version="a",
    channel="Support",
    author="A",
    created="2026-01-02T10:00:00Z",
    context="Production",
    body="Why is checkout missing AB123456 in Dev and Test?",
)
SERVICE = dict(
    name="checkout",
    keywords=["checkout"],
    datadog_mcp="dd",
    question_scope="service:checkout",
    datadog_query="service:checkout env:prod status:error",
)
CFG = dict(
    approval_only=True,
    jira_mcp="jira",
    jira_project="ABC",
    services=[SERVICE],
    question_environments={"dev": ["dev"], "test": ["stg"], "production": ["prod"]},
)


class QuestionTests(unittest.TestCase):
    @patch.dict(os.environ, APPINSIGHTS_TOKEN="test")
    @patch("triage.analysis.requests.get")
    @patch("triage.analysis.structured")
    def test_application_insights_without_datadog(self, model, get):
        model.side_effect = [
            MentionReview(
                directed=True, answered=False, services=["checkout"], terms=["checkout"]
            ),
            AlertDraft(draft="The request timed out.", reason="Matching log."),
        ]
        get.return_value.json.return_value = {
            "tables": [{"rows": [[ITEM["created"], "Request timeout"]]}]
        }
        service = dict(
            name="checkout", keywords=["checkout"], app_id="example", role="api"
        )
        state, _, _, evidence = analyze(
            dict(approval_only=True, services=[service]), ITEM
        )
        self.assertEqual(state, "local_draft")
        get.assert_called_once()
        self.assertIn("Request timeout", " ".join(evidence))
        self.assertIn("Request timeout", model.call_args.args[-1])

    @patch("triage.analysis.snippets", return_value=["checkout/Type.cs:3"])
    @patch("triage.jira.lookup", return_value=[])
    @patch("triage.datadog.invoke")
    @patch("triage.analysis.structured")
    def test_follow_error_and_reference_separately(
        self, model, invoke, lookup, snippets
    ):
        def sample(server, args):
            self.assertEqual(server, "dd")
            row = dict(
                timestamp="2026-01-02T12:05:00Z",
                trace_id="987",
                attributes={
                    "custom.exception.message": "Cannot convert NewType token=private",
                    "custom.Url": "https://example.org/orders?token=private",
                },
            )
            if "*:" in args["query"]:
                row = dict(
                    timestamp="2026-01-02T10:05:00Z",
                    attributes={"custom.StatusCode": 200},
                    message="GET /orders?Name=AB123456&secret=private",
                )
            return (
                "<count>1</count><displayed_items>1</displayed_items><YAML_DATA>"
                + json.dumps([row])
                + "</YAML_DATA>"
            )

        invoke.side_effect = sample
        model.side_effect = [
            MentionReview(
                directed=True, answered=False, services=[], terms=["checkout"]
            ),
            FollowUp(
                code_terms=["enum OrderType", "--all"],
                ticket_terms=["NewType", "x OR project", "AB123456"],
            ),
            AlertDraft(
                draft="The API cannot read NewType.", reason="Conversion failed."
            ),
        ]
        status, draft, _, evidence = analyze(CFG, ITEM)
        self.assertEqual(status, "local_draft")
        self.assertIn("NewType", draft)
        self.assertEqual(invoke.call_count, 4)
        queries = [call.args[1]["query"] for call in invoke.call_args_list]
        self.assertTrue(all("env:prod" not in q for q in queries))
        self.assertEqual(sum("status:error" in q for q in queries), 2)
        self.assertEqual(sum("*:AB123456" in q for q in queries), 2)
        self.assertIn('summary ~ "NewType"', lookup.call_args.args[1])
        self.assertNotIn("AB123456", lookup.call_args.args[1])
        self.assertEqual(snippets.call_args.kwargs["phrases"], ["enum OrderType"])
        self.assertIn("reference sent as Name", str(evidence))
        self.assertIn("HTTP 200", str(evidence))
        self.assertIn("Cannot convert NewType", str(evidence))
        self.assertNotIn("private", str(evidence))
        self.assertNotIn("AB123456", str(evidence))
        self.assertEqual(json.loads(model.call_args.args[-1])["evidence"], evidence)

    @patch("triage.datadog.invoke", side_effect=TimeoutError("secret"))
    def test_failure_is_local_to_search(self, invoke):
        evidence = questions.investigate(CFG, ITEM, [SERVICE], clean)
        self.assertEqual(len(evidence), 4)
        self.assertTrue(
            all("TimeoutError" in e and "secret" not in e for e in evidence)
        )

    def test_suggestion_preserves_edits_and_rejects_stale_results(self):
        with tempfile.TemporaryDirectory() as folder:
            box = Inbox(Path(folder) / "db", CFG, MagicMock())
            box.add(ITEM, "local_draft", "My edit", "Original", [])
            client = create_app(box).test_client()
            row = box.execute("SELECT * FROM items")[0]
            token = re.search('name="token" value="([^"]+)"', client.get("/").text)[1]
            data = dict(token=token, version="a", revision=draft_revision(row))
            result = (
                "local_draft",
                "New suggestion",
                "Explanation",
                ["Fresh evidence"],
            )
            with patch.object(box, "analyze_item", return_value=result) as run:
                self.assertEqual(
                    client.post("/investigate/1", data={}).status_code, 403
                )
                self.assertEqual(
                    client.post("/investigate/1", data=data).status_code, 204
                )
                run.assert_called_once()
            html = client.get("/").text
            self.assertIn("My edit", html)
            self.assertIn("Fresh evidence", html)
            self.assertEqual(dict(box.execute("SELECT * FROM items")[0]), dict(row))
            box.execute("UPDATE items SET draft='Later edit'")
            self.assertFalse(box.save_suggestion(row, result))
            self.assertEqual(client.post("/investigate/1", data=data).status_code, 409)
            box.graph.send.assert_not_called()
