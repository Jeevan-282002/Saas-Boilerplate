import uuid
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import OperationalError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.crm.models import CRMTask, Lead
from apps.crm_ai.models import AgentActionProposal, AIWorkflowRule, AIWorkflowRun
from apps.subscriptions.models import Plan, Subscription
from apps.tenants.models import Membership, Tenant

User = get_user_model()


@override_settings(
    ALLOW_DEFAULT_TENANT=True,
    ALLOWED_HOSTS=["testserver", "localhost"],
    AI_PROVIDER_MODE="mock",
)
class WorkflowBuilderTests(TestCase):
    databases = "__all__"

    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user(
            username="wf_owner_" + uuid.uuid4().hex[:6],
            email="owner@wf.local",
            password="test-password-123",
        )
        self.member = User.objects.create_user(
            username="wf_member_" + uuid.uuid4().hex[:6],
            email="member@wf.local",
            password="test-password-123",
        )
        self.viewer = User.objects.create_user(
            username="wf_viewer_" + uuid.uuid4().hex[:6],
            email="viewer@wf.local",
            password="test-password-123",
        )
        self.plan = Plan.objects.create(
            code="wf-plan-" + uuid.uuid4().hex[:6],
            name="WF Plan",
            price=49.00,
        )
        self.tenant = Tenant.objects.create(
            name="WF Org",
            slug="wf-org-" + uuid.uuid4().hex[:6],
            domain="wf-org.localhost",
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
        self.lead = Lead.objects.create(
            first_name="Nina",
            last_name="Patel",
            email="nina@enterprise.io",
            score=88,
            owner_id=self.member.pk,
        )

    def test_compile_validate_and_execute_nl_workflow(self):
        self.client.force_authenticate(self.member)
        r_comp = self.client.post(
            "/api/crm/ai/workflows/compile/",
            {
                "instruction": (
                    "When a hot lead is created with score >= 80, "
                    "create an urgent follow-up task and notify team"
                ),
                "save": True,
                "is_active": True,
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_comp.status_code, 201)
        rule_id = r_comp.data["rule"]["id"]
        self.assertEqual(r_comp.data["compiled"]["trigger_event"], "lead.created")
        self.assertTrue(r_comp.data["compiled"]["requires_approval"])

        # Condition mismatch -> skipped
        r_skip = self.client.post(
            f"/api/crm/ai/workflows/{rule_id}/run/",
            {"payload": {"entity_type": "lead", "entity_id": self.lead.pk, "score": 40}},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_skip.status_code, 200)
        self.assertEqual(r_skip.data["status"], AIWorkflowRun.Status.SKIPPED)

        # Condition match with requires_approval=True -> stages proposals without direct mutation
        r_match = self.client.post(
            f"/api/crm/ai/workflows/{rule_id}/run/",
            {"payload": {"entity_type": "lead", "entity_id": self.lead.pk, "score": 88}},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_match.status_code, 200)
        self.assertEqual(r_match.data["status"], AIWorkflowRun.Status.AWAITING_APPROVAL)
        self.assertGreaterEqual(AgentActionProposal.objects.count(), 1)
        self.assertEqual(CRMTask.objects.count(), 0)

        # Unsafe action type rejected by allowlist validator
        r_bad = self.client.post(
            "/api/crm/ai/workflows/",
            {
                "name": "Unsafe",
                "natural_language_prompt": "Run shell",
                "trigger_event": "lead.created",
                "conditions": [],
                "actions": [{"type": "exec_python", "params": {}}],
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_bad.status_code, 400)

        # Autonomous workflow activation restricted to Owner/Admin
        r_member_auto = self.client.post(
            "/api/crm/ai/workflows/",
            {
                "name": "Auto Task",
                "natural_language_prompt": "Create task",
                "trigger_event": "lead.created",
                "conditions": [],
                "actions": [{"type": "create_task", "params": {"title": "Auto task"}}],
                "requires_approval": False,
                "is_active": True,
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_member_auto.status_code, 403)

        self.client.force_authenticate(self.owner)
        r_owner_auto = self.client.post(
            "/api/crm/ai/workflows/",
            {
                "name": "Auto Task",
                "natural_language_prompt": "Create task",
                "trigger_event": "lead.created",
                "conditions": [],
                "actions": [{"type": "create_task", "params": {"title": "Auto task"}}],
                "requires_approval": False,
                "is_active": True,
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_owner_auto.status_code, 201)
        auto_id = r_owner_auto.data["id"]
        r_exec = self.client.post(
            f"/api/crm/ai/workflows/{auto_id}/run/",
            {"payload": {"entity_type": "lead", "entity_id": self.lead.pk}},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_exec.status_code, 200)
        self.assertEqual(r_exec.data["status"], AIWorkflowRun.Status.SUCCESS)
        self.assertEqual(CRMTask.objects.filter(lead=self.lead).count(), 1)
        self.assertEqual(AIWorkflowRule.objects.get(pk=auto_id).run_count, 1)

        # 3-day no-response instruction compiles trigger + days_since_response condition
        self.client.force_authenticate(self.member)
        r_stale_nl = self.client.post(
            "/api/crm/ai/workflows/compile/",
            {
                "instruction": (
                    "When a lead has not responded for three days, "
                    "create a follow-up task and notify the assigned salesperson."
                ),
                "save": False,
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_stale_nl.status_code, 200)
        self.assertEqual(r_stale_nl.data["compiled"]["trigger_event"], "lead.stale")
        self.assertEqual(
            r_stale_nl.data["compiled"]["conditions"],
            [{"field": "days_since_response", "op": "gte", "value": 3}],
        )

        # Member cannot PATCH an inactive autonomous rule to active
        r_mem_draft = self.client.post(
            "/api/crm/ai/workflows/",
            {
                "name": "Draft Auto",
                "natural_language_prompt": "Auto",
                "trigger_event": "lead.created",
                "conditions": [],
                "actions": [{"type": "create_task", "params": {"title": "Auto"}}],
                "requires_approval": False,
                "is_active": False,
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_mem_draft.status_code, 201)
        r_mem_patch = self.client.patch(
            f"/api/crm/ai/workflows/{r_mem_draft.data['id']}/",
            {"is_active": True},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_mem_patch.status_code, 403)

        # Creating a Lead automatically fires active lead.created workflow rules
        r_new_lead = self.client.post(
            "/api/crm/leads/",
            {"first_name": "Auto", "last_name": "Lead", "email": "auto@lead.io", "score": 90},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_new_lead.status_code, 201)
        self.assertEqual(AIWorkflowRule.objects.get(pk=auto_id).run_count, 2)

    def test_celery_beat_schedule_stale_lead_scan_dedupe_and_task_retries(self):
        from apps.crm.models import CRMNote
        from apps.crm_ai.models import CustomerMemoryEntry
        from apps.crm_ai.tasks import index_entity_memory_task, scan_stale_leads_for_workflows

        self.assertIn("scan-stale-leads-workflows", settings.CELERY_BEAT_SCHEDULE)
        self.assertIn("recompute-crm-ai-health-scores", settings.CELERY_BEAT_SCHEDULE)
        self.assertEqual(
            settings.CELERY_BEAT_SCHEDULE["scan-stale-leads-workflows"]["task"],
            "apps.crm_ai.tasks.scan_stale_leads_for_workflows",
        )
        self.assertEqual(settings.CELERY_TIMEZONE, "UTC")

        stale_rule = AIWorkflowRule.objects.create(
            name="Stale 3d Lead",
            natural_language_prompt="When a lead has not responded for three days, create task",
            trigger_event="lead.stale",
            conditions=[{"field": "days_since_response", "op": "gte", "value": 3}],
            actions=[{"type": "create_task", "params": {"title": "Stale lead follow-up"}}],
            requires_approval=False,
            is_active=True,
            created_by_id=self.owner.pk,
        )
        old_dt = timezone.now() - timedelta(days=4)
        Lead.objects.filter(pk=self.lead.pk).update(updated_at=old_dt)

        # First Beat run triggers stale workflow once
        res1 = scan_stale_leads_for_workflows.apply(kwargs={"_tenant_alias": "default"}).get()
        self.assertEqual(res1["triggered_runs"], 1)
        stale_rule.refresh_from_db()
        self.assertEqual(stale_rule.run_count, 1)

        # Second hourly Beat run within 24h is suppressed by stale-lead deduplication
        res2 = scan_stale_leads_for_workflows.apply(kwargs={"_tenant_alias": "default"}).get()
        self.assertEqual(res2["triggered_runs"], 1)
        stale_rule.refresh_from_db()
        self.assertEqual(stale_rule.run_count, 1)
        latest_run = AIWorkflowRun.objects.filter(rule=stale_rule).order_by("-id").first()
        self.assertEqual(latest_run.status, AIWorkflowRun.Status.SKIPPED)

        # Transient failure triggers task retry and recovers on retry attempt
        CRMNote.objects.create(
            content="Async retry indexing note",
            lead=self.lead,
            author_id=self.member.pk,
        )
        from apps.crm_ai.memory import sync_entity_memory

        attempts = {"count": 0}

        def _flaky_sync(*args, **kwargs):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise OperationalError("transient db blip")
            return sync_entity_memory(*args, **kwargs)

        with patch("apps.crm_ai.tasks.sync_entity_memory", side_effect=_flaky_sync):
            res_retry = index_entity_memory_task.apply(
                kwargs={
                    "entity_type": "lead",
                    "entity_id": self.lead.pk,
                    "_tenant_alias": "default",
                }
            ).get()
        self.assertEqual(attempts["count"], 2)
        self.assertEqual(res_retry["entity_id"], self.lead.pk)
        self.assertGreaterEqual(
            CustomerMemoryEntry.objects.filter(entity_id=self.lead.pk).count(), 1
        )
