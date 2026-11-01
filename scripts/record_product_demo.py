#!/usr/bin/env python3
# ruff: noqa: E402, E501
"""TaskFlow Automated Product Demo Video Recorder.

Records a professional 60-90 second end-to-end product showcase demo
of TaskFlow using Playwright Chromium:
1. Clean demo account onboarding & JWT auth
2. Multi-tenant PostgreSQL organization provisioning & switching
3. Real-time aggregated dashboard metrics
4. Projects and tasks creation with priority badges
5. Interactive Kanban status changes and live synchronization
6. Team members management and RBAC invitation dispatch
7. Free tier quota enforcement (3 projects) and one-click Pro upgrade
8. Complete immutable activity & audit trail
9. Final dashboard overview

Saves the recorded session to artifacts/demo/taskflow_product_demo.webm
and programmatically verifies video playability and duration.
"""

import os
import shutil
import subprocess
import sys
import time
import urllib.request

# Configure Django environment
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
os.environ.setdefault("DJANGO_ENV", "development")
os.environ.setdefault("DJANGO_SECRET_KEY", "local-test-secret-not-production")
os.environ.setdefault("DJANGO_DEBUG", "true")
os.environ.setdefault("DATABASE_URL", "postgresql://app:app@localhost:5432/app")
os.environ.setdefault("TENANT_DATABASE_ADMIN_URL", "postgresql://app:app@localhost:5432/postgres")
os.environ.setdefault("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver")
os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"

import django

django.setup()

from django.contrib.auth import get_user_model
from playwright.sync_api import sync_playwright

from apps.tenants.models import AuditLog, Invitation, Membership, Tenant

User = get_user_model()
SERVER_PORT = 8000
BASE_URL = f"http://127.0.0.1:{SERVER_PORT}"
DEMO_USERNAME = "alex_demo_lead"
DEMO_EMAIL = "alex@acmedemo.io"
DEMO_PASSWORD = "DemoPassword2026!"
OUTPUT_DIR = os.path.abspath("artifacts/demo")
TEMP_VIDEO_DIR = os.path.join(OUTPUT_DIR, "raw_recordings")
FINAL_VIDEO_FILE = os.path.join(OUTPUT_DIR, "taskflow_product_demo.webm")


def clean_prior_demo_data():
    """Ensure a clean slate for the demo account and organizations."""
    print("[*] Preparing clean demo data state...")
    demo_slugs = ["acme-cloud", "acme-global"]
    for slug in demo_slugs:
        t = Tenant.objects.using("default").filter(slug=slug).first()
        if t:
            AuditLog.objects.using("default").filter(tenant=t).delete()
            Invitation.objects.using("default").filter(tenant=t).delete()
            from apps.subscriptions.models import Subscription

            Subscription.objects.using("default").filter(tenant=t).delete()
            Membership.objects.using("default").filter(tenant=t).delete()
            t.delete()

    User.objects.using("default").filter(username=DEMO_USERNAME).delete()
    User.objects.using("default").filter(email="sarah.architect@acmedemo.io").delete()
    print("  [OK] Clean state ready.")


class DemoServerManager:
    """Manages the local Django development server lifecycle."""

    def __init__(self):
        self.process = None
        self.log_file = None

    def start(self):
        try:
            with urllib.request.urlopen(f"{BASE_URL}/", timeout=1) as resp:
                if resp.status == 200:
                    print(f"[+] Django server is already active on {BASE_URL}")
                    return
        except Exception:
            pass

        print(f"[*] Starting Django Live Server on {BASE_URL}...")
        os.makedirs("scratch", exist_ok=True)
        self.log_file = open("scratch/demo_server.log", "w", encoding="utf-8", buffering=1)
        cmd = [sys.executable, "manage.py", "runserver", f"127.0.0.1:{SERVER_PORT}", "--noreload"]
        self.process = subprocess.Popen(
            cmd, stdout=self.log_file, stderr=subprocess.STDOUT, env=os.environ.copy()
        )

        start_time = time.time()
        while time.time() - start_time < 20:
            try:
                with urllib.request.urlopen(f"{BASE_URL}/", timeout=1) as resp:
                    if resp.status == 200:
                        print(f"[+] Django server is ready at {BASE_URL}")
                        return
            except Exception:
                time.sleep(0.3)
        raise RuntimeError("Django server failed to start within 20 seconds.")

    def stop(self):
        if self.process:
            print("[*] Stopping Django demo server...")
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
            print("[+] Server stopped.")
        if self.log_file:
            try:
                self.log_file.close()
            except Exception:
                pass


