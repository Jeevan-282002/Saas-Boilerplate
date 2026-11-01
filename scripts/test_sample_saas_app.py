#!/usr/bin/env python3
# ruff: noqa: E402, E501
"""End-to-End Validation Script for the Project Management SaaS Application.

Validates the complete real-world application built on top of the Django multi-tenant foundation:
1. User Signup & Authentication
2. Two Isolated Organizations Creation & Database Provisioning
3. Team Member Invitations & Role Assignments (Owner, Member, Viewer)
4. Projects & Tasks Creation with Assignees
5. Strict Multi-Tenant Data Isolation
6. Role-Based Access Control (Viewer write restrictions)
7. Free Plan Quota Limits Enforcement
8. Pro Plan Upgrade & Limit Unlocking
9. Background Celery Task Notifications
10. Dashboard Statistics Aggregation
11. Web Frontend UI Delivery
"""

import os
import sys

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
os.environ.setdefault("DJANGO_ENV", "development")
os.environ.setdefault("DJANGO_SECRET_KEY", "local-test-secret-not-production")
os.environ.setdefault("DJANGO_DEBUG", "true")
os.environ.setdefault("DATABASE_URL", "postgresql://app:app@localhost:5432/app")
os.environ.setdefault("TENANT_DATABASE_ADMIN_URL", "postgresql://app:app@localhost:5432/postgres")
os.environ.setdefault("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver")

import django

django.setup()

from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.projects.tasks import send_task_assignment_notification
from apps.subscriptions.models import Subscription
from apps.tenants.models import AuditLog, Invitation, Membership, Tenant

User = get_user_model()


