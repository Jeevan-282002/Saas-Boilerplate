import unittest
import uuid

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.subscriptions.models import Plan, Subscription
from apps.tenants.models import AuditLog, Membership, Tenant

User = get_user_model()


class SecurityAuditRegressionTests(TestCase):
    databases = "__all__"

    def setUp(self):
        self._initial_db_aliases = set(connections.databases.keys())
        self.client = APIClient()

        # Users
        self.owner = User.objects.create_user(
            username="sec_owner",
            password="test-password-123",
            email="owner@security.test",
        )
        self.admin = User.objects.create_user(
            username="sec_admin",
            password="test-password-123",
            email="admin@security.test",
        )
        self.member = User.objects.create_user(
            username="sec_member",
            password="test-password-123",
            email="member@security.test",
        )
        self.viewer = User.objects.create_user(
            username="sec_viewer",
            password="test-password-123",
            email="viewer@security.test",
        )
        self.outsider = User.objects.create_user(
            username="sec_outsider",
            password="test-password-123",
            email="outsider@external.test",
        )

        # Plan & Tenant
        self.plan = Plan.objects.filter(code="free").first()
        if not self.plan:
            self.plan = Plan.objects.create(
                code="free",
                name="Free Plan",
                price=0.00,
                usage_limits={"projects": 5, "contacts": 10},
            )

        self.tenant = Tenant.objects.create(
            name="Security Org",
            slug="sec-org-" + uuid.uuid4().hex[:6],
            domain="sec.localhost",
            database_alias="default",
            is_active=True,
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )

        self.subscription = Subscription.objects.create(
            tenant=self.tenant,
            plan=self.plan,
            status=Subscription.Status.ACTIVE,
            starts_at="2026-01-01T00:00:00Z",
        )

        # Memberships
        self.m_owner = Membership.objects.create(
            user=self.owner, tenant=self.tenant, role=Membership.Role.OWNER
        )
        self.m_admin = Membership.objects.create(
            user=self.admin, tenant=self.tenant, role=Membership.Role.ADMIN
        )
        self.m_member = Membership.objects.create(
            user=self.member, tenant=self.tenant, role=Membership.Role.MEMBER
        )
        self.m_viewer = Membership.objects.create(
            user=self.viewer, tenant=self.tenant, role=Membership.Role.VIEWER
        )

    def tearDown(self):
        for alias in set(connections.databases.keys()) - self._initial_db_aliases:
            if alias in connections:
                connections[alias].close()
            connections.databases.pop(alias, None)

    @override_settings(ALLOW_DEFAULT_TENANT=False)
    def test_unknown_organization_header_rejected_when_default_tenant_disabled(self):
        """When ALLOW_DEFAULT_TENANT is False, non-existent organization headers return 404."""
        self.client.force_authenticate(self.owner)
        response = self.client.get(
            "/api/projects/",
            HTTP_X_ORGANIZATION="non-existent-and-malicious-slug",
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_jwt_logout_and_token_revocation(self):
        """User logs out, refresh token is blacklisted, and subsequent refresh is rejected."""
        refresh = RefreshToken.for_user(self.owner)
        access_token = str(refresh.access_token)
        refresh_str = str(refresh)

        # Client authenticates with access token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access_token}")

        # Logout with refresh token
        logout_resp = self.client.post(
            "/api/auth/logout/",
            {"refresh": refresh_str},
            format="json",
        )
        self.assertEqual(logout_resp.status_code, status.HTTP_205_RESET_CONTENT)

        # Attempt to refresh token using the blacklisted refresh token
        refresh_resp = self.client.post(
            "/api/auth/token/refresh/",
            {"refresh": refresh_str},
            format="json",
        )
        self.assertEqual(refresh_resp.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_jwt_logout_missing_refresh_token_rejected(self):
        """Logout request without refresh token returns 400."""
        self.client.force_authenticate(self.owner)
        response = self.client.post("/api/auth/logout/", {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Refresh token is required.", response.json()["detail"])

    @unittest.skipUnless(apps.is_installed("apps.contacts"), "Contacts demo app not installed")
    @override_settings(ALLOW_DEFAULT_TENANT=True)
    def test_contacts_viewer_cannot_mutate_contacts(self):
        """Viewer role is restricted from creating, updating, or deleting contacts."""
        # Admin creates contact
        self.client.force_authenticate(self.admin)
        create_resp = self.client.post(
            "/api/contacts/",
            {"first_name": "Alice", "last_name": "Smith", "email": "alice@example.com"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(create_resp.status_code, status.HTTP_201_CREATED)
        contact_id = create_resp.json()["id"]

        # Viewer can view
        self.client.force_authenticate(self.viewer)
        get_resp = self.client.get(
            f"/api/contacts/{contact_id}/",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(get_resp.status_code, status.HTTP_200_OK)

        # Viewer blocked from updating
        patch_resp = self.client.patch(
            f"/api/contacts/{contact_id}/",
            {"first_name": "Hacked"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(patch_resp.status_code, status.HTTP_403_FORBIDDEN)

        # Viewer blocked from deleting
        del_resp = self.client.delete(
            f"/api/contacts/{contact_id}/",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(del_resp.status_code, status.HTTP_403_FORBIDDEN)

        # Admin can update and delete, generating audit logs
        self.client.force_authenticate(self.admin)
        admin_patch = self.client.patch(
            f"/api/contacts/{contact_id}/",
            {"first_name": "Alice-Updated"},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(admin_patch.status_code, status.HTTP_200_OK)
        self.assertTrue(
            AuditLog.objects.filter(tenant=self.tenant, action="contact.updated").exists()
        )

        admin_del = self.client.delete(
            f"/api/contacts/{contact_id}/",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(admin_del.status_code, status.HTTP_204_NO_CONTENT)
        self.assertTrue(
            AuditLog.objects.filter(tenant=self.tenant, action="contact.deleted").exists()
        )

    @unittest.skipUnless(apps.is_installed("apps.contacts"), "Contacts demo app not installed")
    @override_settings(ALLOW_DEFAULT_TENANT=True)
    def test_contacts_outsider_cannot_access_tenant_contacts(self):
        """User who is not a member of the organization is denied access to contacts."""
        self.client.force_authenticate(self.outsider)
        response = self.client.get(
            "/api/contacts/",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn("You are not a member of this organization.", response.json()["detail"])

    @override_settings(ALLOW_DEFAULT_TENANT=True)
    def test_privilege_escalation_admin_cannot_demote_or_remove_owner(self):
        """An organization admin cannot demote or delete an organization owner."""
        self.client.force_authenticate(self.admin)

        # Admin attempts to demote owner to member
        demote_resp = self.client.patch(
            f"/api/members/{self.m_owner.pk}/",
            {"role": Membership.Role.MEMBER},
            HTTP_X_ORGANIZATION=self.tenant.slug,
            format="json",
        )
        self.assertEqual(demote_resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn(
            "Only organization owners can modify owner roles.",
            demote_resp.json()["detail"],
        )

        # Admin attempts to delete owner
        del_resp = self.client.delete(
            f"/api/members/{self.m_owner.pk}/",
            HTTP_X_ORGANIZATION=self.tenant.slug,
        )
        self.assertEqual(del_resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn(
            "Only organization owners can remove an owner.",
            del_resp.json()["detail"],
        )

    def test_security_headers_present_on_all_responses(self):
        """Verify Content-Security-Policy, Permissions-Policy, X-Frame-Options, X-Request-ID."""
        response = self.client.get("/api/health/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        self.assertIn("Content-Security-Policy", response.headers)
        self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        self.assertIn("Permissions-Policy", response.headers)
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("X-Request-ID", response.headers)
        self.assertTrue(len(response.headers["X-Request-ID"]) >= 8)

    def test_sql_injection_payload_in_organization_slug(self):
        """Malicious SQL injection payloads in tenant selection are safely rejected."""
        self.client.force_authenticate(self.owner)
        payloads = [
            "'; DROP TABLE apps_tenants_tenant; --",
            "sec-org' OR '1'='1",
            "1' UNION SELECT * FROM auth_user --",
        ]
        for payload in payloads:
            response = self.client.get(
                "/api/subscription/",
                HTTP_X_ORGANIZATION=payload,
            )
            # Must return 404 (or 403), never 500 or execute injection
            self.assertIn(
                response.status_code,
                [status.HTTP_404_NOT_FOUND, status.HTTP_403_FORBIDDEN],
            )
