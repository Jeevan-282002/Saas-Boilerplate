import uuid

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.contacts.models import Contact
from apps.crm.models import Company, Lead
from apps.subscriptions.models import Plan, Subscription
from apps.tenants.models import AuditLog, Membership, Tenant

User = get_user_model()


@override_settings(ALLOW_DEFAULT_TENANT=True, ALLOWED_HOSTS=["testserver", "localhost"])
class ContactsCompaniesLeadsTests(TestCase):
    databases = "__all__"

    def setUp(self):
        self._initial_db_aliases = set(connections.databases.keys())
        self.owner = User.objects.create_user(
            username="cl_owner_" + uuid.uuid4().hex[:6],
            email="owner@cl.local",
            password="test-password-123",
        )
        self.member = User.objects.create_user(
            username="cl_member_" + uuid.uuid4().hex[:6],
            email="member@cl.local",
            password="test-password-123",
        )
        self.viewer = User.objects.create_user(
            username="cl_viewer_" + uuid.uuid4().hex[:6],
            email="viewer@cl.local",
            password="test-password-123",
        )
        self.outsider = User.objects.create_user(
            username="cl_outsider_" + uuid.uuid4().hex[:6],
            email="outsider@cl.local",
            password="test-password-123",
        )

        self.plan = Plan.objects.create(
            code="cl-plan-" + uuid.uuid4().hex[:6],
            name="CL Plan",
            price=29.00,
            usage_limits={"contacts": 10, "companies": 2, "leads": 10},
        )
        self.tenant = Tenant.objects.create(
            name="CL Org",
            slug="cl-org-" + uuid.uuid4().hex[:6],
            domain="cl-org.localhost",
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

    def test_company_crud_duplicate_guard_and_quota(self):
        self.client.force_authenticate(self.member)
        resp1 = self.client.post(
            "/api/crm/companies/",
            {"name": "Acme Corp", "domain": "ACME.COM", "industry": "SaaS"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(resp1.status_code, 201)
        self.assertEqual(resp1.json()["domain"], "acme.com")

        # Duplicate domain blocked
        dup_resp = self.client.post(
            "/api/crm/companies/",
            {"name": "Acme Copy", "domain": "acme.com"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(dup_resp.status_code, 400)

        # Second distinct company succeeds (quota = 2)
        resp2 = self.client.post(
            "/api/crm/companies/",
            {"name": "Beta Labs", "domain": "betalabs.io"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(resp2.status_code, 201)

        # Third exceeds quota
        resp3 = self.client.post(
            "/api/crm/companies/",
            {"name": "Gamma Inc", "domain": "gamma.io"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(resp3.status_code, 403)

    def test_contact_company_link_duplicate_email_and_spoof_guard(self):
        company = Company.objects.create(name="Globex", domain="globex.io", owner_id=self.owner.pk)
        self.client.force_authenticate(self.member)

        res = self.client.post(
            "/api/crm/contacts/",
            {
                "first_name": "Hank",
                "last_name": "Scorpio",
                "email": "HANK@GLOBEX.IO",
                "company_profile": company.pk,
                "job_title": "CEO",
                "lifecycle_stage": "customer",
                "tags": ["vip", "enterprise"],
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        data = res.json()
        self.assertEqual(data["email"], "hank@globex.io")
        self.assertEqual(data["company"], "Globex")
        self.assertEqual(data["company_profile_detail"]["name"], "Globex")

        # Duplicate email prevented when enable_duplicate_email_check is True
        dup = self.client.post(
            "/api/crm/contacts/",
            {"first_name": "Henry", "email": "hank@globex.io"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(dup.status_code, 400)

        # Cross-tenant owner_id rejected
        spoof = self.client.post(
            "/api/crm/contacts/",
            {
                "first_name": "Bad",
                "email": "bad@globex.io",
                "owner_id": self.outsider.pk,
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(spoof.status_code, 400)

        # Company contacts action returns linked contact
        comp_contacts = self.client.get(
            f"/api/crm/companies/{company.pk}/contacts/",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(comp_contacts.status_code, 200)
        self.assertEqual(comp_contacts.json()["count"], 1)

    def test_lead_scoring_filters_and_atomic_conversion(self):
        self.client.force_authenticate(self.member)
        lead_resp = self.client.post(
            "/api/crm/leads/",
            {
                "first_name": "Ada",
                "last_name": "Lovelace",
                "email": "ada@analytical.io",
                "company_name": "Analytical Engine Ltd",
                "job_title": "CTO",
                "source": "referral",
                "score": 88,
                "estimated_value": "15000.00",
                "assigned_to_id": self.member.pk,
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(lead_resp.status_code, 201)
        lead_id = lead_resp.json()["id"]

        # Filter by score__gte
        high_score = self.client.get(
            "/api/crm/leads/?score__gte=80",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(high_score.status_code, 200)
        self.assertEqual(high_score.json()["count"], 1)

        # Convert lead
        conv = self.client.post(
            f"/api/crm/leads/{lead_id}/convert/",
            {"create_company": True},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(conv.status_code, 200)
        payload = conv.json()
        self.assertEqual(payload["lead"]["status"], Lead.Status.CONVERTED)
        self.assertIsNotNone(payload["contact_id"])
        self.assertIsNotNone(payload["company_id"])
        self.assertTrue(
            Contact.objects.filter(pk=payload["contact_id"], email="ada@analytical.io").exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(tenant=self.tenant, action="crm.lead.converted").exists()
        )

        # Double conversion blocked
        dup_conv = self.client.post(
            f"/api/crm/leads/{lead_id}/convert/",
            {"create_company": True},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(dup_conv.status_code, 400)

    def test_viewer_blocked_from_writing_crm_entities(self):
        self.client.force_authenticate(self.viewer)
        for url, payload in [
            ("/api/crm/companies/", {"name": "Blocked Corp"}),
            ("/api/crm/contacts/", {"first_name": "Blocked"}),
            ("/api/crm/leads/", {"first_name": "BlockedLead"}),
        ]:
            resp = self.client.post(
                url,
                payload,
                HTTP_X_ORGANIZATION=self.tenant.slug,
                format="json",
            )
            self.assertEqual(resp.status_code, 403)
