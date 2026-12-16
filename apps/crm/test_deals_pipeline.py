import uuid

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.crm.models import Deal, Lead, PipelineStage
from apps.subscriptions.models import Plan, Subscription
from apps.tenants.models import AuditLog, Membership, Tenant

User = get_user_model()


@override_settings(ALLOW_DEFAULT_TENANT=True, ALLOWED_HOSTS=["testserver", "localhost"])
class DealsPipelineTests(TestCase):
    databases = "__all__"

    def setUp(self):
        self._initial_db_aliases = set(connections.databases.keys())
        self.owner = User.objects.create_user(
            username="dp_owner_" + uuid.uuid4().hex[:6],
            email="owner@dp.local",
            password="test-password-123",
        )
        self.member = User.objects.create_user(
            username="dp_member_" + uuid.uuid4().hex[:6],
            email="member@dp.local",
            password="test-password-123",
        )
        self.viewer = User.objects.create_user(
            username="dp_viewer_" + uuid.uuid4().hex[:6],
            email="viewer@dp.local",
            password="test-password-123",
        )

        self.plan = Plan.objects.create(
            code="dp-plan-" + uuid.uuid4().hex[:6],
            name="DP Plan",
            price=29.00,
            usage_limits={"contacts": 20, "companies": 20, "leads": 20, "deals": 5},
        )
        self.tenant = Tenant.objects.create(
            name="DP Org",
            slug="dp-org-" + uuid.uuid4().hex[:6],
            domain="dp-org.localhost",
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

    def test_stage_auto_seeding_and_rbac_and_delete_protection(self):
        self.client.force_authenticate(self.member)
        stages_resp = self.client.get("/api/crm/stages/", HTTP_X_ORGANIZATION=self.tenant.slug)
        self.assertEqual(stages_resp.status_code, 200)
        stages = stages_resp.json()
        self.assertEqual(len(stages), 6)

        # Member cannot create or reorder stages
        denied = self.client.post(
            "/api/crm/stages/",
            {"name": "Custom", "probability": 30},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(denied.status_code, 403)

        # Owner creates stage and cannot delete stage once a deal uses it
        self.client.force_authenticate(self.owner)
        custom = self.client.post(
            "/api/crm/stages/",
            {"name": "Legal Review", "probability": 85, "order": 4},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(custom.status_code, 201)
        custom_id = custom.json()["id"]

        Deal.objects.create(
            title="Enterprise License",
            stage_id=custom_id,
            amount="10000.00",
            owner_id=self.owner.pk,
        )
        del_blocked = self.client.delete(
            f"/api/crm/stages/{custom_id}/",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(del_blocked.status_code, 400)

    def test_kanban_and_move_stage_lifecycle(self):
        self.client.force_authenticate(self.member)
        stages = self.client.get("/api/crm/stages/", HTTP_X_ORGANIZATION=self.tenant.slug).json()
        open_stage = next(s for s in stages if s["slug"] == "proposal")
        won_stage = next(s for s in stages if s["stage_type"] == PipelineStage.StageType.WON)
        lost_stage = next(s for s in stages if s["stage_type"] == PipelineStage.StageType.LOST)

        create_deal = self.client.post(
            "/api/crm/deals/",
            {"title": "Annual SaaS Deal", "stage": open_stage["id"], "amount": "12000.00"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(create_deal.status_code, 201)
        deal = create_deal.json()
        self.assertEqual(deal["weighted_value"], "6000.00")

        kanban = self.client.get("/api/crm/deals/kanban/", HTTP_X_ORGANIZATION=self.tenant.slug)
        self.assertEqual(kanban.status_code, 200)
        self.assertEqual(kanban.json()["totals"]["open_pipeline_value"], "12000.00")
        self.assertEqual(kanban.json()["totals"]["weighted_pipeline_value"], "6000.00")

        # Move to Won
        won_resp = self.client.post(
            f"/api/crm/deals/{deal['id']}/move-stage/",
            {"stage_id": won_stage["id"], "position": 1},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(won_resp.status_code, 200)
        self.assertIsNotNone(won_resp.json()["actual_close_date"])
        self.assertEqual(won_resp.json()["weighted_value"], "12000.00")
        self.assertTrue(
            AuditLog.objects.filter(tenant=self.tenant, action="crm.deal.stage_changed").exists()
        )

        # Move to Lost with reason, then reopen
        lost_resp = self.client.post(
            f"/api/crm/deals/{deal['id']}/move-stage/",
            {"stage_id": lost_stage["id"], "lost_reason": "Budget freeze"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(lost_resp.status_code, 200)
        self.assertEqual(lost_resp.json()["lost_reason"], "Budget freeze")

        reopen_resp = self.client.post(
            f"/api/crm/deals/{deal['id']}/move-stage/",
            {"stage_id": open_stage["id"]},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(reopen_resp.status_code, 200)
        self.assertIsNone(reopen_resp.json()["actual_close_date"])
        self.assertEqual(reopen_resp.json()["lost_reason"], "")

    def test_lead_conversion_with_deal_creation(self):
        self.client.force_authenticate(self.member)
        lead = Lead.objects.create(
            first_name="Grace",
            last_name="Hopper",
            email="grace@navy.mil",
            company_name="Compiler Corp",
            estimated_value="25000.00",
            owner_id=self.member.pk,
        )
        resp = self.client.post(
            f"/api/crm/leads/{lead.pk}/convert/",
            {"create_company": True, "create_deal": True, "deal_title": "Compiler Rollout"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIsNotNone(data["deal_id"])
        self.assertEqual(data["lead"]["converted_deal_detail"]["title"], "Compiler Rollout")
        self.assertEqual(data["lead"]["converted_deal_detail"]["amount"], "25000.00")