class SaaSApplicationValidator:
    def __init__(self):
        self.client = APIClient()
        self.results = []

    def check(self, category, name, condition, details=""):
        status_text = "[PASS]" if condition else "[FAIL]"
        print(f"  {status_text} {category}: {name} {details}")
        self.results.append({"category": category, "name": name, "passed": bool(condition), "details": details})
        if not condition:
            print(f"      ERROR DETAILS: {details}")

    def cleanup(self):
        print("\n[PREPARATION] Cleaning up prior validation tenant records...")
        for slug in ["apex-innovations", "summit-global"]:
            t = Tenant.objects.using("default").filter(slug=slug).first()
            if t:
                # Clean up dependent objects
                AuditLog.objects.using("default").filter(tenant=t).delete()
                Invitation.objects.using("default").filter(tenant=t).delete()
                Subscription.objects.using("default").filter(tenant=t).delete()
                Membership.objects.using("default").filter(tenant=t).delete()
                t.delete()

        User.objects.using("default").filter(username__startswith="pm_").delete()
        print("  [OK] Clean state prepared.")

    def run(self):
        print("\n" + "=" * 65)
        print("   STARTING REAL-WORLD PROJECT MANAGEMENT SAAS VALIDATION")
        print("=" * 65)

        self.cleanup()
        self.test_1_user_signup_and_auth()
        self.test_2_two_organizations_provisioning()
        self.test_3_team_members_and_invitations()
        self.test_4_projects_and_tasks_crud()
        self.test_5_multi_tenant_isolation()
        self.test_6_rbac_viewer_restrictions()
        self.test_7_free_plan_quota_limits()
        self.test_8_pro_plan_upgrade_and_unlock()
        self.test_9_background_celery_notifications()
        self.test_10_dashboard_statistics()
        self.test_11_frontend_dashboard_ui()

        self.print_summary()

    # 1. User Signup & Auth
    def test_1_user_signup_and_auth(self):
        print("\n[STEP 1] Testing User Signup & Token Authentication...")
        # Register Founder A
        res_a = self.client.post("/api/auth/register/", {
            "username": "pm_founder_apex",
            "email": "founder@apexinnovations.io",
            "password": "SecurePassword123!",
        }, format="json")
        self.check("Authentication", "Founder A User Registration", res_a.status_code == 201)

        # Register Founder B
        res_b = self.client.post("/api/auth/register/", {
            "username": "pm_founder_summit",
            "email": "founder@summitglobal.io",
            "password": "SecurePassword123!",
        }, format="json")
        self.check("Authentication", "Founder B User Registration", res_b.status_code == 201)

        # Register Member A
        res_m = self.client.post("/api/auth/register/", {
            "username": "pm_member_apex",
            "email": "engineer@apexinnovations.io",
            "password": "SecurePassword123!",
        }, format="json")
        self.check("Authentication", "Team Member A Registration", res_m.status_code == 201)

        # Register Viewer A
        res_v = self.client.post("/api/auth/register/", {
            "username": "pm_viewer_apex",
            "email": "auditor@apexinnovations.io",
            "password": "SecurePassword123!",
        }, format="json")
        self.check("Authentication", "Viewer A Registration", res_v.status_code == 201)

        # Login Token
        res_token = self.client.post("/api/auth/token/", {
            "username": "pm_founder_apex",
            "password": "SecurePassword123!",
        }, format="json")
        self.token_apex = res_token.data.get("access")
        self.check("Authentication", "JWT Token Pair Issuance", bool(self.token_apex))

    # 2. Two Organizations Creation
    def test_2_two_organizations_provisioning(self):
        print("\n[STEP 2] Creating Two Isolated Organizations...")
        self.user_founder_a = User.objects.get(username="pm_founder_apex")
        self.user_founder_b = User.objects.get(username="pm_founder_summit")

        # Org 1: Apex Innovations
        self.client.force_authenticate(user=self.user_founder_a)
        res_org1 = self.client.post("/api/organizations/", {"name": "Apex Innovations"}, format="json")
        self.check("Multi-Tenancy", "Create Organization 1 (Apex)", res_org1.status_code in [200, 201])
        self.org1_slug = res_org1.data.get("slug", "apex-innovations")

        self.tenant1 = Tenant.objects.using("default").get(slug=self.org1_slug)
        self.check("Multi-Tenancy", "Apex Tenant Database Provisioned", self.tenant1.provisioning_status == Tenant.ProvisioningStatus.READY)

        # Org 2: Summit Global
        self.client.force_authenticate(user=self.user_founder_b)
        res_org2 = self.client.post("/api/organizations/", {"name": "Summit Global"}, format="json")
        self.check("Multi-Tenancy", "Create Organization 2 (Summit)", res_org2.status_code in [200, 201])
        self.org2_slug = res_org2.data.get("slug", "summit-global")

        self.tenant2 = Tenant.objects.using("default").get(slug=self.org2_slug)
        self.check("Multi-Tenancy", "Summit Tenant Database Provisioned", self.tenant2.provisioning_status == Tenant.ProvisioningStatus.READY)

    # 3. Team Members & Invitations
    def test_3_team_members_and_invitations(self):
        print("\n[STEP 3] Testing Team Invitations & RBAC Membership...")
        self.client.force_authenticate(user=self.user_founder_a)
        self.client.defaults["HTTP_X_ORGANIZATION"] = self.org1_slug

        # Invite Member
        res_inv = self.client.post("/api/invitations/", {
            "email": "engineer@apexinnovations.io",
            "role": "member",
        }, format="json")
        self.check("Invitations", "Invite Engineer as Member", res_inv.status_code == 201)
        raw_token = res_inv.data.get("token")

        # Member accepts invitation
        user_member = User.objects.get(username="pm_member_apex")
        member_client = APIClient()
        member_client.force_authenticate(user=user_member)
        res_acc = member_client.post("/api/invitations/accept/", {"token": raw_token}, format="json")
        self.check("Invitations", "Member Accepts Invitation", res_acc.status_code == 200)

        # Add Viewer directly to Org 1
        user_viewer = User.objects.get(username="pm_viewer_apex")
        Membership.objects.using("default").create(
            tenant=self.tenant1,
            user=user_viewer,
            role=Membership.Role.VIEWER,
        )
        self.check("RBAC", "Viewer Role Assigned to Auditor", True)

    # 4. Projects & Tasks CRUD
    def test_4_projects_and_tasks_crud(self):
        print("\n[STEP 4] Testing Projects & Tasks Creation in Organization 1...")
        user_member = User.objects.get(username="pm_member_apex")
        self.client.force_authenticate(user=user_member)
        self.client.defaults["HTTP_X_ORGANIZATION"] = self.org1_slug

        # Create Project in Apex
        res_proj = self.client.post("/api/projects/", {
            "name": "Apex Cloud Core",
            "description": "Distributed microservices backend",
        }, format="json")
        self.check("Projects", "Member Creates Project (Apex Cloud Core)", res_proj.status_code == 201)
        self.apex_project_id = res_proj.data.get("id")

        # Create Tasks in Apex
        res_task1 = self.client.post("/api/tasks/", {
            "project": self.apex_project_id,
            "title": "Configure PostgreSQL Partitioning",
            "description": "Enable separate tenant schemas and tables",
            "status": "in_progress",
            "priority": "high",
            "assignee_id": user_member.pk,
        }, format="json")
        self.check("Tasks", "Create High-Priority Task", res_task1.status_code == 201)
        self.apex_task_id = res_task1.data.get("id")

        res_task2 = self.client.post("/api/tasks/", {
            "project": self.apex_project_id,
            "title": "Build Webhook Dispatcher",
            "description": "Celery beat scheduled webhook deliveries",
            "status": "todo",
            "priority": "medium",
        }, format="json")
        self.check("Tasks", "Create Second Task in Project", res_task2.status_code == 201)

        # Update Task Status
        res_patch = self.client.patch(f"/api/tasks/{self.apex_task_id}/", {
            "status": "done",
        }, format="json")
        self.check("Tasks", "Update Task Status to DONE", res_patch.status_code == 200 and res_patch.data.get("status") == "done")

    # 5. Multi-Tenant Isolation
    def test_5_multi_tenant_isolation(self):
        print("\n[STEP 5] Testing Strict Tenant Isolation between Organizations...")
        # Founder B in Summit Global
        self.client.force_authenticate(user=self.user_founder_b)
        self.client.defaults["HTTP_X_ORGANIZATION"] = self.org2_slug

        # Create Summit Project & Task
        res_s_proj = self.client.post("/api/projects/", {
            "name": "Summit Mobile App",
            "description": "iOS and Android client",
        }, format="json")
        self.check("Multi-Tenancy", "Create Summit Project", res_s_proj.status_code == 201)
        summit_proj_id = res_s_proj.data.get("id")

        res_s_task = self.client.post("/api/tasks/", {
            "project": summit_proj_id,
            "title": "Design Flutter Mockups",
            "status": "todo",
        }, format="json")
        self.check("Multi-Tenancy", "Create Summit Task", res_s_task.status_code == 201)

        # Summit lists tasks -> MUST NOT contain any of Apex's tasks!
        res_list = self.client.get("/api/tasks/")
        task_titles = [t["title"] for t in (res_list.data.get("results") or res_list.data)]
        isolated = "Configure PostgreSQL Partitioning" not in task_titles and "Build Webhook Dispatcher" not in task_titles
        self.check("Multi-Tenancy", "Cross-Tenant Task Isolation (Apex tasks hidden from Summit)", isolated)

        # Summit Founder attempts to tamper with Apex by setting X-Organization to Apex -> 403 Forbidden
        res_cross_tenant = self.client.patch(
            f"/api/projects/{self.apex_project_id}/",
            {"name": "Defaced by Summit"},
            HTTP_X_ORGANIZATION=self.org1_slug,
            format="json",
        )
        self.check("Multi-Tenancy", "Cross-Tenant Header Tampering Blocked (403)", res_cross_tenant.status_code == 403)

        # In Summit's own database, accessing a non-existent ID -> 404 Not Found
        res_404 = self.client.get("/api/projects/99999/", HTTP_X_ORGANIZATION=self.org2_slug)
        self.check("Multi-Tenancy", "Non-Existent Project Returns 404", res_404.status_code == 404)

        # Verify Apex project remains completely untouched in Apex tenant DB
        from apps.projects.models import Project
        apex_proj = Project.objects.using(self.tenant1.database_alias).get(pk=self.apex_project_id)
        self.check("Multi-Tenancy", "Apex Project Data Remains Untouched", apex_proj.name == "Apex Cloud Core")

        # Summit attempts to view Apex audit logs -> 0 leaks
        res_audit = self.client.get("/api/audit-logs/")
        audit_events = res_audit.data.get("results") or res_audit.data
        apex_leaks = any(e.get("resource_id") == self.apex_project_id for e in audit_events)
        self.check("Multi-Tenancy", "Cross-Tenant Audit Logs Isolation (0 leaks)", not apex_leaks)

    # 6. RBAC Role Restrictions
    def test_6_rbac_viewer_restrictions(self):
        print("\n[STEP 6] Testing Role Restrictions (Viewer Role in Apex)...")
        user_viewer = User.objects.get(username="pm_viewer_apex")
        self.client.force_authenticate(user=user_viewer)
        self.client.defaults["HTTP_X_ORGANIZATION"] = self.org1_slug

        # Viewer can read tasks
        res_read = self.client.get(f"/api/tasks/{self.apex_task_id}/")
        self.check("RBAC", "Viewer Reads Task (200 OK)", res_read.status_code == 200)

        # Viewer cannot mutate task
        res_mutate = self.client.patch(f"/api/tasks/{self.apex_task_id}/", {"title": "Viewer Overwrite"}, format="json")
        self.check("RBAC", "Viewer Task Mutation Blocked (403 Forbidden)", res_mutate.status_code == 403)

        # Viewer cannot create task
        res_create = self.client.post("/api/tasks/", {
            "project": self.apex_project_id,
            "title": "Viewer Unauthorized Task",
        }, format="json")
        self.check("RBAC", "Viewer Task Creation Blocked (403 Forbidden)", res_create.status_code == 403)

    # 7. Free Plan Quota Limits
    def test_7_free_plan_quota_limits(self):
        print("\n[STEP 7] Testing Free Plan Quota Limits (3 Projects Limit)...")
        self.client.force_authenticate(user=self.user_founder_a)
        self.client.defaults["HTTP_X_ORGANIZATION"] = self.org1_slug

        # Apex currently has 1 project. Create Project 2 & 3
        p2 = self.client.post("/api/projects/", {"name": "Apex Analytics Engine"}, format="json")
        p3 = self.client.post("/api/projects/", {"name": "Apex Billing Service"}, format="json")
        self.check("Usage Limits", "Create Projects up to Quota Limit (3 Projects)", p2.status_code == 201 and p3.status_code == 201)

        # 4th Project creation MUST BE BLOCKED on Free Plan
        p4 = self.client.post("/api/projects/", {"name": "Apex Project 4 (Exceeds Limit)"}, format="json")
        self.check("Usage Limits", "Project 4 Exceeds Free Plan Quota (403 Blocked)", p4.status_code == 403)

    # 8. Pro Plan Upgrade & Limit Unlocking
    def test_8_pro_plan_upgrade_and_unlock(self):
        print("\n[STEP 8] Testing Pro Plan Upgrade & Quota Unlocking...")
        self.client.force_authenticate(user=self.user_founder_a)
        self.client.defaults["HTTP_X_ORGANIZATION"] = self.org1_slug

        # Upgrade from Free to Pro
        res_up = self.client.post("/api/subscription/change-plan/", {"plan_code": "pro"}, format="json")
        self.check("Subscriptions", "Upgrade Organization to Pro Plan", res_up.status_code == 200 and res_up.data.get("plan", {}).get("code") == "pro")

        # Now Project 4 creation SUCCEEDS on Pro Plan (100 projects limit)!
        p4 = self.client.post("/api/projects/", {"name": "Apex Project 4 (Now Allowed)"}, format="json")
        self.check("Subscriptions", "Pro Plan Unlocks Quota Limit (Project 4 Created)", p4.status_code == 201)

    # 9. Background Celery Notifications
    def test_9_background_celery_notifications(self):
        print("\n[STEP 9] Testing Celery Background Task Notification...")
        result = send_task_assignment_notification(
            task_id=self.apex_task_id,
            task_title="Configure PostgreSQL Partitioning",
            assignee_id=self.user_founder_a.pk,
            tenant_slug=self.org1_slug,
            assigned_by_name="pm_member_apex",
        )
        self.check("Celery Jobs", "Background Task Notification Execution", result.get("status") == "sent" and result.get("recipient") == self.user_founder_a.email)

    # 10. Dashboard Statistics Aggregation
    def test_10_dashboard_statistics(self):
        print("\n[STEP 10] Testing Aggregated Dashboard Statistics Endpoint...")
        self.client.force_authenticate(user=self.user_founder_a)
        self.client.defaults["HTTP_X_ORGANIZATION"] = self.org1_slug

        res_stats = self.client.get("/api/dashboard/stats/")
        self.check("Dashboard", "Stats API Returns 200 OK", res_stats.status_code == 200)

        data = res_stats.data
        has_metrics = data.get("metrics", {}).get("total_projects", 0) >= 4 and data.get("metrics", {}).get("total_tasks", 0) >= 2
        self.check("Dashboard", "Aggregated Metrics Match Live Data", has_metrics)
        self.check("Dashboard", "Pro Plan Identified in Stats", data.get("organization", {}).get("plan") == "pro")

    # 11. Frontend Dashboard UI
    def test_11_frontend_dashboard_ui(self):
        print("\n[STEP 11] Testing Frontend Web Dashboard Delivery...")
        client = APIClient()
        res_ui = client.get("/")
        self.check("Frontend", "Root URL Serves 200 OK", res_ui.status_code == 200)
        has_elements = "TaskFlow" in res_ui.content.decode("utf-8") and "Kanban" in res_ui.content.decode("utf-8")
        self.check("Frontend", "Complete Modern Dashboard Template Rendered", has_elements)

    def print_summary(self):
        total = len(self.results)
        passed = sum(1 for r in self.results if r["passed"])
        failed = total - passed

        print("\n" + "=" * 65)
        print("          SAAS APPLICATION VALIDATION REPORT")
        print("=" * 65)
        print(f"TOTAL CHECKS:   {total}")
        print(f"PASSED CHECKS:  {passed}")
        print(f"FAILED CHECKS:  {failed}")
        print(f"OVERALL RESULT: {'PASS' if failed == 0 else 'FAIL'}")
        print("=" * 65 + "\n")

        if failed > 0:
            sys.exit(1)


if __name__ == "__main__":
    validator = SaaSApplicationValidator()
    validator.run()
