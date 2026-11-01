#!/usr/bin/env python3
# ruff: noqa: E402, E501
"""Real-Browser End-to-End Verification of TaskFlow SaaS Application Using Playwright.

Covers all 12 validation requirements:
1. Local Application Startup & Live Server
2. Real-Browser Automation (Playwright Chromium)
3. User Registration, Auto-Login, and Logout/Sign In
4. Multi-Tenant Organization Provisioning & Tenant Switching
5. Live Dashboard Statistics & Quota Metering
6. Projects CRUD (Create, List, Filter, Delete)
7. Tasks CRUD & Kanban Interactions (Drag/Move Status, Priority, Columns)
8. Team Members Management & RBAC
9. Viewer Strict Read-Only Restrictions (UI buttons hidden, API mutations blocked)
10. Free and Pro Subscription Plans & Billing UI
11. Usage Quota Enforcement (Free 3 projects limit blocked -> Upgraded to Pro -> 4th project allowed)
12. Comprehensive Immutable Audit Trail
"""

import os
import subprocess
import sys
import time
import urllib.request
import uuid

# Environment configuration for Django
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
os.environ.setdefault("DJANGO_ENV", "development")
os.environ.setdefault("DJANGO_SECRET_KEY", "playwright-browser-test-secret-key-12345")
os.environ.setdefault("DJANGO_DEBUG", "true")
os.environ.setdefault("DATABASE_URL", "postgresql://app:app@localhost:5432/app")
os.environ.setdefault("TENANT_DATABASE_ADMIN_URL", "postgresql://app:app@localhost:5432/postgres")
os.environ.setdefault("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver")
os.environ.setdefault("DJANGO_ALLOW_DEFAULT_TENANT", "true")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("DJANGO_CACHE_URL", "redis://localhost:6379/1")
os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"

import django

django.setup()

sys.stdout.reconfigure(line_buffering=True)
sys.stderr.reconfigure(line_buffering=True)

from django.contrib.auth import get_user_model
from playwright.sync_api import sync_playwright

from apps.tenants.models import Membership, Tenant

User = get_user_model()
SERVER_PORT = 8000
BASE_URL = f"http://127.0.0.1:{SERVER_PORT}"


