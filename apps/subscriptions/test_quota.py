from unittest.mock import MagicMock

from django.test import SimpleTestCase
from rest_framework.exceptions import PermissionDenied

from apps.subscriptions.quota import QuotaRegistry


class QuotaEngineTests(SimpleTestCase):
    def setUp(self):
        self.registry = QuotaRegistry()

    def test_custom_resource_registration_and_usage(self):
        # Register a custom quota resource e.g. "storage_gb"
        self.registry.register(
            "storage_gb",
            counter=lambda sub, db: 42,
            limit_key="storage",
        )
        self.assertTrue(self.registry.is_registered("storage_gb"))

        # Mock subscription and plan
        sub = MagicMock()
        sub.plan.usage_limits = {"storage": 50}

        usage = self.registry.get_usage(sub, "storage_gb")
        self.assertEqual(usage["used"], 42)
        self.assertEqual(usage["limit"], 50)
        self.assertEqual(usage["remaining"], 8)

    def test_enforce_quota_within_limit(self):
        self.registry.register(
            "documents",
            counter=lambda sub, db: 10,
            limit_key="documents",
        )
        sub = MagicMock()
        sub.plan.usage_limits = {"documents": 20}

        # Should not raise
        self.registry.enforce(sub, "documents", increment=1)
        self.assertTrue(self.registry.check_quota(sub, "documents", increment=1))

    def test_enforce_quota_exceeded(self):
        self.registry.register(
            "documents",
            counter=lambda sub, db: 20,
            limit_key="documents",
        )
        sub = MagicMock()
        sub.plan.usage_limits = {"documents": 20}

        self.assertFalse(self.registry.check_quota(sub, "documents", increment=1))
        with self.assertRaises(PermissionDenied) as ctx:
            self.registry.enforce(sub, "documents", increment=1)
        self.assertIn("document limit has been reached", str(ctx.exception))

    def test_unlimited_resource_allows_any_usage(self):
        self.registry.register(
            "api_calls",
            counter=lambda sub, db: 999999,
            limit_key="api_calls",
        )
        sub = MagicMock()
        sub.plan.usage_limits = {"api_calls": None}

        usage = self.registry.get_usage(sub, "api_calls")
        self.assertEqual(usage["used"], 999999)
        self.assertIsNone(usage["limit"])
        self.assertIsNone(usage["remaining"])
        self.assertTrue(self.registry.check_quota(sub, "api_calls", increment=5000))
        # Enforce should not raise
        self.registry.enforce(sub, "api_calls", increment=5000)

    def test_unregister_resource(self):
        self.registry.register("temp_metric", counter=lambda s, d: 5)
        self.assertTrue(self.registry.is_registered("temp_metric"))
        self.registry.unregister("temp_metric")
        self.assertFalse(self.registry.is_registered("temp_metric"))
