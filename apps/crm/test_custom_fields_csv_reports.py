import uuid

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.contacts.models import Contact
from apps.crm.models import Activity, Company, Deal, Lead, PipelineStage
from apps.crm.services import ensure_default_pipeline_stages
from apps.subscriptions.models import Plan, Subscription
from apps.tenants.models import Membership, Tenant

User = get_user_model()


@override_settings(ALLOW_DEFAULT_TENANT=True, ALLOWED_HOSTS=["testserver", "localhost"])
class CustomFieldsCsvReportsTests(TestCase):
    databases = "__all__"

    def setUp(self):
        self._initial_db_aliases = set(connections.databases.keys())
        self.owner = User.objects.create_user(
            username="rep_owner_" + uuid.uuid4().hex[:6],
            email="owner@rep.local",
            password="test-password-123",
        )
        self.member = User.objects.create_user(
            username="rep_member_" + uuid.uuid4().hex[:6],
            email="member@rep.local",
            password="test-password-123",
        )
        self.plan = Plan.objects.create(
            code="rep-plan-" + uuid.uuid4().hex[:6],
            name="Rep Plan",
            price=29.00,
        )
        self.tenant = Tenant.objects.create(
            name="Rep Org",
            slug="rep-org-" + uuid.uuid4().hex[:6],
            domain="rep-org.localhost",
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
        self.client = APIClient()

    def tearDown(self):
        for alias in set(connections.databases.keys()) - self._initial_db_aliases:
            if alias in connections:
                connections[alias].close()
            connections.databases.pop(alias, None)

    def test_custom_field_definition_and_strict_entity_validation(self):
        # Member cannot define custom fields; Owner can
        self.client.force_authenticate(self.member)
        denied = self.client.post(
            "/api/crm/custom-fields/",
            {
                "entity_type": "contact",
                "label": "Region",
                "field_type": "select",
                "options": ["US"],
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(denied.status_code, 403)

        self.client.force_authenticate(self.owner)
        cf_select = self.client.post(
            "/api/crm/custom-fields/",
            {
                "entity_type": "contact",
                "label": "Region",
                "field_type": "select",
                "options": ["NA", "EMEA", "APAC"],
                "is_required": True,
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(cf_select.status_code, 201)
        self.assertEqual(cf_select.json()["key"], "region")

        cf_num = self.client.post(
            "/api/crm/custom-fields/",
            {"entity_type": "contact", "label": "Seats", "field_type": "number"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(cf_num.status_code, 201)

        # Missing required custom field or invalid select option rejected
        self.client.force_authenticate(self.member)
        missing_req = self.client.post(
            "/api/crm/contacts/",
            {"first_name": "Jane", "email": "jane@cf.io"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(missing_req.status_code, 400)

        bad_opt = self.client.post(
            "/api/crm/contacts/",
            {
                "first_name": "Jane",
                "email": "jane@cf.io",
                "custom_fields": {"region": "MARS", "seats": "not-a-number"},
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(bad_opt.status_code, 400)

        valid = self.client.post(
            "/api/crm/contacts/",
            {
                "first_name": "Jane",
                "email": "jane@cf.io",
                "custom_fields": {"region": "EMEA", "seats": 25},
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(valid.status_code, 201)
        self.assertEqual(valid.json()["custom_fields"]["region"], "EMEA")

    def test_csv_import_dry_run_create_and_formula_sanitized_export(self):
        self.client.force_authenticate(self.member)
        csv_payload = (
            "first_name,last_name,email,company,lifecycle_stage\n"
            "=CMD(),Evil,evil@acme.io,Acme,=customer\n"
            "Alice,Smith,alice@acme.io,Acme,customer\n"
            "Alice,Dup,alice@acme.io,Acme,lead\n"
            ",MissingFirst,nofirst@acme.io,Acme,lead\n"
        )

        # Dry run
        dry = self.client.post(
            "/api/crm/import/contacts/?dry_run=true",
            {"csv_content": csv_payload},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(dry.status_code, 200)
        self.assertEqual(dry.json()["created"], 2)
        self.assertEqual(dry.json()["skipped"], 1)
        self.assertEqual(len(dry.json()["errors"]), 1)
        self.assertEqual(Contact.objects.count(), 0)

        # Actual import
        real = self.client.post(
            "/api/crm/import/contacts/",
            {"csv_content": csv_payload},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(real.status_code, 200)
        self.assertEqual(real.json()["created"], 2)
        self.assertEqual(Contact.objects.count(), 2)

        # Formula injection sanitized in export
        exp = self.client.get("/api/crm/export/contacts/", HTTP_X_ORGANIZATION=self.tenant.slug)
        self.assertEqual(exp.status_code, 200)
        body = exp.content.decode("utf-8")
        self.assertIn("'=CMD()", body)
        self.assertNotIn(",=CMD(),", body)

    def test_dashboard_reports_and_global_search(self):
        stages = ensure_default_pipeline_stages("default")
        open_stage = next(s for s in stages if s.stage_type == PipelineStage.StageType.OPEN)
        won_stage = next(s for s in stages if s.stage_type == PipelineStage.StageType.WON)

        comp = Company.objects.create(name="Hyperion", domain="hyperion.io", owner_id=self.owner.pk)
        c1 = Contact.objects.create(
            first_name="Marcus",
            last_name="Vance",
            email="marcus@hyperion.io",
            company_profile=comp,
            owner_id=self.owner.pk,
        )
        Lead.objects.create(
            first_name="Sora",
            source="referral",
            status="converted",
            score=90,
            owner_id=self.owner.pk,
        )
        Lead.objects.create(
            first_name="Kai",
            source="website",
            status="new",
            score=40,
            owner_id=self.member.pk,
        )
        Deal.objects.create(
            title="Hyperion Enterprise",
            company=comp,
            primary_contact=c1,
            stage=won_stage,
            amount="40000.00",
            probability=100,
            owner_id=self.owner.pk,
        )
        Deal.objects.create(
            title="Hyperion Expansion",
            company=comp,
            stage=open_stage,
            amount="10000.00",
            probability=50,
            owner_id=self.member.pk,
        )
        Activity.objects.create(
            activity_type="call",
            subject="Executive Sponsor Sync",
            status=Activity.Status.COMPLETED,
            company=comp,
            owner_id=self.owner.pk,
        )

        self.client.force_authenticate(self.member)
        dash = self.client.get("/api/crm/dashboard/", HTTP_X_ORGANIZATION=self.tenant.slug)
        self.assertEqual(dash.status_code, 200)
        djson = dash.json()
        self.assertEqual(djson["counts"]["contacts"], 1)
        self.assertEqual(djson["counts"]["companies"], 1)
        self.assertEqual(djson["counts"]["won_deals"], 1)
        self.assertEqual(djson["revenue"]["won_revenue"], "40000.00")
        self.assertEqual(djson["revenue"]["open_pipeline_value"], "10000.00")
        self.assertEqual(djson["revenue"]["weighted_forecast"], "5000.00")
        self.assertEqual(djson["conversion"]["lead_conversion_rate"], 50.0)

        rep = self.client.get("/api/crm/reports/", HTTP_X_ORGANIZATION=self.tenant.slug)
        self.assertEqual(rep.status_code, 200)
        rjson = rep.json()
        self.assertTrue(len(rjson["revenue_by_month"]) >= 1)
        self.assertTrue(len(rjson["leads_by_source"]) == 2)
        self.assertTrue(len(rjson["team_performance"]) >= 1)

        search = self.client.get(
            "/api/crm/search/?q=Hyperion",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(search.status_code, 200)
        self.assertEqual(len(search.json()["companies"]), 1)
        self.assertEqual(len(search.json()["deals"]), 2)
