import os

os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"

import django

django.setup()

from django.conf import settings

from apps.subscriptions.models import Plan, Subscription
from apps.tenants.context import clear_tenant_alias, set_tenant_alias
from apps.tenants.db_router import TenantDatabaseRouter
from apps.tenants.models import AuditLog, Membership, Tenant

router = TenantDatabaseRouter()

print("=" * 60)
print("VERIFYING DATABASE ROUTER ISOLATION")
print("=" * 60)

# 1. Foundation Models Read/Write Routing
for model in [Tenant, Membership, AuditLog, Plan, Subscription]:
    assert router.db_for_read(model) is None, f"{model} read should route to default (None)"
    assert router.db_for_write(model) is None, f"{model} write should route to default (None)"
print("[PASS] 1. Foundation models route read/write to default database")

# 2. Foundation Migrations Routing
foundation_apps = ["common", "tenants", "subscriptions", "auth", "contenttypes", "sessions", "admin"]
for app in foundation_apps:
    assert router.allow_migrate("default", app) is True, f"{app} should migrate on default"
    assert router.allow_migrate("tenant_a", app) is False, f"{app} must NOT migrate on tenant db"
print("[PASS] 2. Foundation migrations only allowed on 'default' database")

# 3. Dynamic Tenant App Routing when configured
if "projects" in settings.TENANT_DATABASE_APPS:
    from apps.projects.models import Project
    # Default without context
    assert router.db_for_read(Project) in {"default", settings.DEFAULT_TENANT_ALIAS}
    
    # With tenant context
    token = set_tenant_alias("tenant_customer_42")
    try:
        assert router.db_for_read(Project) == "tenant_customer_42"
        assert router.db_for_write(Project) == "tenant_customer_42"
    finally:
        clear_tenant_alias(token)
    
    # Migrations for tenant apps
    assert router.allow_migrate("tenant_a", "projects") is True, "Tenant app should migrate on tenant_a"
    if not settings.ALLOW_DEFAULT_TENANT:
        assert router.allow_migrate("default", "projects") is False, "Tenant app must not migrate on default"
    print("[PASS] 3. Tenant app routing correctly routes to tenant database with active context")
else:
    print("[INFO] 3. Demo apps disabled; TENANT_DATABASE_APPS is empty (0 tenant models registered)")

print("=" * 60)
print("DATABASE ROUTER VERIFICATION COMPLETE")
print("=" * 60)

