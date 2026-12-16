import uuid
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.crm.models import Activity, Company, CRMNote, CRMTask, Deal
from apps.crm.services import ensure_default_pipeline_stages
from apps.crm_ai.models import CustomerMemoryEntry, DealAutopsy
from apps.subscriptions.models import Plan, Subscription
from apps.tenants.models import Membership, Tenant

User = get_user_model()


@override_settings(
    ALLOW_DEFAULT_TENANT=True,
    ALLOWED_HOSTS=["testserver", "localhost"],
    AI_PROVIDER_MODE="mock",
)
class MeetingAndDealAutopsyTests(TestCase):
    databases = "__all__"

    def setUp(self):
        cache.clear()
        self.member = User.objects.create_user(
            username="meet_member_" + uuid.uuid4().hex[:6],
            email="member@meet.local",
            password="test-password-123",
        )
        self.viewer = User.objects.create_user(
            username="meet_viewer_" + uuid.uuid4().hex[:6],
            email="viewer@meet.local",
            password="test-password-123",
        )
        self.plan = Plan.objects.create(
            code="meet-plan-" + uuid.uuid4().hex[:6],
            name="Meet Plan",
            price=49.00,
        )
        self.tenant = Tenant.objects.create(
            name="Meet Org",
            slug="meet-org-" + uuid.uuid4().hex[:6],
            domain="meet-org.localhost",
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
        stages = ensure_default_pipeline_stages("default")
        self.open_stage = stages[0]
        self.won_stage = next(s for s in stages if s.stage_type == "won")
        self.lost_stage = next(s for s in stages if s.stage_type == "lost")

        self.company = Company.objects.create(name="Vanguard Bio", owner_id=self.member.pk)
        self.open_deal = Deal.objects.create(
            title="Open Pilot",
            company=self.company,
            stage=self.open_stage,
            amount=Decimal("20000.00"),
            owner_id=self.member.pk,
        )
        self.lost_deal = Deal.objects.create(
            title="Enterprise Rollout",
            company=self.company,
            stage=self.lost_stage,
            amount=Decimal("90000.00"),
            lost_reason="Competitor pricing lower",
            owner_id=self.member.pk,
        )
        CRMNote.objects.create(
            content="Lost to AcmeSoft due to 20% discount requirement.",
            deal=self.lost_deal,
            author_id=self.member.pk,
        )
        Activity.objects.create(
            activity_type=Activity.ActivityType.DEMO,
            subject="Executive Demo",
            outcome="Security questions raised",
            deal=self.lost_deal,
            owner_id=self.member.pk,
        )

    def test_meeting_analysis_task_extraction_and_deal_autopsy(self):
        self.client.force_authenticate(self.member)
        transcript = (
            "Discussed Q1 deployment timeline and approved architecture.\n"
            "Concern: security questionnaire turnaround took too long.\n"
            "TODO: Send SOC2 packet to security team urgent.\n"
            "Action: Schedule legal redline review."
        )
        r_meet = self.client.post(
            "/api/crm/ai/meetings/analyze/",
            {
                "title": "Vanguard Architecture Sync",
                "transcript": transcript,
                "deal_id": self.lost_deal.pk,
                "company_id": self.company.pk,
                "auto_create_tasks": False,
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_meet.status_code, 201)
        meeting_id = r_meet.data["id"]
        self.assertGreaterEqual(len(r_meet.data["action_items"]), 2)
        self.assertGreaterEqual(len(r_meet.data["objections"]), 1)
        self.assertTrue(
            CustomerMemoryEntry.objects.filter(
                source_type=CustomerMemoryEntry.SourceType.MEETING,
                source_id=meeting_id,
            ).exists()
        )

        r_tasks = self.client.post(
            f"/api/crm/ai/meetings/{meeting_id}/create-tasks/",
            {},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_tasks.status_code, 200)
        self.assertEqual(len(r_tasks.data["created_task_ids"]), len(r_meet.data["action_items"]))
        self.assertEqual(
            CRMTask.objects.filter(deal=self.lost_deal).count(),
            len(r_tasks.data["created_task_ids"]),
        )

        # Open deal cannot get autopsy
        r_open_aut = self.client.post(
            f"/api/crm/ai/deals/{self.open_deal.pk}/autopsy/",
            {},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_open_aut.status_code, 400)

        # Lost deal autopsy succeeds
        r_aut = self.client.post(
            f"/api/crm/ai/deals/{self.lost_deal.pk}/autopsy/",
            {},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_aut.status_code, 200)
        self.assertEqual(r_aut.data["outcome"], DealAutopsy.Outcome.LOST)
        self.assertIn("Competitor", r_aut.data["primary_cause"])

        r_ins = self.client.get(
            "/api/crm/ai/autopsies/insights/",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(r_ins.status_code, 200)
        self.assertEqual(r_ins.data["summary"]["lost_analyzed"], 1)

        # Closed deal with zero evidence flags uncertainty
        empty_lost = Deal.objects.create(
            title="Silent Lost",
            company=self.company,
            stage=self.lost_stage,
            amount=Decimal("10000.00"),
            owner_id=self.member.pk,
        )
        r_empty_aut = self.client.post(
            f"/api/crm/ai/deals/{empty_lost.pk}/autopsy/",
            {},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_empty_aut.status_code, 200)
        self.assertIn("Insufficient evidence", r_empty_aut.data["primary_cause"])

        # Re-calling create-tasks does not duplicate tasks
        r_tasks_again = self.client.post(
            f"/api/crm/ai/meetings/{meeting_id}/create-tasks/",
            {},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_tasks_again.status_code, 200)
        self.assertEqual(
            CRMTask.objects.filter(deal=self.lost_deal).count(),
            len(r_tasks.data["created_task_ids"]),
        )
