import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from triage import atlassian, confluence
from triage.analysis import AlertDraft, MentionReview, analyze, clean
from triage.app import Inbox, create_app

BASE = "https://example.atlassian.net/wiki"
CFG = dict(
    approval_only=True,
    confluence_mcp="wiki",
    confluence_spaces=["ENG"],
    confluence_base_url=BASE,
)
ITEM = dict(
    kind="question",
    source="q",
    version="v",
    channel="Support",
    author="A",
    body="How does widget lookup work?",
    created="2026-01-02T10:00:00Z",
)
PAGE = dict(
    id="42",
    type="page",
    title="Widget lookup",
    space={"key": "ENG"},
    updated="2026-01-01",
    content={
        "value": "Widget lookup uses the external ID. token=hidden person@example.org https://example.org/private"
    },
)


class ConfluenceTests(unittest.TestCase):
    def test_isolated_connector(self):
        for tool in [
            "confluence_update_page",
            "confluence_create_page",
            "jira_get_issue",
        ]:
            with self.assertRaises(ValueError):
                atlassian.read(None, "confluence", 1, tool)
        with (
            patch(
                "triage.atlassian.rpc",
                side_effect=[
                    {},
                    {
                        "tools": [
                            {"name": n}
                            for n in (*atlassian.PROFILES["confluence"], "write")
                        ]
                    },
                ],
            ),
            self.assertRaises(RuntimeError),
        ):
            atlassian.connect(MagicMock(), "confluence")

    def test_links_and_scoped_search(self):
        text = f"{BASE}/spaces/ENG/pages/42/Foo {BASE}/pages/viewpage.action?pageId=88 {BASE}/spaces/OTHER/pages/99 https://elsewhere.test/wiki/spaces/ENG/pages/11"
        self.assertEqual(confluence.linked_ids(BASE, ["ENG"], text), ["42", "88"])
        self.assertEqual(
            confluence.search_terms(
                ITEM, ["widget lookup", 'foo" OR space=PRIVATE', "unknown"]
            ),
            ["widget lookup"],
        )
        self.assertIsNone(confluence.page_url(CFG, "Confluence · OTHER/99 · test"))
        with patch("triage.confluence.lookup") as lookup:
            self.assertEqual(confluence.evidence({}, ITEM, [], [], clean), [])
            lines = confluence.evidence(
                dict(CFG, confluence_spaces=['ENG" OR private']),
                ITEM,
                ["widget"],
                [],
                clean,
            )
            lookup.assert_not_called()
            self.assertIn("unavailable", lines[0])

    @patch("triage.atlassian.session")
    @patch("triage.atlassian.read")
    def test_read_only_allowed_pages_and_redact(self, read, session):
        read.side_effect = [
            [PAGE, dict(PAGE, id="73", space={"key": "OTHER"})],
            {"metadata": PAGE},
        ]
        lines = confluence.evidence(CFG, ITEM, ["widget lookup"], [], clean)
        self.assertEqual(read.call_count, 2)
        self.assertIn('space in ("ENG")', read.call_args_list[0].kwargs["query"])
        self.assertEqual(read.call_args.kwargs["page_id"], "42")
        self.assertIn("external ID", lines[0])
        self.assertIn("2026-01-01", lines[0])
        for x in ["hidden", "person@example.org", "private"]:
            self.assertNotIn(x, lines[0])
        self.assertEqual(
            confluence.page_url(CFG, lines[0]), BASE + "/spaces/ENG/pages/42"
        )

    @patch("triage.atlassian.session")
    @patch("triage.atlassian.read")
    def test_failures_do_not_leak_or_block_other_pages(self, read, session):
        read.side_effect = [
            [dict(PAGE, id=str(i)) for i in range(1, 6)],
            TimeoutError("secret"),
            {"metadata": dict(PAGE, id="2", space={"key": "OTHER"})},
            {"metadata": dict(PAGE, id="3")},
        ]
        lines = confluence.evidence(CFG, ITEM, ["widget"], [], clean)
        self.assertEqual(read.call_count, 4)
        self.assertNotIn("secret", str(lines))
        self.assertIn("ENG/3", str(lines))
        self.assertNotIn("ENG/2", str(lines))

    @patch("triage.analysis.structured")
    @patch("triage.jira.lookup")
    @patch("triage.atlassian.session")
    @patch("triage.atlassian.read")
    def test_link_from_jira_comment_reaches_draft_and_dashboard(
        self, read, session, issues, model
    ):
        cfg = dict(CFG, jira_mcp="tickets", jira_project="ABC")
        item = dict(ITEM, context="See ABC-42")
        issues.return_value = [
            dict(
                key="ABC-42",
                summary="Widget",
                status={"name": "Done"},
                comments=[{"body": BASE + "/spaces/ENG/pages/42/Foo"}],
            )
        ]
        read.side_effect = [[PAGE], {"metadata": PAGE}]
        model.side_effect = [
            MentionReview(directed=True, answered=False, services=[], terms=["widget"]),
            AlertDraft(draft="Use the external ID.", reason="Documented behavior."),
        ]
        result = analyze(cfg, item)
        self.assertIn("id in (42)", read.call_args_list[0].kwargs["query"])
        self.assertEqual(read.call_count, 2)
        self.assertIn(
            "external ID", str(json.loads(model.call_args.args[-1])["evidence"])
        )
        with tempfile.TemporaryDirectory() as folder:
            box = Inbox(Path(folder) / "db", cfg, MagicMock())
            box.add(item, *result)
            box.save_suggestion(box.execute("SELECT * FROM items")[0], result)
            page = create_app(box).test_client().get("/").text
            self.assertEqual(page.count("Open in Confluence"), 2)
            self.assertIn(BASE + "/spaces/ENG/pages/42", page)
            box.graph.send.assert_not_called()