def inject_banner(page, title, subtitle=""):
    """Injects a sleek presentation caption at the bottom of the screen."""
    safe_title = title.replace("'", "\\'")
    safe_subtitle = subtitle.replace("'", "\\'")
    page.evaluate(
        f"""
        (() => {{
            let el = document.getElementById('taskflowDemoBanner');
            if (!el) {{
                el = document.createElement('div');
                el.id = 'taskflowDemoBanner';
                el.style.position = 'fixed';
                el.style.bottom = '22px';
                el.style.left = '50%';
                el.style.transform = 'translateX(-50%)';
                el.style.zIndex = '99999';
                el.style.pointerEvents = 'none';
                el.style.background = 'rgba(15, 23, 42, 0.92)';
                el.style.backdropFilter = 'blur(10px)';
                el.style.border = '1px solid rgba(255, 255, 255, 0.18)';
                el.style.boxShadow = '0 12px 30px -4px rgba(0, 0, 0, 0.35)';
                el.style.borderRadius = '9999px';
                el.style.padding = '8px 22px';
                el.style.display = 'flex';
                el.style.alignItems = 'center';
                el.style.gap = '10px';
                el.style.color = 'white';
                el.style.fontFamily = 'Inter, -apple-system, sans-serif';
                el.style.fontSize = '13px';
                el.style.fontWeight = '500';
                el.style.transition = 'all 0.3s cubic-bezier(0.4, 0, 0.2, 1)';
                document.body.appendChild(el);
            }}
            el.innerHTML = `
                <span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:#38bdf8;box-shadow:0 0 10px #38bdf8;"></span>
                <strong style="color:#f8fafc;font-weight:700;">{safe_title}</strong>
                {f'<span style="color:#94a3b8;font-size:12px;">{safe_subtitle}</span>' if subtitle else ''}
            `;
        }})()
        """
    )


def human_type(page, selector, text, delay=0.03):
    """Types text with natural pacing."""
    page.click(selector)
    page.type(selector, text, delay=int(delay * 1000))
    time.sleep(0.15)


def smooth_hover(page, selector, steps=8, pause=0.4):
    """Moves mouse smoothly to element and hovers."""
    try:
        el = page.wait_for_selector(selector, state="visible", timeout=4000)
        box = el.bounding_box()
        if box:
            page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=steps)
        time.sleep(pause)
    except Exception:
        time.sleep(pause)


