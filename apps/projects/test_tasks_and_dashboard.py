# ruff: noqa: E501
from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from apps.projects.models import Project, Task
from apps.projects.tasks import send_task_assignment_notification
from apps.subscriptions.models import Plan, Subscription
from apps.tenants.models import AuditLog, Membership, Tenant

User = get_user_model()


class TaskAndDashboardTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.tenant = Tenant.objects.create(
            name="SaaS Demo Corp",
            slug="saas-demo",
            domain="saas-demo.localhost",
            database_alias="default",
            is_active=True,
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )

        self.free_plan = Plan.objects.get(code="free")
        self.pro_plan = Plan.objects.get(code="pro")

        self.sub = Subscription.objects.create(
            tenant=self.tenant,
            plan=self.free_plan,
            status=Subscription.Status.ACTIVE,
            starts_at="2026-01-01T00:00:00Z",
        )

        # Users
        self.owner = User.objects.create_user(
            username="demo_owner", email="owner@saasdemo.com", password="password123"
        )
        self.member = User.objects.create_user(
            username="demo_member", email="member@saasdemo.com", password="password123"
        )
        self.viewer = User.objects.create_user(
            username="demo_viewer", email="viewer@saasdemo.com", password="password123"
        )

        Membership.objects.create(
            user=self.owner, tenant=self.tenant, role=Membership.Role.OWNER
        )
        Membership.objects.create(
            user=self.member, tenant=self.tenant, role=Membership.Role.MEMBER
        )
        Membership.objects.create(
            user=self.viewer, tenant=self.tenant, role=Membership.Role.VIEWER
        )

        self.project = Project.objects.create(
            name="Alpha Platform", description="Main SaaS project", owner=self.owner.pk
        )

    def test_user_registration_endpoint(self):
        client = APIClient()
        response = client.post(
            "/api/auth/register/",
            {
                "username": "new_signup_user",
                "email": "new_user@example.com",
                "password": "SecurePassword123!",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertTrue(
            User.objects.filter(username="new_signup_user").exists()
        )

    def test_member_can_create_and_update_task(self):
        self.client.force_authenticate(user=self.member)
        response = self.client.post(
            "/api/tasks/",
            {
                "project": self.project.pk,
                "title": "Design Database Schema",
                "description": "Multi-tenant partitioned tables",
                "priority": "high",
                "assignee_id": self.member.pk,
            },
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        task_id = response.data["id"]

        # Audit log generated
        self.assertTrue(
            AuditLog.objects.filter(
                tenant=self.tenant, action="task.created", resource_id=task_id
            ).exists()
        )

        # Member updates task status
        update_res = self.client.patch(
            f"/api/tasks/{task_id}/",
            {"status": "in_progress"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(update_res.status_code, 200)
        self.assertEqual(update_res.data["status"], "in_progress")

    def test_viewer_is_restricted_to_read_only(self):
        task = Task.objects.create(
            project=self.project,
            title="Read Only Task",
            created_by=self.owner.pk,
        )
        self.client.force_authenticate(user=self.viewer)

        # Viewer can read task
        read_res = self.client.get(
            f"/api/tasks/{task.pk}/", HTTP_X_ORGANIZATION=self.tenant.slug
        )
        self.assertEqual(read_res.status_code, 200)

        # Viewer cannot mutate task
        patch_res = self.client.patch(
            f"/api/tasks/{task.pk}/",
            {"status": "done"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(patch_res.status_code, 403)

        # Viewer cannot create task
        create_res = self.client.post(
            "/api/tasks/",
            {"project": self.project.pk, "title": "Illegal Task"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(create_res.status_code, 403)

    def test_free_plan_quota_enforcement_and_upgrade_to_pro(self):
        self.client.force_authenticate(user=self.owner)

        # Free plan allows 3 projects (self.project is 1)
        res2 = self.client.post(
            "/api/projects/",
            {"name": "Project 2"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(res2.status_code, 201)

        res3 = self.client.post(
            "/api/projects/",
            {"name": "Project 3"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(res3.status_code, 201)

        # 4th Project exceeds limit on Free plan
        res4_blocked = self.client.post(
            "/api/projects/",
            {"name": "Project 4 Exceeds Limit"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(res4_blocked.status_code, 403)

        # Upgrade to Pro
        upgrade_res = self.client.post(
            "/api/subscription/change-plan/",
            {"plan_code": "pro"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(upgrade_res.status_code, 200)
        self.assertEqual(upgrade_res.data["plan"]["code"], "pro")

        # Now 4th project succeeds!
        res4_allowed = self.client.post(
            "/api/projects/",
            {"name": "Project 4 Exceeds Limit"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(res4_allowed.status_code, 201)

    def test_dashboard_stats_endpoint(self):
        Task.objects.create(
            project=self.project,
            title="Task 1",
            status="done",
            created_by=self.owner.pk,
        )
        Task.objects.create(
            project=self.project,
            title="Task 2",
            status="todo",
            created_by=self.owner.pk,
        )

        self.client.force_authenticate(user=self.member)
        response = self.client.get(
            "/api/dashboard/stats/", HTTP_X_ORGANIZATION=self.tenant.slug
        )
        self.assertEqual(response.status_code, 200)
        data = response.data
        self.assertEqual(data["metrics"]["total_projects"], 1)
        self.assertEqual(data["metrics"]["total_tasks"], 2)
        self.assertEqual(data["metrics"]["completed_tasks"], 1)
        self.assertEqual(data["metrics"]["active_members"], 3)
        self.assertEqual(data["organization"]["plan"], "free")

    def test_celery_task_notification_execution(self):
        result = send_task_assignment_notification(
            task_id=1,
            task_title="Test Task",
            assignee_id=self.member.pk,
            tenant_slug="saas-demo",
            assigned_by_name="demo_owner",
        )
        self.assertEqual(result["status"], "sent")
        self.assertEqual(result["recipient"], "member@saasdemo.com")

    def test_frontend_dashboard_view_renders(self):
        client = APIClient()
        response = client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "TaskFlow")
        self.assertContains(response, "Multi-Tenant Project Management SaaS")