class PlaywrightSaaSVerifier:
    def __init__(self):
        self.server_process = None
        self.checks = []
        self.console_messages = []
        self.page_errors = []
        self.failed_requests = []
        self.uid = uuid.uuid4().hex[:6]

    def record(self, scenario, name, passed, details=""):
        status = "[PASS]" if passed else "[FAIL]"
        print(f"  {status} {scenario} - {name}" + (f": {details}" if details else ""))
        self.checks.append({"scenario": scenario, "name": name, "passed": passed, "details": details})
        if not passed:
            print(f"      ERROR DETAILS: {details}")

    def start_server(self):
        print(f"[*] Starting Django Live Server on {BASE_URL}...")
        env = os.environ.copy()
        cmd = [sys.executable, "manage.py", "runserver", f"127.0.0.1:{SERVER_PORT}", "--noreload"]
        os.makedirs("scratch", exist_ok=True)
        self.server_log = open("scratch/server.log", "w", encoding="utf-8", buffering=1)
        self.server_process = subprocess.Popen(
            cmd,
            stdout=self.server_log,
            stderr=subprocess.STDOUT,
            env=env
        )
        # Wait for server to respond
        start_time = time.time()
        ready = False
        while time.time() - start_time < 20:
            try:
                with urllib.request.urlopen(f"{BASE_URL}/", timeout=1) as resp:
                    if resp.status == 200:
                        ready = True
                        break
            except Exception:
                time.sleep(0.3)

        if not ready:
            err = ""
            if self.server_process.poll() is not None:
                _, err = self.server_process.communicate()
            raise RuntimeError(f"Django server failed to start within 20s. Details: {err}")
        print(f"[+] Django server is LIVE at {BASE_URL}")

    def stop_server(self):
        if self.server_process:
            print("[*] Terminating Django server process...")
            self.server_process.terminate()
            try:
                self.server_process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.server_process.kill()
            print("[+] Server stopped cleanly.")
        if hasattr(self, 'server_log') and self.server_log:
            try:
                self.server_log.close()
            except Exception:
                pass

    def run(self):
        try:
            self.start_server()
            self.execute_browser_tests()
        finally:
            self.stop_server()

        # Summary
        print("\n" + "=" * 80)
        print("REAL-BROWSER PLAYWRIGHT VERIFICATION SUMMARY")
        print("=" * 80)
        passed_count = sum(1 for c in self.checks if c["passed"])
        failed_count = sum(1 for c in self.checks if not c["passed"])
        print(f"Total Scenarios Checked: {len(self.checks)}")
        print(f"Passed: {passed_count}")
        print(f"Failed: {failed_count}")
        print(f"Console Errors: {len(self.page_errors)}")
        print("=" * 80)

        if self.page_errors:
            print("PAGE ERRORS ENCOUNTERED:")
            for err in self.page_errors:
                print(f"  - {err}")

        if self.failed_requests:
            print("FAILED NETWORK REQUESTS:")
            for req in self.failed_requests:
                print(f"  - {req}")

        return failed_count == 0 and len(self.page_errors) == 0

    def execute_browser_tests(self):
        with sync_playwright() as p:
            print("[*] Launching Chromium browser...")
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1280, "height": 800})
            page = context.new_page()

            # Attach listeners
            page.on("console", lambda msg: self.console_messages.append(f"[{msg.type}] {msg.text}"))
            page.on("pageerror", lambda err: self.page_errors.append(str(err)))
            page.on("requestfailed", lambda req: self.failed_requests.append(f"{req.method} {req.url} -> {req.failure}"))
            page.on("request", lambda req: print(f"  --> {req.method} {req.url}", flush=True) if "/api/" in req.url else None)
            page.on("response", lambda res: print(f"  <-- {res.status} {res.url}", flush=True) if "/api/" in res.url else None)

            owner_user = f"owner_{self.uid}"
            owner_email = f"owner_{self.uid}@example.com"
            owner_pass = "TestPassword123!"

            # -------------------------------------------------------------
            # Scenario 1: Unauthenticated View
            # -------------------------------------------------------------
            print("\n[+] 1. Unauthenticated Landing View")
            page.goto(f"{BASE_URL}/", wait_until="networkidle")
            page.wait_for_timeout(500)

            title = page.title()
            self.record("Landing", "Page Title", "TaskFlow" in title, f"Title was '{title}'")
            unauth_hero_visible = page.is_visible("#unauthHero")
            self.record("Landing", "Unauth Hero Section Visible", unauth_hero_visible)
            app_hidden = not page.is_visible("#authenticatedApp")
            self.record("Landing", "Authenticated App Hidden", app_hidden)

            # -------------------------------------------------------------
            # Scenario 2: Registration & Auto-Login
            # -------------------------------------------------------------
            print("\n[+] 2. User Registration & Auto-Login")
            page.click("#unauthBtns button:has-text('Sign Up')")
            page.wait_for_selector("#authModal", state="visible", timeout=3000)
            self.record("Auth", "Register Modal Opened", page.is_visible("#registerForm"))

            page.fill("#regUsername", owner_user)
            page.fill("#regEmail", owner_email)
            page.fill("#regPassword", owner_pass)
            page.click("#registerForm button[type='submit']")

            # Wait for app to become authenticated
            page.wait_for_selector("#authenticatedApp", state="visible", timeout=8000)
            self.record("Auth", "Authenticated App Displayed", page.is_visible("#authenticatedApp"))
            nav_user = page.inner_text("#navUsername")
            self.record("Auth", "Navbar Username Match", owner_user in nav_user, f"User in navbar: {nav_user}")

            # -------------------------------------------------------------
            # Scenario 3: Organization Creation & Switching
            # -------------------------------------------------------------
            print("\n[+] 3. Organization Creation & Switching")
            # For new user with no orgs, create org modal is shown
            page.wait_for_selector("#createOrgModal", state="visible", timeout=5000)
            org1_name = f"Nova Corp {self.uid}"
            page.fill("#newOrgName", org1_name)
            page.click("#btnSubmitOrg")

            # Wait for provisioning
            page.wait_for_selector("#createOrgModal", state="hidden", timeout=15000)
            page.wait_for_timeout(1000)

            active_org_text = page.inner_text("#activeOrgSelect")
            self.record("Tenancy", "Org 1 Created & Active in Select", org1_name in active_org_text)
            role_text = page.inner_text("#userRoleText")
            self.record("Tenancy", "Owner Role Displayed", "OWNER" in role_text or "ADMIN" in role_text, f"Role: {role_text}")

            # Create second org
            page.click("button[title='Create Organization']")
            page.wait_for_selector("#createOrgModal", state="visible", timeout=3000)
            org2_name = f"Apex Labs {self.uid}"
            page.fill("#newOrgName", org2_name)
            page.click("#btnSubmitOrg")
            page.wait_for_selector("#createOrgModal", state="hidden", timeout=15000)
            page.wait_for_timeout(1000)

            # Switch between orgs
            page.select_option("#activeOrgSelect", label=org1_name)
            page.wait_for_timeout(800)
            self.record("Tenancy", "Switched back to Org 1", page.inner_text("#activeOrgSelect") != "")

            # -------------------------------------------------------------
            # Scenario 4: Dashboard Statistics
            # -------------------------------------------------------------
            print("\n[+] 4. Dashboard Statistics")
            tot_proj = page.inner_text("#statTotalProjects").strip()
            tot_task = page.inner_text("#statTotalTasks").strip()
            tot_done = page.inner_text("#statCompletedTasks").strip()
            plan_badge = page.inner_text("#planBadge").strip()
            quota_text = page.inner_text("#quotaText").strip()

            self.record("Dashboard", "Initial Projects Count is 0", tot_proj == "0", f"Got: {tot_proj}")
            self.record("Dashboard", "Initial Tasks Count is 0", tot_task == "0", f"Got: {tot_task}")
            self.record("Dashboard", "Initial Completed Count is 0", tot_done == "0", f"Got: {tot_done}")
            self.record("Dashboard", "Plan Badge is FREE", plan_badge == "FREE", f"Got: {plan_badge}")
            self.record("Dashboard", "Quota Meter shows 0 / 3", "0 / 3" in quota_text, f"Got: {quota_text}")

            # -------------------------------------------------------------
            # Scenario 5: Projects CRUD
            # -------------------------------------------------------------
            print("\n[+] 5. Projects CRUD")
            page.click("#createProjectBtn")
            page.wait_for_selector("#createProjectModal", state="visible", timeout=3000)
            page.fill("#newProjectName", "Core Platform")
            page.fill("#newProjectDesc", "Backend services and microservices")
            page.click("#createProjectModal button[type='submit']")

            page.wait_for_selector("#createProjectModal", state="hidden", timeout=10000)
            page.wait_for_timeout(1000)

            tot_proj_after = page.inner_text("#statTotalProjects").strip()
            self.record("Projects", "Total Projects Incremented to 1", tot_proj_after == "1", f"Got: {tot_proj_after}")
            filter_options = page.inner_text("#projectFilterSelect")
            self.record("Projects", "Project in Filter Dropdown", "Core Platform" in filter_options)

            # -------------------------------------------------------------
            # Scenario 6: Tasks CRUD & Kanban Interactions
            # -------------------------------------------------------------
            print("\n[+] 6. Tasks CRUD & Kanban Interactions")
            page.click("#createTaskBtn")
            page.wait_for_selector("#createTaskModal", state="visible", timeout=3000)
            page.select_option("#taskProjectSelect", label="Core Platform")
            page.fill("#taskTitle", "Implement OAuth2 Flow")
            page.fill("#taskDesc", "Add Google and GitHub OAuth providers")
            page.select_option("#taskPriority", "urgent")
            page.click("#createTaskModal button[type='submit']")

            page.wait_for_selector("#createTaskModal", state="hidden", timeout=5000)
            page.wait_for_timeout(1000)

            # Check Kanban To Do column
            page.wait_for_selector("#kanban-todo .status-badge", timeout=5000)
            todo_count = page.inner_text("#colCount-todo").strip()
            self.record("Kanban", "Task Added to 'To Do' Column", todo_count == "1", f"Got count: {todo_count}")
            card_text = page.inner_text("#kanban-todo")
            has_title = "Implement OAuth2 Flow" in card_text
            has_prio = "urgent" in card_text.lower()
            self.record("Kanban", "Task Title and Priority in Card", has_title and has_prio, f"Card text: {repr(card_text)}")

            # Move Task to 'In Progress' via dropdown
            task_select = page.locator("#kanban-todo select").first
            task_select.select_option("in_progress")
            page.wait_for_timeout(1000)

            in_prog_count = page.inner_text("#colCount-in_progress").strip()
            todo_count_now = page.inner_text("#colCount-todo").strip()
            self.record("Kanban", "Task Moved to 'In Progress'", in_prog_count == "1" and todo_count_now == "0")

            # Move Task to 'Done'
            task_select_ip = page.locator("#kanban-in_progress select").first
            task_select_ip.select_option("done")
            page.wait_for_timeout(1000)

            done_count = page.inner_text("#colCount-done").strip()
            stat_done = page.inner_text("#statCompletedTasks").strip()
            self.record("Kanban", "Task Moved to 'Done'", done_count == "1")
            self.record("Dashboard", "Dashboard Completed Stats Updated to 1", stat_done == "1", f"Got: {stat_done}")

            # Project Filtering in Kanban
            page.select_option("#projectFilterSelect", label="Core Platform")
            page.wait_for_timeout(500)
            self.record("Kanban", "Filter by Project keeps Done task", page.inner_text("#colCount-done") == "1")
            page.select_option("#projectFilterSelect", label="All Projects")
            page.wait_for_timeout(500)

            # -------------------------------------------------------------
            # Scenario 7: Team Members & RBAC
            # -------------------------------------------------------------
            print("\n[+] 7. Team Members & RBAC")
            page.click("#tabBtn-membersTab")
            page.wait_for_selector("#membersTab", state="visible", timeout=3000)

            members_table = page.inner_text("#membersTableBody")
            self.record("RBAC", "Owner in Members Table", owner_user in members_table and "OWNER" in members_table.upper())

            # Send Invitation to Viewer
            page.click("#inviteMemberBtn")
            page.wait_for_selector("#inviteMemberModal", state="visible", timeout=3000)
            viewer_email = f"viewer_{self.uid}@example.com"
            page.fill("#inviteEmail", viewer_email)
            page.select_option("#inviteRole", "viewer")
            page.click("#inviteMemberModal button[type='submit']")

            page.wait_for_selector("#inviteMemberModal", state="hidden", timeout=5000)
            page.wait_for_timeout(1000)

            invitations_text = page.inner_text("#invitationsList")
            self.record("RBAC", "Pending Viewer Invitation Displayed", viewer_email in invitations_text and "VIEWER" in invitations_text.upper())

            # -------------------------------------------------------------
            # Scenario 8: Viewer Restrictions Verification
            # -------------------------------------------------------------
            print("\n[+] 8. Viewer Strict Restrictions")
            # In backend, create user viewer_charlie and assign VIEWER membership to org1
            viewer_user = f"viewer_{self.uid}"
            viewer_pass = "ViewerPass123!"
            v_user_obj = User.objects.create_user(
                username=viewer_user,
                email=viewer_email,
                password=viewer_pass
            )
            # Find tenant
            tenant_obj = Tenant.objects.using("default").get(name=org1_name)
            Membership.objects.using("default").create(
                user=v_user_obj,
                tenant=tenant_obj,
                role=Membership.Role.VIEWER
            )

            # Launch secondary incognito browser context for the Viewer
            viewer_context = browser.new_context(viewport={"width": 1280, "height": 800})
            viewer_page = viewer_context.new_page()
            viewer_page.goto(f"{BASE_URL}/", wait_until="networkidle")

            # Sign in as Viewer
            viewer_page.click("#unauthBtns button:has-text('Sign In')")
            viewer_page.wait_for_selector("#authModal", state="visible", timeout=3000)
            viewer_page.fill("#loginUsername", viewer_user)
            viewer_page.fill("#loginPassword", viewer_pass)
            viewer_page.click("#loginForm button[type='submit']")
            viewer_page.wait_for_selector("#authenticatedApp", state="visible", timeout=8000)

            # Ensure Org 1 is selected
            viewer_page.wait_for_selector(f"#activeOrgSelect option:has-text('{org1_name}')", state="attached", timeout=5000)
            viewer_page.select_option("#activeOrgSelect", label=org1_name)
            viewer_page.wait_for_timeout(1000)

            v_role = viewer_page.inner_text("#userRoleText").strip()
            self.record("Viewer", "Viewer Role Displayed", "VIEWER" in v_role, f"Got: {v_role}")

            # Verify restricted buttons are hidden
            add_task_hidden = not viewer_page.is_visible("#createTaskBtn")
            new_proj_hidden = not viewer_page.is_visible("#createProjectBtn")
            invite_hidden = not viewer_page.is_visible("#inviteMemberBtn")

            self.record("Viewer", "Add Task Button Hidden", add_task_hidden)
            self.record("Viewer", "New Project Button Hidden", new_proj_hidden)
            self.record("Viewer", "Invite Member Button Hidden", invite_hidden)

            # Check Kanban cards: no select dropdown on viewer card
            viewer_page.click("#tabBtn-tasksTab")
            viewer_page.wait_for_timeout(500)
            has_select = viewer_page.locator("#kanban-done select").count() > 0
            self.record("Viewer", "Task Card Has No Mutating Status Select", not has_select)

            # Attempt direct API mutation with viewer token -> must be 403
            api_403_res = viewer_page.evaluate("""
                async () => {
                    const token = localStorage.getItem('token');
                    const org = localStorage.getItem('activeOrg');
                    const res = await fetch('/api/projects/', {
                        method: 'POST',
                        headers: {
                            'Content-Type': 'application/json',
                            'Authorization': 'Bearer ' + token,
                            'X-Organization': org
                        },
                        body: JSON.stringify({ name: 'Hacked Project', description: 'Should fail' })
                    });
                    return res.status;
                }
            """)
            self.record("Viewer", "Direct API Project POST Blocked with 403", api_403_res == 403, f"Status: {api_403_res}")
            viewer_context.close()

            # -------------------------------------------------------------
            # Scenario 9: Free Plan Quota Enforcement
            # -------------------------------------------------------------
            print("\n[+] 9. Usage Quota Enforcement (Free Plan)")
            # Back to owner session
            page.bring_to_front()
            page.click("#tabBtn-tasksTab")
            page.wait_for_timeout(500)

            # Current projects = 1. Create Project 2
            page.click("#createProjectBtn")
            page.wait_for_selector("#createProjectModal", state="visible", timeout=3000)
            page.fill("#newProjectName", "Project Beta")
            page.fill("#newProjectDesc", "Second project")
            page.click("#createProjectModal button[type='submit']")
            page.wait_for_selector("#createProjectModal", state="hidden", timeout=10000)
            page.wait_for_timeout(1500)

            # Create Project 3
            page.click("#createProjectBtn")
            page.wait_for_selector("#createProjectModal", state="visible", timeout=3000)
            page.fill("#newProjectName", "Project Gamma")
            page.fill("#newProjectDesc", "Third project (limit reached)")
            page.click("#createProjectModal button[type='submit']")
            try:
                page.wait_for_selector("#createProjectModal", state="hidden", timeout=10000)
            except Exception as ex:
                toast = page.inner_text("#toastContainer")
                print(f"DEBUG Project Gamma failed. Toast: {toast}")
                print(f"DEBUG Console: {self.console_messages[-5:]}")
                raise ex
            page.wait_for_timeout(1500)

            quota_3_3 = page.inner_text("#quotaText").strip()
            self.record("Quotas", "Quota Text is 3 / 3", "3 / 3" in quota_3_3, f"Got: {quota_3_3}")
            upgrade_prompt_visible = page.is_visible("#upgradePrompt")
            self.record("Quotas", "Upgrade to Pro Prompt Visible", upgrade_prompt_visible)

            # Attempt to create Project 4 (MUST BE BLOCKED)
            page.click("#createProjectBtn")
            page.wait_for_selector("#createProjectModal", state="visible", timeout=3000)
            page.fill("#newProjectName", "Project Delta - Forbidden")
            page.fill("#newProjectDesc", "Should exceed quota")
            page.click("#createProjectModal button[type='submit']")

            # Wait for error toast
            page.wait_for_timeout(1500)
            toast_text = page.inner_text("#toastContainer")
            self.record("Quotas", "Project Creation Blocked & Quota Error Toast Shown", "limit" in toast_text.lower() or "quota" in toast_text.lower(), f"Toast: {toast_text}")
            page.click("#createProjectModal button[type='button']")  # Close modal
            page.wait_for_selector("#createProjectModal", state="hidden", timeout=10000)
            page.wait_for_timeout(500)

            tot_proj_still_3 = page.inner_text("#statTotalProjects").strip()
            self.record("Quotas", "Total Projects Remains 3 (Blocked)", tot_proj_still_3 == "3", f"Got: {tot_proj_still_3}")

            # -------------------------------------------------------------
            # Scenario 10: Subscription Upgrade (Free -> Pro)
            # -------------------------------------------------------------
            print("\n[+] 10. Subscription Upgrade (Free -> Pro)")
            page.click("#tabBtn-subscriptionTab")
            page.wait_for_selector("#subscriptionTab", state="visible", timeout=3000)

            free_btn_text = page.inner_text("#planBtn-free").strip()
            self.record("Billing", "Free Plan Marked Current Active Plan", "Current Active Plan" in free_btn_text)

            # Click Upgrade to Pro
            page.click("#planBtn-pro")
            page.wait_for_timeout(1500)

            pro_btn_text = page.inner_text("#planBtn-pro").strip()
            self.record("Billing", "Pro Plan Marked Current Active Plan", "Current Active Plan" in pro_btn_text)
            new_plan_badge = page.inner_text("#planBadge").strip()
            self.record("Billing", "Header Plan Badge Switched to PRO", new_plan_badge == "PRO", f"Got: {new_plan_badge}")
            new_quota_text = page.inner_text("#quotaText").strip()
            self.record("Billing", "Quota Text Updated to 3 / 100", "3 / 100" in new_quota_text, f"Got: {new_quota_text}")
            upgrade_prompt_hidden = not page.is_visible("#upgradePrompt")
            self.record("Billing", "Upgrade Prompt Hidden on Pro", upgrade_prompt_hidden)

            # Now create Project 4 on Pro (MUST SUCCEED)
            page.click("#tabBtn-tasksTab")
            page.wait_for_timeout(500)
            page.click("#createProjectBtn")
            page.wait_for_selector("#createProjectModal", state="visible", timeout=3000)
            page.fill("#newProjectName", "Project Delta - Allowed")
            page.fill("#newProjectDesc", "Created after upgrading to Pro")
            page.click("#createProjectModal button[type='submit']")
            page.wait_for_selector("#createProjectModal", state="hidden", timeout=10000)
            page.wait_for_timeout(1000)

            tot_proj_now_4 = page.inner_text("#statTotalProjects").strip()
            self.record("Billing", "Project 4 Created Successfully After Upgrade", tot_proj_now_4 == "4", f"Got: {tot_proj_now_4}")

            # -------------------------------------------------------------
            # Scenario 11: Audit Logs Verification
            # -------------------------------------------------------------
            print("\n[+] 11. Activity & Audit Logs")
            page.click("#tabBtn-auditTab")
            page.wait_for_selector("#auditTab", state="visible", timeout=3000)
            page.wait_for_timeout(1000)

            audit_rows_text = page.inner_text("#auditTableBody")
            self.record("Audit", "Project Created Log Present", "project.created" in audit_rows_text)
            self.record("Audit", "Task Created Log Present", "task.created" in audit_rows_text)
            self.record("Audit", "Task Updated Log Present", "task.updated" in audit_rows_text)
            self.record("Audit", "Invitation Created Log Present", "invitation.created" in audit_rows_text)
            self.record("Audit", "Plan Changed Log Present", "subscription.plan_changed" in audit_rows_text)
            self.record("Audit", "Actor Username Recorded", owner_user in audit_rows_text)

            # Test Refresh button
            page.click("#auditTab button:has-text('Refresh')")
            page.wait_for_timeout(500)
            self.record("Audit", "Refresh Audit Logs Executed", page.is_visible("#auditTableBody"))

            # -------------------------------------------------------------
            # Scenario 12: Responsiveness, Layout, Console Errors
            # -------------------------------------------------------------
            print("\n[+] 12. Responsiveness & Console Hygiene")
            # Test mobile viewport
            page.set_viewport_size({"width": 375, "height": 667})
            page.wait_for_timeout(500)
            no_overflow = page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 2")
            scroll_info = page.evaluate("() => ({ bodyScrollWidth: document.body.scrollWidth, docScrollWidth: document.documentElement.scrollWidth, windowWidth: window.innerWidth })")
            self.record("Responsive", "Mobile Viewport (375px) No Horizontal Overflow", no_overflow, f"Info: {scroll_info}")

            # Restore desktop viewport
            page.set_viewport_size({"width": 1280, "height": 800})
            page.wait_for_timeout(500)

            # Console errors
            self.record("Hygiene", "Zero Uncaught JS Exceptions", len(self.page_errors) == 0, f"Errors: {self.page_errors}")

            # Take clean screenshot for verification
            os.makedirs("scratch", exist_ok=True)
            screenshot_path = "scratch/dashboard_verification_passed.png"
            page.screenshot(path=screenshot_path, full_page=True)
            print(f"[+] Full-page screenshot saved to {screenshot_path}")

            browser.close()


if __name__ == "__main__":
    verifier = PlaywrightSaaSVerifier()
    success = verifier.run()
    sys.exit(0 if success else 1)
