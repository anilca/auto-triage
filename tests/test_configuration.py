import os
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from triage.__main__ import load_credentials
from triage.investigation import collect


@patch.dict(os.environ, {}, clear=True)
class ConfigurationTests(unittest.TestCase):
    @patch("triage.__main__.dotenv_values")
    def test_example_and_connectors_need_no_credentials_file(self, read):
        example = Path(__file__).resolve().parents[1] / "config.example.toml"
        cfg = tomllib.loads(example.read_text())
        self.assertEqual(cfg["provider"], "codex")
        self.assertTrue(cfg["approval_only"])
        self.assertTrue(cfg["watch_mentions"])
        self.assertFalse(cfg["auto_reply"])
        load_credentials(cfg)
        cfg.update(
            jira_mcp="tickets",
            confluence_mcp="docs",
            services=[dict(datadog_mcp="monitor", datadog_query="service:example")],
        )
        load_credentials(cfg)
        read.assert_not_called()

    @patch("triage.__main__.dotenv_values")
    def test_only_enabled_credentials_loaded_and_shell_wins(self, read):
        read.return_value = dict(
            OPENAI_API_KEY="api",
            MS_CLIENT_ID="graph",
            DD_API_KEY="file",
            DD_APP_KEY="app",
            APPINSIGHTS_TOKEN="token",
            OTHER="unused",
        )
        os.environ["DD_API_KEY"] = "shell"
        load_credentials(
            dict(
                provider="codex",
                services=[dict(datadog_query="service:example", app_id="example")],
            ),
            graph=True,
        )
        self.assertEqual(
            dict(os.environ),
            dict(
                DD_API_KEY="shell",
                DD_APP_KEY="app",
                MS_CLIENT_ID="graph",
                APPINSIGHTS_TOKEN="token",
            ),
        )

    @patch("triage.__main__.dotenv_values")
    def test_legacy_api_mode(self, read):
        read.return_value = dict(OPENAI_API_KEY="api", MS_CLIENT_ID="graph")
        load_credentials({})
        self.assertEqual(dict(os.environ), dict(OPENAI_API_KEY="api"))

    @patch("triage.datadog.records")
    def test_missing_connector_does_not_run_an_invalid_alert_query(self, records):
        available, evidence = collect(
            {},
            dict(name="example", sources=[], datadog_query="service:example"),
            dict(created="2026-01-02T10:00:00Z", body="Timeout"),
        )
        self.assertFalse(available)
        self.assertIn("requires datadog_mcp", " ".join(evidence))
        records.assert_not_called()
