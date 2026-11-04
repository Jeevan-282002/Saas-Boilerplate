import uuid

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.subscriptions.models import Plan, Subscription
from apps.subscriptions.quota import quota_registry
from apps.tenants.models import Membership, Tenant

User = get_user_model()


@override_settings(ALLOW_DEFAULT_TENANT=True, ALLOWED_HOSTS=["testserver", "localhost"])
class ContactsAppTests(TestCase):
    databases = "__all__"

    def setUp(self):
        self._initial_db_aliases = set(connections.databases.keys())

        # Admin user
        self.admin_user = User.objects.create_user(
            username="contact_admin",
            password="test-password-123",
            email="admin@example.com",
        )
        # Viewer user
        self.viewer_user = User.objects.create_user(
            username="contact_viewer",
            password="test-password-123",
            email="viewer@example.com",
        )

        # Plan with contacts quota limit = 2
        self.plan = Plan.objects.create(
            code="crm-plan-" + uuid.uuid4().hex[:6],
            name="CRM Plan",
            price=29.00,
            usage_limits={"contacts": 2},
        )

        # Tenant
        self.tenant = Tenant.objects.create(
            name="CRM Tenant",
            slug="crm-tenant-" + uuid.uuid4().hex[:6],
            domain="crm.localhost",
            database_alias="default",
            is_active=True,
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )

        # Subscription
        self.subscription = Subscription.objects.create(
            tenant=self.tenant,
            plan=self.plan,
            status=Subscription.Status.ACTIVE,
            starts_at="2026-01-01T00:00:00Z",
        )

        # Memberships
        Membership.objects.create(
            user=self.admin_user,
            tenant=self.tenant,
            role=Membership.Role.ADMIN,
        )
        Membership.objects.create(
            user=self.viewer_user,
            tenant=self.tenant,
            role=Membership.Role.VIEWER,
        )

        self.client = APIClient()

    def tearDown(self):
        for alias in set(connections.databases.keys()) - self._initial_db_aliases:
            if alias in connections:
                connections[alias].close()
            connections.databases.pop(alias, None)

    def test_admin_can_create_and_list_contacts(self):
        self.client.force_authenticate(self.admin_user)
        response = self.client.post(
            "/api/contacts/",
            {
                "first_name": "Satya",
                "last_name": "Nadella",
                "email": "satya@example.com",
                "company": "Microsoft",
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["first_name"], "Satya")

        list_resp = self.client.get(
            "/api/contacts/",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(list_resp.status_code, 200)
        self.assertEqual(len(list_resp.json()["results"]), 1)

    def test_viewer_blocked_from_creating_contact(self):
        self.client.force_authenticate(self.viewer_user)
        response = self.client.post(
            "/api/contacts/",
            {
                "first_name": "Sundar",
                "last_name": "Pichai",
                "email": "sundar@example.com",
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(response.status_code, 403)
        self.assertIn("Viewers cannot modify contacts", response.json()["detail"])

    def test_contact_quota_enforcement(self):
        self.client.force_authenticate(self.admin_user)

        # 1st contact (limit is 2)
        r1 = self.client.post(
            "/api/contacts/",
            {"first_name": "Contact 1", "email": "c1@example.com"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(r1.status_code, 201)

        # 2nd contact
        r2 = self.client.post(
            "/api/contacts/",
            {"first_name": "Contact 2", "email": "c2@example.com"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(r2.status_code, 201)

        # 3rd contact should be blocked by Quota Engine
        r3 = self.client.post(
            "/api/contacts/",
            {"first_name": "Contact 3", "email": "c3@example.com"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(r3.status_code, 403)
        self.assertIn("contact limit has been reached", r3.json()["detail"])

        # Check quota registry usage reporting
        usage = quota_registry.get_usage(self.subscription, "contacts", tenant_database="default")
        self.assertEqual(usage["used"], 2)
        self.assertEqual(usage["limit"], 2)
        self.assertEqual(usage["remaining"], 0)
