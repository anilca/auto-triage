import json
import os
import re
import tempfile
import unittest
from unittest.mock import Mock, patch

from triage.analysis import analyze
from triage.app import Inbox, create_app
from triage.codex import CodexError, CodexLoginRequired, check_login

QUESTION = {"kind": "question", "body": "Is it ready?", "context": ""}
CFG = {"provider": "codex"}


class CodexTest(unittest.TestCase):
    @patch("triage.codex.subprocess.run")
    def test_requires_chatgpt(self, run):
        run.return_value = Mock(
            returncode=0, stdout=b"", stderr=b"Logged in using an API key"
        )
        with self.assertRaises(CodexLoginRequired):
            check_login()

    @patch("triage.analysis.OpenAI")
    @patch.dict(os.environ, OPENAI_API_KEY="test", DD_APP_KEY="test")
    def test_chatgpt_only(self, api):
        def execute(cmd, **kwargs):
            self.assertEqual(cmd[cmd.index("--model") + 1], "gpt-6.2-sol")
            self.assertIn('model_reasoning_effort="high"', cmd)
            self.assertNotIn("OPENAI_API_KEY", kwargs["env"])
            self.assertNotIn("DD_APP_KEY", kwargs["env"])
            self.assertIn('default_permissions=":read-only"', cmd)
            self.assertIn('forced_login_method="chatgpt"', cmd)
            self.assertNotIn(QUESTION["body"], " ".join(cmd))
            self.assertIn(QUESTION["body"].encode(), kwargs["input"])
            root = kwargs["cwd"]
            schema = json.loads((root / "schema.json").read_text())
            self.assertFalse(schema["additionalProperties"])
            answer = (
                {"directed_question_or_request": True}
                if schema["title"] == "Classification"
                else {
                    "confirmed_active_cause": False,
                    "draft": "Which job?",
                    "reason": "Missing context",
                }
            )
            (root / "answer.json").write_text(json.dumps(answer))
            return Mock(returncode=0, stderr=b"sandbox: read-only\n")

        with patch("triage.codex.subprocess.run", side_effect=execute):
            self.assertEqual(analyze(CFG, QUESTION)[:2], ("review", "Which job?"))
        api.assert_not_called()

    @patch("triage.analysis.OpenAI")
    def test_unsafe_profile_blocks_result(self, api):
        def execute(cmd, **kwargs):
            (kwargs["cwd"] / "answer.json").write_text(
                '{"directed_question_or_request":false}'
            )
            return Mock(returncode=0, stderr=b"sandbox: workspace-write\n")

        with (
            patch("triage.codex.subprocess.run", side_effect=execute),
            self.assertRaises(CodexError),
        ):
            analyze(CFG, QUESTION)
        api.assert_not_called()

    @patch("triage.codex.list_models")
    def test_dashboard_settings(self, catalog):
        catalog.return_value = {
            "gpt-6.2-sol": dict(efforts=["high", "ultra"], default="high"),
            "custom-model": dict(efforts=["medium"], default="medium"),
        }
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "inbox.sqlite")
            inbox = Inbox(path, dict(CFG, draft_only=True))
            client = create_app(inbox).test_client()
            page = client.get("/?tab=Settings").text
            self.assertIn('value="gpt-6.2-sol"', page)
            self.assertIn('value="high" selected', page)
            token = re.search(r'name="token" value="([^"]+)"', page)[1]
            data = dict(codex_model="custom-model", codex_reasoning_effort="medium")
            self.assertEqual(client.post("/settings", data=data).status_code, 403)
            for invalid in [
                dict(codex_model="--help"),
                dict(codex_model="unlisted"),
                dict(codex_reasoning_effort="ultra"),
                dict(codex_reasoning_effort="invalid"),
            ]:
                self.assertEqual(
                    client.post(
                        "/settings", data={**data, **invalid, "token": token}
                    ).status_code,
                    400,
                )
            self.assertEqual(inbox.cfg["codex_model"], "gpt-6.2-sol")
            response = client.post(
                "/settings",
                data=dict(data, token=token, draft_only=False),
                follow_redirects=True,
            )
            self.assertIn("Saved for this inbox", response.text)
            self.assertTrue(inbox.cfg["draft_only"])
            catalog.side_effect = CodexError()
            self.assertIn("Could not load models", client.get("/?tab=Settings").text)
            self.assertEqual(
                client.post("/settings", data=dict(data, token=token)).status_code, 503
            )
            reopened = Inbox(path, CFG)
            for key, value in data.items():
                self.assertEqual(inbox.cfg[key], value)
                self.assertEqual(reopened.cfg[key], value)
            other = create_app(Inbox(path, {"provider": "openai"})).test_client()
            self.assertEqual(other.get("/?tab=Settings").status_code, 404)

    def test_paged_catalog_excludes_hidden_models(self):
        from io import StringIO

        from triage.codex import read_models

        row = dict(
            model="example",
            defaultReasoningEffort="max",
            supportedReasoningEfforts=[
                {"reasoningEffort": "max"},
                {"reasoningEffort": "ultra"},
            ],
        )
        replies = [
            {},
            {"account": {"type": "chatgpt"}},
            {"data": [dict(row, hidden=True, model="hidden")], "nextCursor": "next"},
            {"data": [row]},
        ]
        process = Mock(
            stdin=StringIO(),
            stdout=iter(
                json.dumps(dict(id=i, result=r)) for i, r in enumerate(replies, 1)
            ),
        )
        self.assertEqual(
            read_models(process),
            {"example": dict(default="max", efforts=["max", "ultra"])},
        )
        self.assertIn('"cursor": "next"', process.stdin.getvalue())
