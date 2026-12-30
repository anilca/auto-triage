import json
import unittest
from unittest.mock import Mock, patch

from triage.analysis import logs
from triage.datadog import TOOL, DatadogError, command, parse, search

META = "<displayed_items>1</displayed_items><count>1</count>"
STAMP = "2026-01-02T10:00:00Z"


class DatadogTests(unittest.TestCase):
    def test_tables(self):
        for table in [
            "<TSV_DATA>timestamp\tmessage\n" + STAMP + "\tfailure</TSV_DATA>",
            '<YAML_DATA>- timestamp: "' + STAMP + '"\n  message: failure</YAML_DATA>',
        ]:
            self.assertEqual(parse(META + table)[0]["message"], "failure")
        for invalid in [
            META,
            META.replace("<count>1", "<count>2") + table,
            META + "<YAML_DATA>[]</YAML_DATA>",
        ]:
            with self.assertRaises(DatadogError):
                parse(invalid)

    @patch("triage.datadog.subprocess.run")
    def test_connector(self, run):
        server = dict(
            name="dd",
            transport=dict(
                type="streamable_http", url="https://mcp.datadoghq.eu/v1/mcp"
            ),
            auth_status="o_auth",
            enabled=True,
        )
        run.return_value = Mock(
            returncode=0,
            stdout=json.dumps(
                [server, dict(name="other", transport=dict(type="stdio"))]
            ),
        )
        config = command("dd")[-1]
        self.assertIn('enabled_tools=["search_datadog_logs"]', config)
        self.assertIn("enabled=false", config)
        server["transport"]["url"] = "https://example.org/v1/mcp"
        run.return_value.stdout = json.dumps([server])
        with self.assertRaises(DatadogError):
            command("dd")

    @patch("triage.datadog.call")
    def test_reject_other_tools(self, rpc):
        rpc.side_effect = [
            {},
            dict(data=[dict(name="dd", tools={TOOL: {}, "write": {}})]),
        ]
        with self.assertRaises(DatadogError):
            search(Mock(), "dd", {})
        self.assertEqual(rpc.call_count, 2)

    @patch("triage.datadog.call")
    def test_only_search(self, rpc):
        rpc.side_effect = [
            {},
            dict(data=[dict(name="dd", tools={TOOL: {}})]),
            dict(thread=dict(id="id")),
            dict(content=[dict(text="ok")]),
        ]
        self.assertEqual(search(Mock(), "dd", {}), "ok")
        self.assertEqual(rpc.call_args.args[3]["tool"], TOOL)
        self.assertEqual(
            rpc.call_args_list[2].args[3],
            dict(permissions=":read-only", ephemeral=True),
        )

    @patch("triage.analysis.requests.get")
    @patch("triage.datadog.fetch")
    def test_no_fallback(self, fetch, get):
        fetch.side_effect = DatadogError()
        with self.assertRaises(DatadogError):
            logs(dict(datadog_mcp="dd", datadog_query="service:test"), STAMP)
        get.assert_not_called()
