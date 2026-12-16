import os
import tempfile
import uuid

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from apps.contacts.models import Contact
from apps.crm.models import Company, Deal
from apps.crm.services import ensure_default_pipeline_stages
from apps.subscriptions.models import Plan, Subscription
from apps.tenants.models import Membership, Tenant

User = get_user_model()


class MultiTenantDatabaseIsolationTests(TransactionTestCase):
    databases = {"default", "tenant_iso_a", "tenant_iso_b"}

    @classmethod
    def setUpClass(cls):
        cls._temp_dir = tempfile.TemporaryDirectory()
        for alias in ("tenant_iso_a", "tenant_iso_b"):
            db_file = os.path.join(cls._temp_dir.name, f"{alias}.sqlite3")
            base_cfg = dict(connections.databases["default"])
            base_cfg["ENGINE"] = "django.db.backends.sqlite3"
            base_cfg["NAME"] = db_file
            base_cfg["TEST"] = {"MIRROR": None}
            connections.databases[alias] = base_cfg
        super().setUpClass()
        for alias in ("tenant_iso_a", "tenant_iso_b"):
            call_command("migrate", database=alias, verbosity=0, interactive=False)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        for alias in ("tenant_iso_a", "tenant_iso_b"):
            if alias in connections:
                connections[alias].close()
            connections.databases.pop(alias, None)
        cls._temp_dir.cleanup()

    def setUp(self):
        self.user_a = User.objects.create_user(
            username="iso_user_a_" + uuid.uuid4().hex[:6],
            email="a@iso.local",
            password="test-password-123",
        )
        self.user_b = User.objects.create_user(
            username="iso_user_b_" + uuid.uuid4().hex[:6],
            email="b@iso.local",
            password="test-password-123",
        )
        self.plan = Plan.objects.create(
            code="iso-plan-" + uuid.uuid4().hex[:6],
            name="Iso Plan",
            price=29.00,
        )
        self.tenant_a = Tenant.objects.create(
            name="Org Alpha",
            slug="org-alpha-" + uuid.uuid4().hex[:6],
            domain="alpha.iso.localhost",
            database_alias="tenant_iso_a",
            is_active=True,
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )
        self.tenant_b = Tenant.objects.create(
            name="Org Beta",
            slug="org-beta-" + uuid.uuid4().hex[:6],
            domain="beta.iso.localhost",
            database_alias="tenant_iso_b",
            is_active=True,
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )
        Subscription.objects.create(
            tenant=self.tenant_a,
            plan=self.plan,
            status=Subscription.Status.ACTIVE,
            starts_at="2026-01-01T00:00:00Z",
        )
        Subscription.objects.create(
            tenant=self.tenant_b,
            plan=self.plan,
            status=Subscription.Status.ACTIVE,
            starts_at="2026-01-01T00:00:00Z",
        )
        Membership.objects.create(
            user=self.user_a, tenant=self.tenant_a, role=Membership.Role.OWNER
        )
        Membership.objects.create(
            user=self.user_b, tenant=self.tenant_b, role=Membership.Role.OWNER
        )
        self.client = APIClient()

    def test_strict_cross_tenant_database_isolation(self):
        # Populate Tenant A via API
        self.client.force_authenticate(self.user_a)
        comp_a = self.client.post(
            "/api/crm/companies/",
            {"name": "Alpha Secret Corp", "domain": "alpha-secret.io"},
            HTTP_X_ORGANIZATION=self.tenant_a.slug,
            format="json",
        )
        self.assertEqual(comp_a.status_code, 201)
        comp_a_id = comp_a.json()["id"]

        contact_a = self.client.post(
            "/api/crm/contacts/",
            {
                "first_name": "Secret",
                "last_name": "Agent",
                "email": "secret@alpha.io",
                "company_profile": comp_a_id,
            },
            HTTP_X_ORGANIZATION=self.tenant_a.slug,
            format="json",
        )
        self.assertEqual(contact_a.status_code, 201)
        contact_a_id = contact_a.json()["id"]

        stages_a = self.client.get(
            "/api/crm/stages/",
            HTTP_X_ORGANIZATION=self.tenant_a.slug,
        ).json()
        deal_a = self.client.post(
            "/api/crm/deals/",
            {
                "title": "Top Secret Acquisition",
                "company": comp_a_id,
                "primary_contact": contact_a_id,
                "stage": stages_a[0]["id"],
                "amount": "99000.00",
            },
            HTTP_X_ORGANIZATION=self.tenant_a.slug,
            format="json",
        )
        self.assertEqual(deal_a.status_code, 201)
        deal_a_id = deal_a.json()["id"]

        # DB level check: Tenant A DB has 1 Company/Contact/Deal; Tenant B DB has 0
        self.assertEqual(Company.objects.using("tenant_iso_a").count(), 1)
        self.assertEqual(Company.objects.using("tenant_iso_b").count(), 0)
        self.assertEqual(Contact.objects.using("tenant_iso_a").count(), 1)
        self.assertEqual(Contact.objects.using("tenant_iso_b").count(), 0)
        self.assertEqual(Deal.objects.using("tenant_iso_a").count(), 1)
        self.assertEqual(Deal.objects.using("tenant_iso_b").count(), 0)

        # Tenant B cannot read, list, search, or access Tenant A IDs via API
        self.client.force_authenticate(self.user_b)
        self.assertEqual(
            self.client.get(
                "/api/crm/companies/", HTTP_X_ORGANIZATION=self.tenant_b.slug
            ).json()["count"],
            0,
        )
        self.assertEqual(
            self.client.get(
                "/api/crm/contacts/", HTTP_X_ORGANIZATION=self.tenant_b.slug
            ).json()["count"],
            0,
        )
        self.assertEqual(
            self.client.get(
                "/api/crm/deals/", HTTP_X_ORGANIZATION=self.tenant_b.slug
            ).json()["count"],
            0,
        )
        for endpoint in (
            f"/api/crm/companies/{comp_a_id}/",
            f"/api/crm/contacts/{contact_a_id}/",
            f"/api/crm/deals/{deal_a_id}/",
        ):
            self.assertEqual(
                self.client.get(endpoint, HTTP_X_ORGANIZATION=self.tenant_b.slug).status_code,
                404,
            )

        # Tenant B cannot inject Tenant A's user_a ID as owner_id
        spoof = self.client.post(
            "/api/crm/companies/",
            {"name": "Beta Corp", "owner_id": self.user_a.pk},
            HTTP_X_ORGANIZATION=self.tenant_b.slug,
            format="json",
        )
        self.assertEqual(spoof.status_code, 400)


