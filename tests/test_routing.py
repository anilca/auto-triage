import unittest
from unittest.mock import Mock, patch

from triage.analysis import matching_services, snippets


class RoutingTests(unittest.TestCase):
    def test_title_before_notification_target(self):
        services = [{"keywords": ["worker"]}, {"keywords": ["orders"]}]
        self.assertEqual(
            matching_services(services, "Worker timeout\nNotify @orders", True),
            services[:1],
        )
        self.assertEqual(
            matching_services(services, "Monitor\norders", True), services[1:]
        )

    def test_nested_alias_and_distinct_mentions(self):
        services = [{"keywords": ["orders", "app-orders"]}, {"keywords": ["orders-ui"]}]
        self.assertEqual(matching_services(services, "orders-ui", False), services[1:])
        self.assertEqual(
            matching_services(services, "orders-ui and orders", False), services
        )

    @patch("triage.analysis.subprocess.run")
    def test_multiple_repositories(self, run):
        run.return_value = Mock(returncode=0, stdout=b"1\n2\n3\n4\n5\n")
        results = snippets(["."] * 9, "worker")
        self.assertEqual(len(results), 24)
        self.assertTrue(all(hit.endswith("/1") for hit in results[:9]))