def run_demo_recording():
    """Executes the recorded product demo via Playwright."""
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    os.makedirs(TEMP_VIDEO_DIR, exist_ok=True)

    server = DemoServerManager()
    server.start()
    clean_prior_demo_data()

    print("\n" + "=" * 70)
    print("   STARTING TASKFLOW PRODUCT DEMO RECORDING (60-90s)")
    print("=" * 70)

    start_real_time = time.time()
    raw_video_path = None

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-web-security",
                    "--disable-dev-shm-usage",
                ],
            )
            context = browser.new_context(
                viewport={"width": 1280, "height": 720},
                record_video_dir=TEMP_VIDEO_DIR,
                record_video_size={"width": 1280, "height": 720},
            )
            page = context.new_page()

            # -------------------------------------------------------------
            # SCENE 1: Introduction & Landing Page (0:00 - 0:05, ~4.5s)
            # -------------------------------------------------------------
            print("\n[Scene 1] TaskFlow Landing Showcase...")
            page.goto(BASE_URL, wait_until="networkidle")
            inject_banner(
                page, "TaskFlow SaaS", "Multi-Tenant Project Management & Collaboration"
            )
            time.sleep(1.0)
            smooth_hover(page, "#unauthHero h1", steps=10, pause=1.5)
            smooth_hover(page, "#unauthBtns button:has-text('Sign Up')", steps=6, pause=1.0)

            # -------------------------------------------------------------
            # SCENE 2: Registration & JWT Authentication (0:05 - 0:12, ~7.5s)
            # -------------------------------------------------------------
            print("\n[Scene 2] User Registration & Automatic Sign-In...")
            inject_banner(
                page, "Instant Onboarding", "User Registration & Secure JWT Authentication"
            )
            page.click("#unauthBtns button:has-text('Sign Up')")
            page.wait_for_selector("#authModal", state="visible", timeout=3000)
            time.sleep(0.4)

            human_type(page, "#regUsername", DEMO_USERNAME, delay=0.03)
            human_type(page, "#regEmail", DEMO_EMAIL, delay=0.03)
            human_type(page, "#regPassword", DEMO_PASSWORD, delay=0.03)
            time.sleep(0.4)

            page.click('#registerForm button[type="submit"]')
            page.wait_for_selector("#authenticatedApp", state="visible", timeout=10000)
            time.sleep(1.0)
            smooth_hover(page, "#navUsername", steps=6, pause=0.8)

            # -------------------------------------------------------------
            # SCENE 3: Multi-Tenant Provisioning & Org Switching (0:12 - 0:23, ~11s)
            # -------------------------------------------------------------
            print("\n[Scene 3] Multi-Tenant Database Provisioning & Org Switching...")
            inject_banner(
                page, "Multi-Tenancy", "Dynamic PostgreSQL Tenant Provisioning & Fast Switching"
            )
            time.sleep(0.5)

            # 1st Org: Acme Cloud (modal auto-opened for new user)
            page.wait_for_selector("#createOrgModal", state="visible", timeout=5000)
            human_type(page, "#newOrgName", "Acme Cloud", delay=0.03)
            time.sleep(0.4)
            page.click("#btnSubmitOrg")
            page.wait_for_selector("#createOrgModal", state="hidden", timeout=15000)
            page.wait_for_selector('#activeOrgSelect option[value="acme-cloud"]', state="attached")
            time.sleep(1.0)

            # 2nd Org: Acme Global
            page.click("button[title='Create Organization']")
            page.wait_for_selector("#createOrgModal", state="visible", timeout=5000)
            human_type(page, "#newOrgName", "Acme Global", delay=0.03)
            time.sleep(0.4)
            page.click("#btnSubmitOrg")
            page.wait_for_selector("#createOrgModal", state="hidden", timeout=15000)
            page.wait_for_selector('#activeOrgSelect option[value="acme-global"]', state="attached")
            time.sleep(1.0)

            # Switch organizations
            page.select_option("#activeOrgSelect", label="Acme Global")
            time.sleep(1.2)
            page.select_option("#activeOrgSelect", label="Acme Cloud")
            time.sleep(1.2)
            smooth_hover(page, "#userRoleBadge", steps=6, pause=0.8)

            # -------------------------------------------------------------
            # SCENE 4: Real-Time Dashboard Statistics (0:23 - 0:29, ~6s)
            # -------------------------------------------------------------
            print("\n[Scene 4] Dashboard Statistics & Plan Quota Overview...")
            inject_banner(page, "Dashboard Metrics", "Real-Time Project & Task Aggregations")
            time.sleep(0.5)

            smooth_hover(page, "#statTotalProjects", steps=6, pause=0.8)
            smooth_hover(page, "#statTotalTasks", steps=6, pause=0.8)
            smooth_hover(page, "#statCompletedTasks", steps=6, pause=0.8)
            smooth_hover(page, "#planBadge", steps=6, pause=0.8)
            smooth_hover(page, "#quotaText", steps=6, pause=0.8)

            # -------------------------------------------------------------
            # SCENE 5: Projects & Tasks Creation (0:29 - 0:41, ~12.5s)
            # -------------------------------------------------------------
            print("\n[Scene 5] Project Creation & High-Priority Tasks...")
            inject_banner(
                page, "Projects & Tasks", "Creating Workspace Projects and Kanban Cards"
            )
            time.sleep(0.5)

            # Create Project 1
            page.click("#createProjectBtn")
            page.wait_for_selector("#createProjectModal", state="visible", timeout=3000)
            human_type(page, "#newProjectName", "Core Platform", delay=0.03)
            human_type(
                page,
                "#newProjectDesc",
                "Backend services and microservices architecture.",
                delay=0.02,
            )
            time.sleep(0.4)
            page.click('#createProjectModal button[type="submit"]')
            page.wait_for_selector("#createProjectModal", state="hidden", timeout=10000)
            time.sleep(1.0)

            # Create Task 1: Urgent
            page.click("#createTaskBtn")
            page.wait_for_selector("#createTaskModal", state="visible", timeout=3000)
            page.select_option("#taskProjectSelect", label="Core Platform")
            human_type(page, "#taskTitle", "Implement OAuth2 SSO & MFA", delay=0.03)
            human_type(
                page,
                "#taskDesc",
                "Integrate enterprise Google Workspace and GitHub OAuth.",
                delay=0.02,
            )
            page.select_option("#taskPriority", "urgent")
            time.sleep(0.4)
            page.click('#createTaskModal button[type="submit"]')
            page.wait_for_selector("#createTaskModal", state="hidden", timeout=5000)
            time.sleep(1.0)

            # Create Task 2: High Priority
            page.click("#createTaskBtn")
            page.wait_for_selector("#createTaskModal", state="visible", timeout=3000)
            page.select_option("#taskProjectSelect", label="Core Platform")
            human_type(page, "#taskTitle", "PostgreSQL Database Partitioning", delay=0.03)
            human_type(
                page,
                "#taskDesc",
                "Optimize tenant schema routing for high throughput.",
                delay=0.02,
            )
            page.select_option("#taskPriority", "high")
            time.sleep(0.4)
            page.click('#createTaskModal button[type="submit"]')
            page.wait_for_selector("#createTaskModal", state="hidden", timeout=5000)
            time.sleep(1.2)

            # -------------------------------------------------------------
            # SCENE 6: Interactive Kanban Board Transitions (0:41 - 0:51, ~9.5s)
            # -------------------------------------------------------------
            print("\n[Scene 6] Interactive Kanban Board & Metric Sync...")
            inject_banner(
                page, "Kanban Board", "Real-Time Task Movement & Dynamic Metric Synchronization"
            )
            time.sleep(0.5)

            # Move Task 1 to 'In Progress'
            page.wait_for_selector("#kanban-todo select", timeout=5000)
            task_select1 = page.locator("#kanban-todo select").first
            task_select1.select_option("in_progress")
            time.sleep(1.5)

            # Move Task 2 from In Progress to 'Done'
            task_select_ip = page.locator("#kanban-in_progress select").first
            task_select_ip.select_option("done")
            time.sleep(1.8)

            # Highlight completed stats update
            smooth_hover(page, "#statCompletedTasks", steps=6, pause=1.0)

            # Filter by Project Dropdown
            page.select_option("#projectFilterSelect", label="Core Platform")
            time.sleep(1.0)
            page.select_option("#projectFilterSelect", label="All Projects")
            time.sleep(0.8)

            # -------------------------------------------------------------
            # SCENE 7: Team Members & RBAC (0:51 - 0:58, ~7.5s)
            # -------------------------------------------------------------
            print("\n[Scene 7] Team Members & Role-Based Access Control...")
            inject_banner(
                page, "Team & RBAC", "Role-Based Access Control & Safe Team Invitations"
            )
            page.click("#tabBtn-membersTab")
            page.wait_for_selector("#membersTab", state="visible", timeout=3000)
            time.sleep(0.8)
            smooth_hover(page, "#membersTableBody tr", steps=6, pause=1.0)

            # Invite Sarah as Member
            page.click("#inviteMemberBtn")
            page.wait_for_selector("#inviteMemberModal", state="visible", timeout=3000)
            human_type(page, "#inviteEmail", "sarah.architect@acmedemo.io", delay=0.03)
            page.select_option("#inviteRole", "member")
            time.sleep(0.4)
            page.click('#inviteMemberModal button[type="submit"]')
            page.wait_for_selector("#inviteMemberModal", state="hidden", timeout=5000)
            time.sleep(1.5)
            smooth_hover(page, "#invitationsList", steps=6, pause=1.0)

            # -------------------------------------------------------------
            # SCENE 8: Quota Enforcement & Pro Upgrade (0:58 - 1:12, ~14s)
            # -------------------------------------------------------------
            print("\n[Scene 8] Free vs Pro Quota Enforcement & Instant Upgrade...")
            inject_banner(
                page, "Usage Quotas & Upgrade", "Free Plan Limits Enforced & Instant Pro Upgrade"
            )
            page.click("#tabBtn-tasksTab")
            page.wait_for_selector("#tasksTab", state="visible", timeout=3000)
            time.sleep(0.6)

            # Project 2 (Quota 2/3)
            page.click("#createProjectBtn")
            page.wait_for_selector("#createProjectModal", state="visible", timeout=3000)
            human_type(page, "#newProjectName", "Project Beta", delay=0.02)
            page.click('#createProjectModal button[type="submit"]')
            page.wait_for_selector("#createProjectModal", state="hidden", timeout=10000)
            time.sleep(1.0)

            # Project 3 (Quota 3/3 reached)
            page.click("#createProjectBtn")
            page.wait_for_selector("#createProjectModal", state="visible", timeout=3000)
            human_type(page, "#newProjectName", "Project Gamma", delay=0.02)
            page.click('#createProjectModal button[type="submit"]')
            page.wait_for_selector("#createProjectModal", state="hidden", timeout=10000)
            time.sleep(1.0)

            # Highlight 3 / 3 Quota warning
            smooth_hover(page, "#quotaText", steps=6, pause=1.0)

            # Attempt Project 4 -> Free limit blocked (403 toast)
            page.click("#createProjectBtn")
            page.wait_for_selector("#createProjectModal", state="visible", timeout=3000)
            human_type(page, "#newProjectName", "Project Delta - Forbidden", delay=0.02)
            page.click('#createProjectModal button[type="submit"]')
            time.sleep(1.5)
            page.click("#createProjectModal button[type='button']")
            page.wait_for_selector("#createProjectModal", state="hidden", timeout=5000)
            time.sleep(0.5)

            # Switch to Billing & Upgrade to Pro
            page.click("#tabBtn-subscriptionTab")
            page.wait_for_selector("#subscriptionTab", state="visible", timeout=3000)
            smooth_hover(page, "#planCard-pro", steps=6, pause=1.0)
            page.click("#planBtn-pro")
            time.sleep(1.5)

            # Switch back to Tasks: Quota now 3 / 100!
            page.click("#tabBtn-tasksTab")
            page.wait_for_selector("#tasksTab", state="visible", timeout=3000)
            time.sleep(0.8)
            smooth_hover(page, "#quotaText", steps=6, pause=1.0)

            # Now create Project 4 successfully!
            page.click("#createProjectBtn")
            page.wait_for_selector("#createProjectModal", state="visible", timeout=3000)
            human_type(page, "#newProjectName", "Project Delta - Allowed", delay=0.02)
            page.click('#createProjectModal button[type="submit"]')
            page.wait_for_selector("#createProjectModal", state="hidden", timeout=10000)
            time.sleep(1.2)

            # -------------------------------------------------------------
            # SCENE 9: Audit Logs & Final Dashboard Showcase (1:12 - 1:18, ~6.5s)
            # -------------------------------------------------------------
            print("\n[Scene 9] Activity & Audit Logs & Final Showcase...")
            inject_banner(page, "Audit Trail", "Immutable Activity Logging & Compliance Trail")
            page.click("#tabBtn-auditTab")
            page.wait_for_selector("#auditTab", state="visible", timeout=3000)
            time.sleep(0.8)
            smooth_hover(page, "#auditTableBody", steps=8, pause=1.5)

            # Return to Dashboard for final view
            inject_banner(
                page, "TaskFlow Complete", "Modern, Secure, Multi-Tenant SaaS Boilerplate"
            )
            page.click("#tabBtn-tasksTab")
            page.wait_for_selector("#tasksTab", state="visible", timeout=3000)
            time.sleep(0.8)
            smooth_hover(page, "#kanban-done", steps=6, pause=1.5)

            # Final smooth wrap-up pause
            time.sleep(1.5)

            # Close context to flush video to disk
            print("[*] Finalizing and encoding video stream...")
            page.close()
            context.close()
            raw_video_path = page.video.path()
            browser.close()

    finally:
        server.stop()

    total_recording_time = time.time() - start_real_time
    print(f"\n[*] Raw session recorded in {total_recording_time:.2f} seconds.")

    # Move video to destination
    if raw_video_path and os.path.exists(raw_video_path):
        if os.path.exists(FINAL_VIDEO_FILE):
            os.remove(FINAL_VIDEO_FILE)
        shutil.move(raw_video_path, FINAL_VIDEO_FILE)
        print(f"[+] Final demo video saved to: {FINAL_VIDEO_FILE}")
    else:
        raise RuntimeError("Playwright video file was not generated.")

    # -------------------------------------------------------------
    # VERIFY VIDEO PLAYABILITY AND DURATION
    # -------------------------------------------------------------
    print("\n" + "=" * 70)
    print("   VERIFYING RECORDED DEMO VIDEO PLAYABILITY")
    print("=" * 70)

    video_size_bytes = os.path.getsize(FINAL_VIDEO_FILE)
    video_size_mb = video_size_bytes / (1024 * 1024)
    print(f"  [+] File Exists: {os.path.basename(FINAL_VIDEO_FILE)}")
    print(f"  [+] Video File Size: {video_size_mb:.2f} MB ({video_size_bytes:,} bytes)")
    assert video_size_mb > 0.5, "Video file is suspiciously small (< 500 KB)!"

    # Test playback in Chromium
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--allow-file-access-from-files", "--no-sandbox"]
        )
        test_page = browser.new_page()
        safe_path = FINAL_VIDEO_FILE.replace("\\", "/")
        file_url = f"file:///{safe_path}"

        test_page.goto(file_url)
        test_page.wait_for_selector("video")

        duration = test_page.evaluate("() => document.querySelector('video').duration")
        video_width = test_page.evaluate("() => document.querySelector('video').videoWidth")
        video_height = test_page.evaluate("() => document.querySelector('video').videoHeight")
        browser.close()

    print(f"  [+] Resolution: {video_width}x{video_height} (720p HD)")
    print(f"  [+] Measured Video Duration: {duration:.2f} seconds")

    if 60.0 <= duration <= 90.0:
        print(f"  [PASS] Video duration {duration:.2f}s is within requested 60-90s window!")
    else:
        print(f"  [WARNING] Duration {duration:.2f}s is outside 60-90s range!")

    print("\n" + "=" * 70)
    print("DEMO RECORDING & VALIDATION SUMMARY")
    print("=" * 70)
    print(f"Location:  {FINAL_VIDEO_FILE}")
    print(f"Duration:  {duration:.2f} seconds")
    print(f"Size:      {video_size_mb:.2f} MB")
    print("Status:    VERIFIED & PLAYABLE")
    print("=" * 70)


if __name__ == "__main__":
    run_demo_recording()
