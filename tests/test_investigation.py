import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from triage import azure, datadog, investigation
from triage.analysis import AlertDraft
from triage.app import Inbox, create_app

ITEM = dict(
    kind="alert",
    source="a",
    version="one",
    created="2026-01-02T10:00:00Z",
    body="Checkout dead-letter surge\nlast_1h",
    author="Bot",
    channel="Alerts",
)
SERVICE = dict(
    name="checkout",
    keywords=["checkout"],
    datadog_mcp="dd",
    datadog_query="service:checkout",
    sources=[],
)
CFG = dict(services=[SERVICE], draft_only=True, auto_reply=True)


class InvestigationTests(unittest.TestCase):
    def test_service_bus_sync_transport_is_installed(self):
        # The mocked client in the peek test bypasses this lazy SDK import.
        from websocket import create_connection

        self.assertTrue(callable(create_connection))

    @patch(
        "triage.analysis.structured",
        return_value=AlertDraft(draft="Two failures.", reason="Cause unknown."),
    )
    @patch("triage.datadog.records", return_value=[{}, {}])
    def test_auto_and_replay(self, records, model):
        with tempfile.TemporaryDirectory() as folder:
            inbox = Inbox(Path(folder) / "db", CFG, MagicMock())
            inbox.process(ITEM)
            inbox.process(ITEM)
            self.assertEqual(model.call_count, 1)
            self.assertFalse(inbox.deliver(1, "local_draft", "unsafe", "one"))
            self.assertEqual(inbox.reanalyze(1), 2)
            self.assertNotIn("Two failures.", str(model.call_args))
            self.assertEqual(records.call_count, 2)
            inbox.graph.send.assert_not_called()
            page = create_app(inbox).test_client().get("/?tab=Alerts&id=1")
            self.assertIn(b"Two failures.", page.data)
            self.assertIn(b"2 matches", page.data)
            self.assertNotIn(b'value="send"', page.data)
            inbox.execute("UPDATE items SET status='sent'")
            with self.assertRaises(ValueError):
                inbox.reanalyze(1)

    @patch("triage.datadog.records", side_effect=TimeoutError("secret"))
    def test_no_live_data(self, records):
        from triage.analysis import analyze

        result = analyze(CFG, ITEM)
        self.assertEqual(result[0], "held")
        self.assertNotIn("secret", str(result))

    @patch("triage.azure.ServiceBusClient")
    @patch("triage.azure.AzureCliCredential")
    def test_peek_only(self, credential, client):
        start, end = investigation.window(ITEM)
        self.assertEqual(end - start, timedelta(hours=1))
        queue = client.return_value.__enter__.return_value.get_subscription_receiver.return_value.__enter__.return_value
        msg = MagicMock(
            message_id="private-id",
            delivery_count=10,
            dead_letter_reason="MaxDeliveryCountExceeded",
            enqueued_time_utc=end,
            sequence_number=12,
        )
        queue.peek_messages.side_effect = [[msg], []]
        result = azure.inspect_queue(
            dict(topic="a", subscription="b"),
            dict(namespace="orders-test", account="sandbox"),
            start,
            end,
            {"private-id"},
        )
        self.assertIn("1 matched", result)
        self.assertNotIn("private-id", result)
        self.assertEqual(queue.peek_messages.call_args.kwargs["sequence_number"], 13)
        self.assertEqual(
            [call[0] for call in queue.method_calls], ["peek_messages", "peek_messages"]
        )

    @patch("triage.datadog.invoke")
    def test_incomplete_page(self, invoke):
        invoke.return_value = "<displayed_items>0</displayed_items><count>2</count>"
        with self.assertRaises(datadog.DatadogError):
            datadog.records("dd", "fixed", *investigation.window(ITEM), [])

    @patch("triage.datadog.call")
    def test_metric_with_chart(self, rpc):
        rpc.side_effect = [
            {},
            dict(data=[dict(name="dd", tools={datadog.METRIC: {}})]),
            dict(thread=dict(id="id")),
            dict(content=[dict(text="<JSON_DATA>[]</JSON_DATA>"), dict(type="image")]),
        ]
        result = datadog.search(MagicMock(), "dd", {}, datadog.METRIC)
        self.assertEqual(result, "<JSON_DATA>[]</JSON_DATA>")

    @patch("triage.datadog.invoke")
    def test_reject_gapped_series(self, invoke):
        invoke.return_value = '<JSON_DATA>[{"scope":"namespace:demo","point_count":2,"values":"1,1","start_time":"2026-01-02T09:00:00Z"}]</JSON_DATA>'
        with self.assertRaises(datadog.DatadogError):
            datadog.namespace_counts(
                "dd", dict(topic="a", subscription="b"), *investigation.window(ITEM)
            )

    @patch("triage.azure.inspect_queue", return_value="Azure · inspected")
    @patch("triage.datadog.namespace_counts", return_value={"orders-test": [1, 2]})
    @patch(
        "triage.datadog.records",
        side_effect=[[], [{"attributes": {"custom.messageId": "private-id"}}], []],
    )
    def test_only_aggregate_evidence(self, records, metrics, peek):
        bus = dict(
            topic="a",
            subscription="b",
            failure_query="failures",
            client_query="clients",
            targets=[dict(namespace="orders-test")],
        )
        available, evidence = investigation.collect(
            CFG, dict(SERVICE, service_bus=bus), ITEM
        )
        self.assertTrue(available)
        self.assertEqual(peek.call_args.args[-1], {"private-id"})
        self.assertNotIn("private-id", str(evidence))
        self.assertEqual(
            [c.args[1] for c in records.call_args_list],
            ["service:checkout", "failures", "clients"],
        )
