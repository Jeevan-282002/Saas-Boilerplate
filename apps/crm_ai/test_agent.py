import uuid
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.crm.models import Activity, Deal, Lead
from apps.crm.services import ensure_default_pipeline_stages
from apps.crm_ai.models import AgentActionProposal, LeadPriorityInsight
from apps.subscriptions.models import Plan, Subscription
from apps.tenants.models import AuditLog, Membership, Tenant

User = get_user_model()


@override_settings(
    ALLOW_DEFAULT_TENANT=True,
    ALLOWED_HOSTS=["testserver", "localhost"],
    AI_PROVIDER_MODE="mock",
)
class AISalesAgentTests(TestCase):
    databases = "__all__"

    def setUp(self):
        cache.clear()
        self.member = User.objects.create_user(
            username="agent_member_" + uuid.uuid4().hex[:6],
            email="member@agent.local",
            password="test-password-123",
        )
        self.viewer = User.objects.create_user(
            username="agent_viewer_" + uuid.uuid4().hex[:6],
            email="viewer@agent.local",
            password="test-password-123",
        )
        self.plan = Plan.objects.create(
            code="agent-plan-" + uuid.uuid4().hex[:6],
            name="Agent Plan",
            price=49.00,
        )
        self.tenant = Tenant.objects.create(
            name="Agent Org",
            slug="agent-org-" + uuid.uuid4().hex[:6],
            domain="agent-org.localhost",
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
        Membership.objects.create(user=self.member, tenant=self.tenant, role=Membership.Role.MEMBER)
        Membership.objects.create(user=self.viewer, tenant=self.tenant, role=Membership.Role.VIEWER)
        self.client = APIClient()
        ensure_default_pipeline_stages("default")

        self.hot_lead = Lead.objects.create(
            first_name="Maya",
            last_name="Lin",
            email="maya@acme.io",
            company_name="Acme Robotics",
            status=Lead.Status.QUALIFIED,
            source=Lead.Source.REFERRAL,
            score=92,
            estimated_value=Decimal("45000.00"),
            owner_id=self.member.pk,
        )
        self.cold_lead = Lead.objects.create(
            first_name="Bob",
            last_name="Cold",
            email="bob@cold.io",
            status=Lead.Status.NEW,
            score=15,
            owner_id=self.member.pk,
        )

    def test_lead_prioritization_followup_and_approval_execution(self):
        self.client.force_authenticate(self.member)
        r_prio = self.client.post(
            "/api/crm/ai/agent/prioritize-leads/",
            {"limit": 20, "create_proposals": True},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_prio.status_code, 200)
        self.assertEqual(r_prio.data["prioritized"], 2)
        hot_insight = LeadPriorityInsight.objects.get(lead=self.hot_lead)
        cold_insight = LeadPriorityInsight.objects.get(lead=self.cold_lead)
        self.assertEqual(hot_insight.priority_tier, LeadPriorityInsight.Tier.HOT)
        self.assertGreater(hot_insight.ai_priority_score, cold_insight.ai_priority_score)

        # Lead must NOT be converted before approval
        self.hot_lead.refresh_from_db()
        self.assertEqual(self.hot_lead.status, Lead.Status.QUALIFIED)

        proposal = AgentActionProposal.objects.get(
            entity_type="lead",
            entity_id=self.hot_lead.pk,
            action_type=AgentActionProposal.ActionType.CONVERT_LEAD,
        )
        self.assertEqual(proposal.status, AgentActionProposal.Status.PENDING)

        # Viewer cannot approve or reject proposals
        self.client.force_authenticate(self.viewer)
        r_v_app = self.client.post(
            f"/api/crm/ai/agent/proposals/{proposal.pk}/approve/",
            {},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_v_app.status_code, 403)

        # Member approves -> atomic conversion executes
        self.client.force_authenticate(self.member)
        r_app = self.client.post(
            f"/api/crm/ai/agent/proposals/{proposal.pk}/approve/",
            {},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_app.status_code, 200)
        self.assertEqual(r_app.data["status"], AgentActionProposal.Status.EXECUTED)
        self.hot_lead.refresh_from_db()
        self.assertEqual(self.hot_lead.status, Lead.Status.CONVERTED)
        self.assertTrue(Deal.objects.filter(pk=self.hot_lead.converted_deal_id).exists())
        self.assertTrue(
            AuditLog.objects.filter(
                tenant=self.tenant, action="crm_ai.agent_proposal.executed"
            ).exists()
        )

        # Draft follow-up & reject staged proposal
        r_draft = self.client.post(
            "/api/crm/ai/agent/draft-followup/",
            {"entity_type": "lead", "entity_id": self.cold_lead.pk, "channel": "email"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_draft.status_code, 200)
        self.assertIn("subject", r_draft.data["draft"])
        staged_id = r_draft.data["proposal_id"]
        r_rej = self.client.post(
            f"/api/crm/ai/agent/proposals/{staged_id}/reject/",
            {"reason": "Not ready yet"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_rej.status_code, 200)
        self.assertEqual(r_rej.data["status"], AgentActionProposal.Status.REJECTED)
        self.assertEqual(Activity.objects.filter(lead=self.cold_lead).count(), 0)

        # Proposal without entity link (entity_id=0) executes safely without IntegrityError
        orphan = AgentActionProposal.objects.create(
            action_type=AgentActionProposal.ActionType.CREATE_TASK,
            title="Org-wide check",
            entity_type="",
            entity_id=0,
            proposed_payload={"title": "Org-wide review"},
            proposed_by_id=self.member.pk,
        )
        r_orphan = self.client.post(
            f"/api/crm/ai/agent/proposals/{orphan.pk}/approve/",
            {},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_orphan.status_code, 200)
        self.assertEqual(r_orphan.data["status"], AgentActionProposal.Status.EXECUTED)

        # Proposal targeting missing entity returns 400 instead of 500
        dangling = AgentActionProposal.objects.create(
            action_type=AgentActionProposal.ActionType.CREATE_TASK,
            title="Deleted lead task",
            entity_type="lead",
            entity_id=999999,
            proposed_payload={"title": "Ghost task"},
            proposed_by_id=self.member.pk,
        )
        r_dangling = self.client.post(
            f"/api/crm/ai/agent/proposals/{dangling.pk}/approve/",
            {},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_dangling.status_code, 400)
