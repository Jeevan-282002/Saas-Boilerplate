import uuid
from io import StringIO
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connections
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.tenants.context import get_tenant_alias, tenant_context, with_tenant
from apps.tenants.models import Tenant
from apps.tenants.provisioning import (
    deprovision_tenant_database,
    deregister_tenant_database,
    register_tenant_database,
)

User = get_user_model()


@override_settings(TENANT_DOMAIN_SUFFIX="localhost")
class TenantLifecycleAndHardeningTests(TestCase):
    databases = "__all__"

    def setUp(self):
        self._initial_db_aliases = set(connections.databases.keys())

    def tearDown(self):
        current_aliases = set(connections.databases.keys())
        for alias in current_aliases - self._initial_db_aliases:
            if alias in connections:
                connections[alias].close()
            connections.databases.pop(alias, None)

    def test_tenant_context_manager_and_decorator(self):
        alias = "tenant_" + uuid.uuid4().hex
        self.assertIsNone(get_tenant_alias())
        with tenant_context(alias):
            self.assertEqual(get_tenant_alias(), alias)
        self.assertIsNone(get_tenant_alias())

        @with_tenant(alias)
        def dummy_job():
            return get_tenant_alias()

        self.assertEqual(dummy_job(), alias)
        self.assertIsNone(get_tenant_alias())

    def test_deregister_tenant_database(self):
        alias = "tenant_" + uuid.uuid4().hex
        register_tenant_database(alias)
        self.assertIn(alias, connections.databases)
        deregister_tenant_database(alias)
        self.assertNotIn(alias, connections.databases)

    @override_settings(TENANT_DATABASE_ADMIN_URL="postgresql://test:test@localhost:5432/postgres")
    @patch("apps.tenants.provisioning.psycopg.connect")
    def test_deprovision_tenant_database(self, mock_connect):
        mock_conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = mock_conn

        alias = "tenant_" + uuid.uuid4().hex
        tenant = Tenant.objects.create(
            name="Deprovision Corp",
            slug="deprovision-corp",
            domain="deprovision.localhost",
            database_alias=alias,
            is_active=True,
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )
        register_tenant_database(alias)
        self.assertIn(alias, connections.databases)

        deprovision_tenant_database(tenant)

        self.assertNotIn(alias, connections.databases)
        tenant.refresh_from_db()
        self.assertEqual(tenant.provisioning_status, "deprovisioned")
        self.assertTrue(mock_conn.execute.called)

    def test_suspended_tenant_middleware_rejection(self):
        user = User.objects.create_user(username="susp_user", password="p")
        tenant = Tenant.objects.create(
            name="Suspended Corp",
            slug="suspended-corp",
            domain="suspended.localhost",
            database_alias="tenant_" + uuid.uuid4().hex,
            is_active=False,
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )
        client = APIClient()
        client.force_authenticate(user)
        response = client.get("/api/members/", HTTP_X_ORGANIZATION=tenant.slug)
        self.assertEqual(response.status_code, 403)
        self.assertIn("active", response.json()["detail"].lower())

    def test_unready_tenant_middleware_rejection(self):
        user = User.objects.create_user(username="pending_user", password="p")
        tenant = Tenant.objects.create(
            name="Pending Corp",
            slug="pending-corp",
            domain="pending.localhost",
            database_alias="tenant_" + uuid.uuid4().hex,
            is_active=True,
            provisioning_status=Tenant.ProvisioningStatus.PENDING,
        )
        client = APIClient()
        client.force_authenticate(user)
        response = client.get("/api/members/", HTTP_X_ORGANIZATION=tenant.slug)
        self.assertEqual(response.status_code, 403)
        self.assertIn("provisioned", response.json()["detail"].lower())

    def test_migrate_tenants_plan_command(self):
        Tenant.objects.create(
            name="Test Corp",
            slug="test-corp",
            domain="testcorp.localhost",
            database_alias="tenant_" + uuid.uuid4().hex,
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )
        out = StringIO()
        call_command("migrate_tenants", plan=True, continue_on_error=True, stdout=out)
        self.assertIn("Tenant Database Migrations", out.getvalue())
