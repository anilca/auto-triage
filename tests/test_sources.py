import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from triage import sources
from triage.analysis import AlertDraft, MentionReview, analyze, clean


class SourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.entry = {
            "path": tmp.name,
            "public_urls": [
                {
                    "key": "PUBLIC_API_URL",
                    "file": ".env.production",
                    "keywords": ["widget"],
                }
            ],
        }
        self.git("init", "-q")
        (self.root / ".env.production").write_text(
            "PUBLIC_API_URL=https://name:private@api.example.org/path?key=private\nOTHER=private\n"
        )
        (self.root / "api.ts").write_text(
            "async function postWidget() { return client.send() }\n"
        )
        (self.root / "app.ts").write_text("postWidget()\n")
        (self.root / "WidgetController.cs").write_text(
            '[Authorize(Policy = "Read")]\nclass WidgetController : BaseController {}'
        )
        (self.root / "BaseController.cs").write_text(
            '[Route("api/v3")]\nclass BaseController {}'
        )
        self.git("add", "-f", ".")
        self.git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            "commit",
            "-qm",
            "fixture",
        )
        self.repo = sources.snapshot(self.entry)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def test_pinned_source_host_and_references(self):
        (self.root / "app.ts").write_text("private")
        lines = sources.inspect(
            [(self.entry, self.repo)], ["postWidget"], clean, initial=True
        )
        text = " ".join(lines)
        for word in [
            "api.example.org",
            "api.ts:1",
            "app.ts:1",
            "2 matching source lines",
            self.repo.revision[:10],
        ]:
            self.assertIn(word, text)
        self.assertNotIn("private", text)
        self.assertNotIn(
            "api.example.org",
            str(
                sources.inspect(
                    [(self.entry, self.repo)], ["other"], clean, initial=True
                )
            ),
        )

    def test_controller_follows_base_route(self):
        evidence = sources.inspect(
            [(self.entry, self.repo)], ["WidgetController"], clean, initial=True
        )
        self.assertIn("api/v3", str(evidence))
        self.assertIn("Authorize", str(evidence))

    def test_unavailable_source_does_not_hide_other_sources(self):
        evidence = []
        cfg = {
            "question_sources": [
                dict(self.entry, branch="../bad"),
                self.entry,
                dict(self.entry, keywords=["irrelevant"]),
            ]
        }
        pairs = sources.select(cfg, "Widget", evidence)
        self.assertEqual(len(pairs), 1)
        self.assertIn("unavailable", evidence[0])

    @patch("triage.sources.git")
    def test_https_branch_checked_in_isolated_cache(self, git):
        sha = "a" * 40
        git.side_effect = [
            "",
            "https://example.org/team/project",
            "",
            f"{sha} refs/heads/test",
            RuntimeError(),
            "",
            sha,
        ]
        with (
            patch("triage.sources.Path.mkdir"),
            patch("triage.sources.Path.exists", return_value=False),
        ):
            repo = sources.snapshot(dict(self.entry, branch="test"))
        self.assertEqual(repo.revision, sha)
        self.assertNotEqual(repo.root, self.root)
        self.assertEqual(git.call_args_list[-2].args[0], repo.root)
        self.assertIn("fetch", git.call_args_list[-2].args)
        self.assertTrue(
            all(
                call.args[1] in ("check-ref-format", "remote")
                for call in git.call_args_list
                if call.args[0] == self.root
            )
        )

    @patch("triage.analysis.structured")
    def test_explicit_recheck_of_team_question(self, model):
        item = dict(
            kind="question",
            body="How can our team check changes?",
            created="2026-01-02T10:00:00Z",
        )
        review = MentionReview(directed=False, answered=False, services=[], terms=[])
        model.side_effect = [
            review,
            review,
            AlertDraft(draft="Check the logs.", reason="History"),
            review.model_copy(update={"answered": True}),
        ]
        cfg = dict(approval_only=True)
        self.assertEqual(analyze(cfg, item)[0], "ignored")
        self.assertEqual(analyze(cfg, item, requested=True)[0], "local_draft")
        self.assertEqual(
            analyze(cfg, dict(item, has_followups=True), requested=True)[0], "answered"
        )

    def test_api_question_discovers_inherited_prefix_without_model_terms(self):
        evidence = sources.inspect(
            [(self.entry, self.repo)],
            [],
            clean,
            initial=True,
            question="How can the API read widgets?",
        )
        self.assertIn('Route("api/v3")', str(evidence))
        self.assertIn("Authorize", str(evidence))

    @patch("triage.analysis.structured")
    def test_quoted_contract_value_gets_separate_lookup(self, model):
        from triage.analysis import FollowUp

        model.side_effect = [
            MentionReview(directed=True, answered=False, services=[], terms=["other"]),
            FollowUp(code_terms=[], ticket_terms=[]),
            AlertDraft(draft="Review the caller.", reason="Found a reference."),
        ]
        cfg = dict(approval_only=True, question_sources=[self.entry])
        item = dict(
            kind="question",
            body="Any suggestions?",
            context='Check "postWidget" in the proposal.',
            created="2026-01-02T10:00:00Z",
        )
        result = analyze(cfg, item)
        self.assertIn("app.ts:1", str(result[3]))
        self.assertIn("postWidget", model.call_args.args[-1])
