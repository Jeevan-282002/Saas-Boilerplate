import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.common.models import OutboxEvent
from apps.contacts.models import Contact
from apps.crm.models import Activity, CRMTask
from apps.crm.tasks import process_due_crm_reminders, send_crm_assignment_notification
from apps.subscriptions.models import Plan, Subscription
from apps.tenants.models import Membership, Tenant

User = get_user_model()


@override_settings(ALLOW_DEFAULT_TENANT=True, ALLOWED_HOSTS=["testserver", "localhost"])
class ActivitiesNotesTasksTests(TestCase):
    databases = "__all__"

    def setUp(self):
        self._initial_db_aliases = set(connections.databases.keys())
        self.owner = User.objects.create_user(
            username="act_owner_" + uuid.uuid4().hex[:6],
            email="owner@act.local",
            password="test-password-123",
        )
        self.member = User.objects.create_user(
            username="act_member_" + uuid.uuid4().hex[:6],
            email="member@act.local",
            password="test-password-123",
        )
        self.plan = Plan.objects.create(
            code="act-plan-" + uuid.uuid4().hex[:6],
            name="Act Plan",
            price=29.00,
        )
        self.tenant = Tenant.objects.create(
            name="Act Org",
            slug="act-org-" + uuid.uuid4().hex[:6],
            domain="act-org.localhost",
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
        self.contact = Contact.objects.create(
            first_name="Linus",
            last_name="Torvalds",
            email="linus@kernel.org",
            owner_id=self.owner.pk,
        )
        self.client = APIClient()

    def tearDown(self):
        for alias in set(connections.databases.keys()) - self._initial_db_aliases:
            if alias in connections:
                connections[alias].close()
            connections.databases.pop(alias, None)

    def test_activity_updates_contact_last_contacted_and_requires_entity_link(self):
        self.client.force_authenticate(self.member)
        # Missing entity link rejected
        invalid = self.client.post(
            "/api/crm/activities/",
            {"activity_type": "call", "subject": "Orphan call"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(invalid.status_code, 400)

        # Scheduled activity -> complete updates contact.last_contacted_at
        sched = self.client.post(
            "/api/crm/activities/",
            {
                "activity_type": "call",
                "subject": "Architecture review call",
                "status": Activity.Status.SCHEDULED,
                "scheduled_at": (timezone.now() + timedelta(hours=2)).isoformat(),
                "contact": self.contact.pk,
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(sched.status_code, 201)
        act_id = sched.json()["id"]

        upcoming = self.client.get(
            "/api/crm/activities/?upcoming=true",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(upcoming.json()["count"], 1)

        comp = self.client.post(
            f"/api/crm/activities/{act_id}/complete/",
            {"outcome": "Agreed on next steps"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(comp.status_code, 200)
        self.contact.refresh_from_db()
        self.assertIsNotNone(self.contact.last_contacted_at)

    def test_tasks_notes_timeline_and_celery_reminders(self):
        self.client.force_authenticate(self.member)
        past_due = (timezone.now() - timedelta(hours=3)).isoformat()
        task_resp = self.client.post(
            "/api/crm/tasks/",
            {
                "title": "Send MSA draft",
                "priority": "urgent",
                "due_at": past_due,
                "reminder_at": past_due,
                "assigned_to_id": self.member.pk,
                "contact": self.contact.pk,
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(task_resp.status_code, 201)
        task_id = task_resp.json()["id"]

        overdue = self.client.get(
            "/api/crm/tasks/?overdue=true",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(overdue.json()["count"], 1)

        # Note creation & validation
        note_resp = self.client.post(
            "/api/crm/notes/",
            {
                "content": "Key stakeholder for Q4 launch",
                "is_pinned": True,
                "contact": self.contact.pk,
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(note_resp.status_code, 201)

        # Timeline aggregates task + note
        timeline = self.client.get(
            f"/api/crm/timeline/?entity_type=contact&entity_id={self.contact.pk}",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(timeline.status_code, 200)
        types = {row["item_type"] for row in timeline.json()["results"]}
        self.assertIn("task", types)
        self.assertIn("note", types)

        # Celery TenantAwareTask reminder scanner emits OutboxEvent and marks reminder_sent_at
        res = process_due_crm_reminders(_tenant_alias=self.tenant.database_alias)
        self.assertEqual(res["processed"], 1)
        task_obj = CRMTask.objects.get(pk=task_id)
        self.assertIsNotNone(task_obj.reminder_sent_at)
        self.assertTrue(
            OutboxEvent.objects.filter(
                tenant=self.tenant,
                event_name="crm.task.reminder",
            ).exists()
        )

        # Complete task
        done = self.client.post(
            f"/api/crm/tasks/{task_id}/complete/",
            {},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(done.status_code, 200)
        self.assertEqual(done.json()["status"], CRMTask.Status.COMPLETED)
        self.assertIsNotNone(done.json()["completed_at"])

        # Assignment notification task smoke check
        notif = send_crm_assignment_notification(
            entity_type="task",
            entity_id=task_id,
            title="Send MSA draft",
            assigned_to_id=self.member.pk,
            tenant_slug=self.tenant.slug,
        )
        self.assertEqual(notif["status"], "sent")
