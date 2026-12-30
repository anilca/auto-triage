import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from triage import atlassian, jira
from triage.analysis import AlertDraft, MentionReview, clean
from triage.app import Inbox

CONFIG = dict(jira_mcp="tickets", jira_project="DEMO", approval_only=True)
ISSUE = dict(
    key="DEMO-123",
    summary="Add ABC Widget",
    status={"name": "Done"},
    description="Enable the feature",
    comments=[{"body": "Saved in Test. No live verification. token=hidden"}],
)


class JiraTests(unittest.TestCase):
    def test_scoped_search(self):
        self.assertEqual(
            jira.query("DEMO", "OTHER-22 DEMO-12", []),
            "project = DEMO AND key in (DEMO-12)",
        )
        self.assertIn(
            'summary ~ "ABC Widget"',
            jira.query("DEMO", "Is ABC Widget configured?", []),
        )
        self.assertIsNone(
            jira.query("DEMO", "check", ['x" OR project = OTHER', "unrelated"])
        )
        with self.assertRaises(ValueError):
            jira.query("DEMO OR OTHER", "check", [])

    def test_disabled_or_failed(self):
        with patch("triage.jira.lookup", side_effect=TimeoutError("private")) as get:
            self.assertEqual(jira.evidence({}, "DEMO-1", [], clean), [])
            get.assert_not_called()
            self.assertEqual(
                jira.evidence(CONFIG, "DEMO-1", [], clean),
                ["Jira · Search unavailable (TimeoutError)."],
            )

    def test_only_read_tools(self):
        with self.assertRaises(ValueError):
            atlassian.read(None, "jira", 1, "jira_edit_issue")
        with (
            patch(
                "triage.atlassian.rpc",
                side_effect=[
                    {},
                    {
                        "tools": [
                            {"name": n} for n in (*atlassian.PROFILES["jira"], "write")
                        ]
                    },
                ],
            ),
            self.assertRaises(RuntimeError),
        ):
            atlassian.connect(MagicMock(), "jira")

    @patch("triage.jira.lookup", return_value=[ISSUE])
    @patch("triage.analysis.structured")
    def test_replay_question(self, model, lookup):
        model.side_effect = [
            MentionReview(
                directed=True, answered=False, services=[], terms=["ABC Widget"]
            ),
            AlertDraft(draft="Saved in Test.", reason="Reported in the ticket."),
        ]
        with tempfile.TemporaryDirectory() as folder:
            inbox = Inbox(Path(folder) / "db", CONFIG, MagicMock())
            item = dict(
                kind="question",
                source="x",
                version="v",
                personal=True,
                author="A",
                channel="Support",
                body="Is ABC Widget configured?",
                created="2026-01-02T10:00:00Z",
            )
            inbox.add(item, "local_draft", "Old draft", "", [])
            inbox.reanalyze(1)
            evidence = json.loads(model.call_args.args[-1])["evidence"]
            self.assertIn("DEMO-123 · Done", evidence[0])
            self.assertIn("No live verification", evidence[1])
            self.assertNotIn("hidden", str(evidence))
            self.assertEqual(
                json.loads(inbox.execute("SELECT evidence FROM items")[0]["evidence"]),
                evidence,
            )
            inbox.graph.send.assert_not_called()

    def test_feature_phrase_survives_long_identifiers(self):
        from triage.analysis import snippets

        with (
            tempfile.TemporaryDirectory() as repo,
            patch("triage.analysis.subprocess.run") as run,
        ):
            run.return_value.returncode = 1
            run.return_value.stdout = b""
            snippets(
                [repo],
                "ConfigurationLoader ServiceConfig ControllerHandler FeatureRegistry OtherTerm LongerTerm",
                phrases=["ABC Widget"],
            )
            self.assertIn("ABC Widget", run.call_args.args[0])

    @patch("triage.jira.lookup")
    def test_keys_in_context_are_scoped_and_deduplicated(self, lookup):
        lookup.side_effect = [[ISSUE], [dict(ISSUE, key="OTHER-4")]]
        lines = jira.question_evidence(
            dict(CONFIG, jira_linked_projects=["OTHER"]),
            dict(
                body="DEMO-123",
                context="https://example.org/browse/OTHER-4 OTHER-4 PRIVATE-9",
            ),
            [],
            clean,
        )
        self.assertEqual(
            [call.args[1] for call in lookup.call_args_list],
            [
                "project = DEMO AND key in (DEMO-123)",
                "project = OTHER AND key in (OTHER-4)",
            ],
        )
        self.assertIn("OTHER-4 · Comment", str(lines))
        self.assertNotIn("hidden", str(lines))

    @patch("triage.jira.lookup", return_value=[ISSUE])
    def test_context_feature_without_issue_key(self, lookup):
        jira.question_evidence(
            CONFIG,
            dict(body="Any thoughts?", context="ABC Widget"),
            ["ABC Widget"],
            clean,
        )
        self.assertIn('summary ~ "ABC Widget"', lookup.call_args.args[1])
