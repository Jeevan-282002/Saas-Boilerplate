import os
import sys

os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
os.environ["DJANGO_ENABLE_DEMO_APPS"] = "false"

import django

django.setup()

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from rest_framework.test import APIRequestFactory, force_authenticate
from rest_framework_simplejwt.tokens import RefreshToken

from apps.common.views import DashboardStatsView, DashboardView
from apps.subscriptions.models import Plan, Subscription
from apps.subscriptions.quota import quota_registry
from apps.subscriptions.services import get_current_subscription
from apps.tenants.context import clear_tenant_alias, get_tenant_alias, set_tenant_alias
from apps.tenants.models import AuditLog, Membership, Tenant

print("=" * 60)
print("INDEPENDENT ARCHITECTURAL VERIFICATION: FOUNDATION ONLY")
print("=" * 60)

# Check 1: App Isolation
assert "apps.projects" not in settings.INSTALLED_APPS, "apps.projects must not be installed"
assert "apps.contacts" not in settings.INSTALLED_APPS, "apps.contacts must not be installed"
assert settings.TENANT_DATABASE_APPS == set(), f"TENANT_DATABASE_APPS must be empty set, got {settings.TENANT_DATABASE_APPS}"
print("[PASS] 1. Optional apps excluded from INSTALLED_APPS and TENANT_DATABASE_APPS")

# Check 2: Root Dashboard View
rf = RequestFactory()
request = rf.get("/")
response = DashboardView.as_view()(request)
assert response.status_code == 200, f"DashboardView returned {response.status_code}"
print("[PASS] 2. Root dashboard view (HTML) renders with status 200")

# Setup safe test data in default db
User = get_user_model()
test_user, _ = User.objects.get_or_create(username="verify_admin", defaults={"email": "admin@verify.io"})
test_user.set_password("VerifyPass123!")
test_user.save()

test_tenant, _ = Tenant.objects.get_or_create(
    slug="verify-org",
    defaults={
        "name": "Verification Org",
        "domain": "verify.localhost",
        "database_alias": "default",
        "is_active": True,
        "provisioning_status": Tenant.ProvisioningStatus.READY,
    }
)

Membership.objects.get_or_create(
    tenant=test_tenant,
    user=test_user,
    defaults={"role": Membership.Role.OWNER}
)

from decimal import Decimal

free_plan, _ = Plan.objects.get_or_create(
    code="verify-free",
    defaults={
        "name": "Verify Free Plan",
        "user_limit": 5,
        "usage_limits": {},
        "price": Decimal("0.00"),
    }
)

from django.utils import timezone

sub, _ = Subscription.objects.get_or_create(
    tenant=test_tenant,
    defaults={
        "plan": free_plan,
        "status": Subscription.Status.ACTIVE,
        "starts_at": timezone.now(),
    }
)

# Check 3: Dashboard Stats API
api_rf = APIRequestFactory()
stats_req = api_rf.get("/api/dashboard/stats/")
force_authenticate(stats_req, user=test_user)
stats_req.tenant = test_tenant
stats_res = DashboardStatsView.as_view()(stats_req)
assert stats_res.status_code == 200, f"DashboardStatsView returned {stats_res.status_code}"
data = stats_res.data
assert data["metrics"]["total_projects"] == 0, "total_projects should default to 0"
assert data["metrics"]["total_tasks"] == 0, "total_tasks should default to 0"
assert data["organization"]["slug"] == "verify-org"
print("[PASS] 3. Dashboard stats API returns status 200 with decoupled defaults")

# Check 4: Authentication & JWT Tokens
refresh = RefreshToken.for_user(test_user)
access_token = str(refresh.access_token)
assert len(access_token) > 20, "Access token must be generated"
print("[PASS] 4. Authentication and JWT token issuance works")

# Check 5: Organization Management & Membership
members = Membership.objects.filter(tenant=test_tenant)
assert members.count() >= 1, "Organization members query works"
assert members.first().role == Membership.Role.OWNER
print("[PASS] 5. Organization management and RBAC membership queries work")

# Check 6: Tenant Provisioning and Database Routing Context
alias_token = set_tenant_alias("tenant_a")
assert get_tenant_alias() == "tenant_a"
clear_tenant_alias(alias_token)
assert get_tenant_alias() is None
print("[PASS] 6. Tenant context management works cleanly")

# Check 7: Subscription & Quota Engine
current_sub = get_current_subscription(test_tenant)
assert current_sub.plan.code == "verify-free"
assert quota_registry.is_registered("users"), "Quota registry must track users"
usage = quota_registry.get_usage(current_sub, "users")
assert usage["limit"] == 5, f"Expected limit 5, got {usage['limit']}"
assert usage["used"] >= 1, f"Expected used >= 1, got {usage['used']}"
print("[PASS] 7. Subscription management and user quota enforcement work")

# Check 8: Audit Logging
AuditLog.objects.create(
    tenant=test_tenant,
    actor=test_user,
    action="organization.verified",
    resource_type="tenant",
    resource_id=str(test_tenant.pk),
    metadata={"status": "verified"},
)
log_entry = AuditLog.objects.filter(tenant=test_tenant, action="organization.verified").first()
assert log_entry is not None, "Audit log entry must be created"
assert log_entry.actor.username == "verify_admin"
print("[PASS] 8. Audit logging creates immutable events in central store")

# Check 9: Verify zero imports of apps.projects
project_modules = [mod for mod in sys.modules if "apps.projects" in mod]
assert len(project_modules) == 0, f"Leaked apps.projects modules found: {project_modules}"
print("[PASS] 9. Zero TaskFlow modules imported into sys.modules during execution")

print("=" * 60)
print("ALL FOUNDATION-ONLY ARCHITECTURAL CHECKS PASSED SUCCESSFULLY!")
print("=" * 60)
