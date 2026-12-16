import uuid

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TestCase, override_settings
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from apps.crm.permissions import validate_org_member_id
from apps.subscriptions.models import Plan, Subscription
from apps.subscriptions.quota import quota_registry
from apps.tenants.models import AuditLog, Membership, Tenant

User = get_user_model()


@override_settings(ALLOW_DEFAULT_TENANT=True, ALLOWED_HOSTS=["testserver", "localhost"])
class CRMFoundationTests(TestCase):
    databases = "__all__"

    def setUp(self):
        self._initial_db_aliases = set(connections.databases.keys())
        self.owner = User.objects.create_user(
            username="crm_owner_" + uuid.uuid4().hex[:6],
            email="owner@crm.local",
            password="test-password-123",
        )
        self.member = User.objects.create_user(
            username="crm_member_" + uuid.uuid4().hex[:6],
            email="member@crm.local",
            password="test-password-123",
        )
        self.viewer = User.objects.create_user(
            username="crm_viewer_" + uuid.uuid4().hex[:6],
            email="viewer@crm.local",
            password="test-password-123",
        )
        self.outsider = User.objects.create_user(
            username="crm_outsider_" + uuid.uuid4().hex[:6],
            email="outsider@crm.local",
            password="test-password-123",
        )

        self.plan = Plan.objects.create(
            code="crm-found-" + uuid.uuid4().hex[:6],
            name="CRM Foundation Plan",
            price=29.00,
            usage_limits={"contacts": 100, "companies": 50, "leads": 50, "deals": 50},
        )
        self.tenant = Tenant.objects.create(
            name="CRM Foundation Org",
            slug="crm-found-org-" + uuid.uuid4().hex[:6],
            domain="crm-found.localhost",
            database_alias="default",
            is_active=True,
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )
        self.subscription = Subscription.objects.create(
            tenant=self.tenant,
            plan=self.plan,
            status=Subscription.Status.ACTIVE,
            starts_at="2026-01-01T00:00:00Z",
        )
        Membership.objects.create(user=self.owner, tenant=self.tenant, role=Membership.Role.OWNER)
        Membership.objects.create(user=self.member, tenant=self.tenant, role=Membership.Role.MEMBER)
        Membership.objects.create(user=self.viewer, tenant=self.tenant, role=Membership.Role.VIEWER)
        self.client = APIClient()

    def tearDown(self):
        for alias in set(connections.databases.keys()) - self._initial_db_aliases:
            if alias in connections:
                connections[alias].close()
            connections.databases.pop(alias, None)

    def test_crm_quotas_registered(self):
        for key in ("contacts", "companies", "leads", "deals"):
            self.assertTrue(quota_registry.is_registered(key), f"Expected quota key {key}")

    def test_crm_settings_rbac_and_audit(self):
        # Unauthenticated rejected
        unauth = self.client.get("/api/crm/settings/", HTTP_X_ORGANIZATION=self.tenant.slug)
        self.assertEqual(unauth.status_code, 401)

        # Outsider rejected
        self.client.force_authenticate(self.outsider)
        outsider_resp = self.client.get(
            "/api/crm/settings/",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(outsider_resp.status_code, 403)

        # Viewer & Member can read settings (auto-created idempotently)
        self.client.force_authenticate(self.viewer)
        viewer_get = self.client.get(
            "/api/crm/settings/",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(viewer_get.status_code, 200)
        self.assertEqual(viewer_get.json()["default_currency"], "USD")

        viewer_patch = self.client.patch(
            "/api/crm/settings/",
            {"default_currency": "EUR"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(viewer_patch.status_code, 403)

        self.client.force_authenticate(self.member)
        member_patch = self.client.patch(
            "/api/crm/settings/",
            {"default_currency": "EUR"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(member_patch.status_code, 403)

        # Owner updates settings cleanly
        self.client.force_authenticate(self.owner)
        owner_patch = self.client.patch(
            "/api/crm/settings/",
            {"default_currency": "eur", "fiscal_year_start_month": 4, "stale_deal_days": 45},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(owner_patch.status_code, 200)
        self.assertEqual(owner_patch.json()["default_currency"], "EUR")
        self.assertEqual(owner_patch.json()["fiscal_year_start_month"], 4)
        self.assertTrue(
            AuditLog.objects.filter(tenant=self.tenant, action="crm.settings.updated").exists()
        )

        # Invalid currency code rejected
        bad_patch = self.client.patch(
            "/api/crm/settings/",
            {"default_currency": "123"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(bad_patch.status_code, 400)

    def test_validate_org_member_id_rejects_outsider(self):
        self.assertEqual(validate_org_member_id(self.tenant, self.member.pk), self.member.pk)
        with self.assertRaises(ValidationError):
            validate_org_member_id(self.tenant, self.outsider.pk)

    def test_crm_portal_shell_renders(self):
        response = self.client.get("/crm/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "SaaSForge CRM")
