import os
import tempfile
import uuid

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.db import connections
from django.test import TestCase, TransactionTestCase, override_settings
from rest_framework.test import APIClient

from apps.crm.models import Company, Deal, Lead
from apps.crm.services import ensure_default_pipeline_stages
from apps.crm_ai.models import (
    AIExecutionLog,
    AIWorkflowRule,
    CustomerHealthScore,
    CustomerMemoryEntry,
)
from apps.subscriptions.models import Plan, Subscription
from apps.tenants.models import Membership, Tenant

User = get_user_model()


@override_settings(
    ALLOW_DEFAULT_TENANT=True,
    ALLOWED_HOSTS=["testserver", "localhost"],
    AI_PROVIDER_MODE="mock",
)
class AIDashboardAndChatbotTests(TestCase):
    databases = "__all__"

    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user(
            username="dash_owner_" + uuid.uuid4().hex[:6],
            email="owner@aidash.local",
            password="test-password-123",
        )
        self.viewer = User.objects.create_user(
            username="dash_viewer_" + uuid.uuid4().hex[:6],
            email="viewer@aidash.local",
            password="test-password-123",
        )
        self.plan = Plan.objects.create(
            code="aidash-plan-" + uuid.uuid4().hex[:6],
            name="AI Dash Plan",
            price=49.00,
        )
        self.tenant = Tenant.objects.create(
            name="AI Dash Org",
            slug="aidash-org-" + uuid.uuid4().hex[:6],
            domain="aidash-org.localhost",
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
        Membership.objects.create(user=self.viewer, tenant=self.tenant, role=Membership.Role.VIEWER)
        self.client = APIClient()
        stages = ensure_default_pipeline_stages("default")
        self.won_stage = next(s for s in stages if s.stage_type == "won")

        self.company = Company.objects.create(name="Horizon AI", owner_id=self.owner.pk)
        self.lead = Lead.objects.create(
            first_name="Elena",
            last_name="Ross",
            email="elena@horizon.io",
            status=Lead.Status.QUALIFIED,
            score=85,
            estimated_value=25000,
            owner_id=self.owner.pk,
        )
        self.deal = Deal.objects.create(
            title="Horizon Expansion",
            company=self.company,
            stage=self.won_stage,
            amount=35000,
            owner_id=self.owner.pk,
        )

    def test_unified_dashboard_and_chatbot_ai_commands(self):
        self.client.force_authenticate(self.owner)
        self.client.post(
            "/api/crm/ai/health-scores/recompute/",
            {"entity_type": "company", "entity_id": self.company.pk},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.client.post(
            "/api/crm/ai/memory/index/",
            {
                "entity_type": "company",
                "entity_id": self.company.pk,
                "title": "Security Architecture",
                "content": "Horizon AI requires SSO and annual audit export.",
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.client.post(
            "/api/crm/ai/agent/prioritize-leads/",
            {},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.client.post(
            "/api/crm/ai/meetings/analyze/",
            {"title": "Horizon Kickoff", "transcript": "TODO: Send onboarding checklist."},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.client.post(
            f"/api/crm/ai/deals/{self.deal.pk}/autopsy/",
            {},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.client.post(
            "/api/crm/ai/workflows/compile/",
            {
                "instruction": "When hot lead created create follow-up task",
                "save": True,
                "is_active": True,
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )

        # Viewer can read unified dashboard
        self.client.force_authenticate(self.viewer)
        dash = self.client.get(
            "/api/crm/ai/dashboard/",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(dash.status_code, 200)
        self.assertEqual(dash.data["health"]["total_scored"], 1)
        self.assertEqual(dash.data["memory"]["total_entries"], 1)
        self.assertGreaterEqual(dash.data["agent"]["hot_leads_count"], 1)
        self.assertEqual(dash.data["meetings"]["total_analyzed"], 1)
        self.assertEqual(dash.data["autopsies"]["won_analyzed"], 1)
        self.assertEqual(dash.data["workflows"]["active_rules"], 1)
        self.assertGreater(dash.data["usage"]["requests_count"], 0)

        # Chatbot memory & health commands
        r_mem = self.client.post(
            "/api/crm/chat/",
            {"message": "memory search SSO audit export"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_mem.status_code, 200)
        self.assertEqual(r_mem.json()["intent"], "ai_memory_search")
        self.assertIn("Security Architecture", r_mem.json()["reply"])

        r_risk = self.client.post(
            "/api/crm/chat/",
            {"message": "show health risk accounts"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_risk.status_code, 200)
        self.assertEqual(r_risk.json()["intent"], "ai_health_risks")


@override_settings(AI_PROVIDER_MODE="mock")
class MultiTenantAIDatabaseIsolationTests(TransactionTestCase):
    databases = {"default", "tenant_ai_a", "tenant_ai_b"}

    @classmethod
    def setUpClass(cls):
        cls._temp_dir = tempfile.TemporaryDirectory()
        for alias in ("tenant_ai_a", "tenant_ai_b"):
            db_file = os.path.join(cls._temp_dir.name, f"{alias}.sqlite3")
            base_cfg = dict(connections.databases["default"])
            base_cfg["ENGINE"] = "django.db.backends.sqlite3"
            base_cfg["NAME"] = db_file
            base_cfg["TEST"] = {"MIRROR": None}
            connections.databases[alias] = base_cfg
        super().setUpClass()
        for alias in ("tenant_ai_a", "tenant_ai_b"):
            call_command("migrate", database=alias, verbosity=0, interactive=False)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        for alias in ("tenant_ai_a", "tenant_ai_b"):
            if alias in connections:
                connections[alias].close()
            connections.databases.pop(alias, None)
        cls._temp_dir.cleanup()

    def setUp(self):
        cache.clear()
        self.user_a = User.objects.create_user(
            username="iso_ai_a_" + uuid.uuid4().hex[:6],
            email="a@isoai.local",
            password="test-password-123",
        )
        self.user_b = User.objects.create_user(
            username="iso_ai_b_" + uuid.uuid4().hex[:6],
            email="b@isoai.local",
            password="test-password-123",
        )
        self.plan = Plan.objects.create(
            code="iso-ai-" + uuid.uuid4().hex[:6],
            name="Iso AI Plan",
            price=49.00,
        )
        self.tenant_a = Tenant.objects.create(
            name="AI Org Alpha",
            slug="ai-alpha-" + uuid.uuid4().hex[:6],
            domain="alpha.ai.localhost",
            database_alias="tenant_ai_a",
            is_active=True,
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )
        self.tenant_b = Tenant.objects.create(
            name="AI Org Beta",
            slug="ai-beta-" + uuid.uuid4().hex[:6],
            domain="beta.ai.localhost",
            database_alias="tenant_ai_b",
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

    def test_ai_data_strictly_isolated_between_tenant_databases(self):
        comp_a = Company.objects.using("tenant_ai_a").create(
            name="Alpha Secret Corp", owner_id=self.user_a.pk
        )
        self.client.force_authenticate(self.user_a)
        r_mem = self.client.post(
            "/api/crm/ai/memory/index/",
            {
                "entity_type": "company",
                "entity_id": comp_a.pk,
                "title": "Secret Alpha Deal",
                "content": "Confidential pricing terms for Alpha Secret Corp.",
            },
            HTTP_X_ORGANIZATION=self.tenant_a.slug,
            format="json",
        )
        self.assertEqual(r_mem.status_code, 201)
        r_wf = self.client.post(
            "/api/crm/ai/workflows/compile/",
            {"instruction": "When lead created create task", "save": True, "is_active": True},
            HTTP_X_ORGANIZATION=self.tenant_a.slug,
            format="json",
        )
        self.assertEqual(r_wf.status_code, 201)

        self.assertEqual(CustomerMemoryEntry.objects.using("tenant_ai_a").count(), 1)
        self.assertEqual(CustomerMemoryEntry.objects.using("tenant_ai_b").count(), 0)
        self.assertEqual(AIWorkflowRule.objects.using("tenant_ai_a").count(), 1)
        self.assertEqual(AIWorkflowRule.objects.using("tenant_ai_b").count(), 0)
        self.assertGreater(AIExecutionLog.objects.using("tenant_ai_a").count(), 0)
        self.assertEqual(AIExecutionLog.objects.using("tenant_ai_b").count(), 0)
        self.assertEqual(CustomerHealthScore.objects.using("tenant_ai_b").count(), 0)

        # User B querying Org B sees zero Alpha memories, and cannot access Org A
        self.client.force_authenticate(self.user_b)
        r_b_search = self.client.post(
            "/api/crm/ai/memory/search/",
            {"query": "Confidential pricing terms"},
            HTTP_X_ORGANIZATION=self.tenant_b.slug,
            format="json",
        )
        self.assertEqual(r_b_search.status_code, 200)
        self.assertEqual(len(r_b_search.data["results"]), 0)

        r_cross = self.client.get(
            "/api/crm/ai/dashboard/",
            HTTP_X_ORGANIZATION=self.tenant_a.slug,
        )
        self.assertEqual(r_cross.status_code, 403)

        # Celery tasks propagate tenant context without cross-tenant leakage
        from apps.crm.models import CRMNote
        from apps.crm_ai.tasks import index_entity_memory_task, trigger_workflows_event_task

        CRMNote.objects.using("tenant_ai_a").create(
            content="Alpha async memory note",
            company=comp_a,
            author_id=self.user_a.pk,
        )
        mem_res = index_entity_memory_task.apply(
            kwargs={
                "entity_type": "company",
                "entity_id": comp_a.pk,
                "_tenant_alias": "tenant_ai_a",
            }
        ).get()
        self.assertGreaterEqual(mem_res["indexed"], 1)
        self.assertEqual(CustomerMemoryEntry.objects.using("tenant_ai_b").count(), 0)

        wf_res = trigger_workflows_event_task.apply(
            kwargs={
                "trigger_event": "lead.created",
                "payload": {"entity_type": "company", "entity_id": comp_a.pk},
                "_tenant_alias": "tenant_ai_a",
            }
        ).get()
        self.assertGreaterEqual(wf_res["runs"], 1)
