import json
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from triage import datadog as dd
from triage import diagnostics as diag

START = datetime.fromisoformat("2026-01-02T10:00:00Z")
END = START + timedelta(minutes=15)
SERVICE = dict(
    name="checkout", datadog_mcp="dd", datadog_query="service:checkout status:error"
)


def table(fmt, rows):
    return f"<count>{len(rows)}</count><{fmt}_DATA>{json.dumps(rows)}</{fmt}_DATA>"


class DiagnosticsTests(unittest.TestCase):
    def test_tool_allowlist(self):
        for tool in ("edit_monitor", "send_message", "search_datadog_logs,other"):
            with self.assertRaises(dd.DatadogError):
                dd.command("dd", tool)
            with self.assertRaises(dd.DatadogError):
                dd.search(None, "dd", {}, tool)

    @patch("triage.datadog.invoke")
    def test_trace_scoping_and_redaction(self, invoke):
        span = dict(
            start_time=START.isoformat(),
            end_time=END.isoformat(),
            service="proxy",
            name="http.client",
            duration_ms=30000,
            meta={
                "http.status_code": "504",
                "http.url": "private",
                "http.host": "checkout",
            },
        )
        invoke.return_value = table(
            "YAML",
            [span, dict(span, end_time=(END + timedelta(seconds=1)).isoformat())],
        )
        result = diag.trace("dd", "abc", START, END)
        self.assertEqual(len(result), 1)
        self.assertNotIn("private", str(result))
        self.assertIn("504", str(result))

    @patch("triage.datadog.invoke")
    def test_events(self, invoke):
        invoke.return_value = table(
            "JSON",
            [
                dict(
                    title="Pod ns/app-1: Killing",
                    timestamp=START.isoformat(),
                    message="private",
                )
            ],
        )
        result = diag.events("dd", "app", {})
        self.assertIn("10:00:00 Killing ns/app-1", result)
        self.assertNotIn("private", result)

    @patch("triage.diagnostics.events", return_value="Kubernetes · no matches")
    @patch("triage.diagnostics.trace", return_value=[])
    @patch(
        "triage.diagnostics.spans",
        return_value=([dict(trace_id=str(i)) for i in range(1, 20)], "sample"),
    )
    def test_fallback_and_limit(self, spans, trace, events):
        result = diag.investigate(
            SERVICE, START, END, [{"trace_id": "* OR service:*"}], lambda _, fn: fn()
        )
        self.assertIn("no direct log ID join", str(result))
        self.assertEqual(trace.call_count, 4)
        trace.reset_mock()
        diag.investigate(
            SERVICE, START, END, [dict(trace_id="abc")] * 2, lambda _, fn: fn()
        )
        trace.assert_called_once_with("dd", "abc", START, END)

    @patch("triage.datadog.invoke")
    def test_empty_and_malformed(self, invoke):
        self.assertEqual(diag.table("<count>0</count>", "JSON"), ([], 0))
        with self.assertRaises(dd.DatadogError):
            diag.table("<count>10</count>", "JSON")
        invoke.return_value = table(
            "JSON", [dict(start_time=START.isoformat(), values="2,,1", point_count=3)]
        )
        with self.assertRaises(dd.DatadogError):
            diag.replicas("dd", "app", {})

    @patch("triage.diagnostics.events", return_value="Kubernetes · no matches")
    @patch(
        "triage.diagnostics.trace",
        return_value=[(("proxy", "client", "502", "api"), START, 1)],
    )
    @patch("triage.diagnostics.spans", return_value=([], "sample"))
    @patch("triage.datadog.records")
    def test_gateway_join_and_local_links(self, records, spans, trace, events):
        records.return_value = [
            dict(
                trace_id="abc",
                attributes={
                    "custom.ServiceName": "checkout@cluster",
                    "custom.DownstreamStatus": 502,
                    "custom.ServiceAddr": "server:8080",
                },
            ),
            dict(trace_id="def", attributes={"custom.ServiceName": "unrelated"}),
        ]
        svc = dict(SERVICE, gateway_query="service:proxy", trace_site="datadoghq.eu")
        result = diag.investigate(
            svc, START, END, [dict(trace_id="abc")], lambda _, fn: fn()
        )
        self.assertIn("checkout / server:8080 / 502", str(result))
        self.assertNotIn("unrelated", str(result))
        self.assertIn("https://app.datadoghq.eu/apm/trace/abc", result)
        svc["trace_site"] = "datadoghq.eu.invalid"
        result = diag.investigate(
            svc, START, END, [dict(trace_id="abc")], lambda _, fn: fn()
        )
        self.assertNotIn("https://", str(result))

    @patch("triage.analysis.structured")
    @patch("triage.investigation.collect")
    def test_links_excluded_from_prompt(self, collect, model):
        from triage.analysis import AlertDraft, local_alert

        url = "https://app.datadoghq.eu/apm/trace/abc"
        collect.return_value = True, ["APM · Sample", url]
        model.return_value = AlertDraft(
            draft="A timeout occurred.", reason="Unknown cause."
        )
        result = local_alert({}, {"body": "Alert"}, [SERVICE])
        self.assertIn(url, result[-1])
        self.assertNotIn(url, str(model.call_args))