@override_settings(ALLOW_DEFAULT_TENANT=True, ALLOWED_HOSTS=["testserver", "localhost"])
class CRMRbacSchemaAndPerformanceTests(TestCase):
    databases = "__all__"

    def setUp(self):
        self._initial_db_aliases = set(connections.databases.keys())
        self.owner = User.objects.create_user(
            username="sec_owner_" + uuid.uuid4().hex[:6],
            email="owner@sec.local",
            password="test-password-123",
        )
        self.member = User.objects.create_user(
            username="sec_member_" + uuid.uuid4().hex[:6],
            email="member@sec.local",
            password="test-password-123",
        )
        self.viewer = User.objects.create_user(
            username="sec_viewer_" + uuid.uuid4().hex[:6],
            email="viewer@sec.local",
            password="test-password-123",
        )
        self.plan = Plan.objects.create(
            code="sec-plan-" + uuid.uuid4().hex[:6],
            name="Sec Plan",
            price=29.00,
        )
        self.tenant = Tenant.objects.create(
            name="Sec Org",
            slug="sec-org-" + uuid.uuid4().hex[:6],
            domain="sec-org.localhost",
            database_alias="default",
            is_active=True,
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )
        Subscription.objects.create(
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

    def test_openapi_schema_includes_crm_endpoints(self):
        self.client.force_authenticate(self.owner)
        schema_resp = self.client.get("/api/schema/?format=json")
        self.assertEqual(schema_resp.status_code, 200)
        body = schema_resp.content.decode("utf-8")
        self.assertIn("/api/crm/deals/", body)
        self.assertIn("/api/crm/leads/", body)
        self.assertIn("/api/crm/dashboard/", body)

        docs_resp = self.client.get("/api/docs/")
        self.assertEqual(docs_resp.status_code, 200)

    def test_batched_user_resolution_avoids_n_plus_one(self):
        stages = ensure_default_pipeline_stages("default")
        comp = Company.objects.create(name="Batch Corp", owner_id=self.owner.pk)
        for i in range(12):
            owner_id = self.owner.pk if i % 2 == 0 else self.member.pk
            Deal.objects.create(
                title=f"Deal {i}",
                company=comp,
                stage=stages[0],
                amount="1000.00",
                owner_id=owner_id,
                assigned_to_id=self.member.pk,
            )

        self.client.force_authenticate(self.member)
        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.get("/api/crm/deals/", HTTP_X_ORGANIZATION=self.tenant.slug)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["count"], 12)
        self.assertLessEqual(len(ctx.captured_queries), 8)
