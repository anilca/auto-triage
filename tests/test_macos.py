import plistlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from triage import macos
from triage.app import Inbox


class MacTests(unittest.TestCase):
    def test_agent_prefers_installer_uvx_over_homebrew(self):
        with patch(
            "triage.macos.shutil.which",
            side_effect=lambda name: (
                "/sample/bin/uvx" if name == "uvx" else f"/opt/homebrew/bin/{name}"
            ),
        ):
            config = macos.agent_config(Path("/app"), 8766)
        self.assertEqual(
            config["EnvironmentVariables"]["PATH"].split(":")[0], "/sample/bin"
        )

    def test_agent_has_no_inherited_credentials(self):
        root = Path("/sample directory")
        config = plistlib.loads(plistlib.dumps(macos.agent_config(root, 9876)))
        self.assertEqual(
            config["ProgramArguments"],
            [
                "/sample directory/.venv/bin/python",
                "-m",
                "triage",
                "--chrome",
                "--port",
                "9876",
            ],
        )
        self.assertEqual(set(config["EnvironmentVariables"]), {"PATH"})
        self.assertTrue(config["RunAtLoad"])
        self.assertEqual(config["KeepAlive"], {"SuccessfulExit": False})

    @patch("triage.macos.sys.platform", "darwin")
    @patch("triage.macos.subprocess.run")
    def test_only_fixed_text_reaches_notification(self, run):
        run.return_value.returncode = 0
        self.assertFalse(macos.notify("private message"))
        self.assertTrue(macos.notify("question"))
        run.assert_called_once()
        self.assertIn("question draft", run.call_args.args[0][-1])
        run.side_effect = subprocess.TimeoutExpired("osascript", 5)
        self.assertFalse(macos.notify("alert"))

    @patch("triage.macos.notify", return_value=False)
    def test_only_new_drafts_notify_after_storage(self, notify):
        with tempfile.TemporaryDirectory() as folder:
            inbox = Inbox(
                Path(folder) / "db", dict(desktop_notifications=True, draft_only=True)
            )
            for i, (kind, state) in enumerate(
                [
                    ("question", "local_draft"),
                    ("alert", "local_draft"),
                    ("alert", "recovered"),
                    ("question", "answered"),
                    ("alert", "held"),
                    ("question", "ignored"),
                ]
            ):
                item = dict(
                    source=str(i), version="one", kind=kind, body="private message"
                )
                draft = "private reply" if state == "local_draft" else ""
                with patch.object(
                    inbox, "analyze_item", return_value=(state, draft, "", [])
                ):
                    inbox.process(item)
                    inbox.process(item)
                    if state == "local_draft":
                        inbox.process(dict(item, version="two", conversation_scan=True))
            self.assertEqual(
                [c.args for c in notify.call_args_list], [("question",), ("alert",)]
            )
            self.assertEqual(
                len(inbox.execute("SELECT id FROM items WHERE status='local_draft'")), 2
            )
