import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from triage.app import Inbox, create_app
from triage.recovery import previous


def event(key, state):
    return dict(
        id=key,
        source=f"/channels/orders/messages/{key}",
        kind="alert",
        sender="bot",
        channel="Alerts",
        author="Monitor",
        version="v1",
        created=f"2026-01-01T0{key}:00:00Z",
        body=f"[{state}] [test] Orders\nMetric value: {key}\nMonitor query:\nchange(max(last_1h),last_1h):max:queue > 15",
    )


class RecoveryTests(unittest.TestCase):
    def test_only_latest_open_matching_monitor(self):
        first = event(1, "Triggered")
        recovered = event(3, "Recovered")
        self.assertIs(previous(recovered, [first]), first)
        for other in [
            dict(first, sender="other"),
            dict(first, source="/other/messages/1"),
            dict(first, body=first["body"] + "0"),
            event(4, "Triggered"),
        ]:
            self.assertIsNone(previous(recovered, [other]))
        self.assertIsNone(previous(recovered, [event(2, "Recovered"), first]))

    @patch("triage.analysis.structured", side_effect=AssertionError)
    def test_link_both_ways(self, model):
        with tempfile.TemporaryDirectory() as folder:
            inbox = Inbox(Path(folder) / "db", dict(draft_only=True))
            inbox.add(
                event(1, "Triggered"),
                "local_draft",
                "old draft",
                "",
                ["Azure · earlier sample"],
            )
            inbox.add(event(2, "Recovered"), "held", "", "", [])
            inbox.reanalyze(2)
            model.assert_not_called()
            row = inbox.execute("SELECT * FROM items WHERE id=2")[0]
            self.assertEqual((row["status"], row["draft"]), ("recovered", ""))
            comparison = row["evidence"]
            self.assertIn("earlier sample", str(comparison))
            self.assertNotIn("old draft", str(comparison))
            client = create_app(inbox).test_client()
            self.assertIn(b"Original alert #1", client.get("/?tab=Alerts&id=2").data)
            self.assertIn(b"Recovery #2", client.get("/?tab=Alerts&id=1").data)

    @patch("triage.analysis.structured")
    @patch(
        "triage.analysis.investigation.collect",
        return_value=(True, ["Datadog · sample"]),
    )
    def test_evidence_without_pairing_metadata_or_model(self, collect, model):
        from triage.analysis import analyze

        item = dict(event(1, "Recovered"), body="[P2] [Recovered] Orders", sender="")
        cfg = dict(services=[dict(name="orders", keywords=["Orders"])], auto_reply=True)
        for draft_only in (True, False):
            state, draft, _, evidence = analyze(dict(cfg, draft_only=draft_only), item)
            self.assertEqual((state, draft), ("recovered", ""))
            if draft_only:
                self.assertEqual(evidence, ["Datadog · sample"])
        collect.assert_called_once()
        model.assert_not_called()

    def test_pending_recovery_is_retired_on_startup(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "db"
            inbox = Inbox(path, dict(draft_only=True))
            for key, status in enumerate(["local_draft", "sent", "dismissed"], 1):
                inbox.add(
                    event(key, "Recovered"),
                    status,
                    "previous reply",
                    "assessment",
                    ["evidence sample"],
                )
            inbox.add(event(4, "Warn"), "local_draft", "active reply", "", [])
            inbox = Inbox(path, dict(draft_only=True))
            rows = inbox.execute("SELECT status,draft FROM items ORDER BY id")
            self.assertEqual(
                [tuple(row) for row in rows],
                [
                    ("recovered", ""),
                    ("sent", "previous reply"),
                    ("dismissed", "previous reply"),
                    ("local_draft", "active reply"),
                ],
            )
            page = create_app(inbox).test_client().get("/?tab=Alerts&id=1").text
            self.assertIn("evidence sample", page)
            self.assertIn("Recovery assessment", page)
            self.assertNotIn("Regenerate", page)
            self.assertNotIn('id="copy"', page)
