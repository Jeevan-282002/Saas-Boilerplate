import uuid
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.contacts.models import Contact
from apps.crm.models import Activity, Company, CRMNote, CRMTask, Deal
from apps.crm.services import ensure_default_pipeline_stages
from apps.crm_ai.models import CustomerHealthScore
from apps.crm_ai.tasks import recompute_tenant_health_scores
from apps.subscriptions.models import Plan, Subscription
from apps.tenants.models import Membership, Tenant

User = get_user_model()


@override_settings(
    ALLOW_DEFAULT_TENANT=True,
    ALLOWED_HOSTS=["testserver", "localhost"],
    AI_PROVIDER_MODE="mock",
)
class RelationshipIntelligenceTests(TestCase):
    databases = "__all__"

    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user(
            username="intel_owner_" + uuid.uuid4().hex[:6],
            email="owner@intel.local",
            password="test-password-123",
        )
        self.viewer = User.objects.create_user(
            username="intel_viewer_" + uuid.uuid4().hex[:6],
            email="viewer@intel.local",
            password="test-password-123",
        )
        self.plan = Plan.objects.create(
            code="intel-plan-" + uuid.uuid4().hex[:6],
            name="Intel Plan",
            price=49.00,
        )
        self.tenant = Tenant.objects.create(
            name="Intel Org",
            slug="intel-org-" + uuid.uuid4().hex[:6],
            domain="intel-org.localhost",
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
        self.open_stage = stages[0]

        self.healthy_comp = Company.objects.create(
            name="Healthy Corp", owner_id=self.owner.pk
        )
        self.healthy_contact = Contact.objects.create(
            first_name="Alice",
            last_name="Active",
            email="alice@healthy.io",
            company_profile=self.healthy_comp,
            owner_id=self.owner.pk,
            last_contacted_at=timezone.now(),
        )
        for idx in range(3):
            Activity.objects.create(
                activity_type=Activity.ActivityType.CALL,
                subject=f"Check-in {idx}",
                status=Activity.Status.COMPLETED,
                company=self.healthy_comp,
                contact=self.healthy_contact,
                owner_id=self.owner.pk,
            )

        self.risky_comp = Company.objects.create(name="Silent Corp", owner_id=self.owner.pk)
        Deal.objects.create(
            title="Stuck Deal",
            company=self.risky_comp,
            stage=self.open_stage,
            amount=Decimal("25000.00"),
            expected_close_date=(timezone.now() - timedelta(days=5)).date(),
            owner_id=self.owner.pk,
        )
        for idx in range(3):
            CRMTask.objects.create(
                title=f"Overdue {idx}",
                company=self.risky_comp,
                due_at=timezone.now() - timedelta(days=4),
                owner_id=self.owner.pk,
            )

    def test_recompute_health_scores_detects_risk_and_trends(self):
        self.client.force_authenticate(self.viewer)
        r_viewer = self.client.post(
            "/api/crm/ai/health-scores/recompute/",
            {},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_viewer.status_code, 403)

        self.client.force_authenticate(self.owner)
        r_all = self.client.post(
            "/api/crm/ai/health-scores/recompute/",
            {},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(r_all.status_code, 200)
        self.assertGreaterEqual(r_all.data["recomputed"], 4)

        healthy_hs = CustomerHealthScore.objects.get(
            entity_type="company", entity_id=self.healthy_comp.pk
        )
        risky_hs = CustomerHealthScore.objects.get(
            entity_type="company", entity_id=self.risky_comp.pk
        )
        self.assertGreater(healthy_hs.score, risky_hs.score)
        self.assertIn(
            risky_hs.risk_level,
            [CustomerHealthScore.RiskLevel.AT_RISK, CustomerHealthScore.RiskLevel.CRITICAL],
        )
        self.assertTrue(len(risky_hs.recommended_actions) > 0)

        # Viewer can read risks & health details
        self.client.force_authenticate(self.viewer)
        r_risks = self.client.get("/api/crm/ai/risks/", HTTP_X_ORGANIZATION=self.tenant.slug)
        self.assertEqual(r_risks.status_code, 200)
        self.assertGreaterEqual(r_risks.data["count"], 1)

        # Recompute again creates snapshot history
        self.client.force_authenticate(self.owner)
        self.client.post(
            "/api/crm/ai/health-scores/recompute/",
            {"entity_type": "company", "entity_id": self.risky_comp.pk},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        detail = self.client.get(
            f"/api/crm/ai/health-scores/{risky_hs.pk}/",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(len(detail.data["recent_snapshots"]), 2)

        # Celery task recompute
        task_res = recompute_tenant_health_scores(limit=10)
        self.assertGreaterEqual(task_res["updated"], 1)

    def test_unresolved_complaints_lower_health_despite_high_activity(self):
        comp = Company.objects.create(name="Active Angry Co", owner_id=self.owner.pk)
        for i in range(4):
            Activity.objects.create(
                activity_type=Activity.ActivityType.CALL,
                subject=f"Support Call {i}",
                status=Activity.Status.COMPLETED,
                company=comp,
                owner_id=self.owner.pk,
            )
            CRMNote.objects.create(
                content=f"Unresolved complaint #{i}: urgent bug escalation and cancel threat.",
                company=comp,
                author_id=self.owner.pk,
            )
        self.client.force_authenticate(self.owner)
        resp = self.client.post(
            "/api/crm/ai/health-scores/recompute/",
            {"entity_type": "company", "entity_id": comp.pk},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn(
            resp.data["risk_level"],
            [CustomerHealthScore.RiskLevel.AT_RISK, CustomerHealthScore.RiskLevel.CRITICAL],
        )
        self.assertGreater(resp.data["signals"]["complaint_signals"], 0)
