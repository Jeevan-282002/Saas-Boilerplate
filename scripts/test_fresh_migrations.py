import os
import tempfile

os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
os.environ["DJANGO_ENABLE_DEMO_APPS"] = "false"

import django

django.setup()

from django.core.management import call_command
from django.db import connections

print("=" * 60)
print("TESTING FRESH DATABASE MIGRATIONS (FOUNDATION ONLY)")
print("=" * 60)

with tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False) as tmp_db:
    tmp_path = tmp_db.name

try:
    # Point default database to temporary file
    # Temporarily point default to fresh temp db to test fresh foundation migration
    orig_default = connections.databases["default"]
    connections["default"].close()
    del connections["default"]
    connections.databases["default"] = {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": tmp_path,
        "CONN_MAX_AGE": 0,
        "CONN_HEALTH_CHECKS": False,
        "OPTIONS": {},
        "TIME_ZONE": None,
        "AUTOCOMMIT": True,
    }
    
    # Run migrations on default
    call_command("migrate", database="default", interactive=False, verbosity=1)
    
    # Verify tables created
    with connections["default"].cursor() as cursor:
        tables = connections["default"].introspection.table_names(cursor)
    
    print("\nMigrated Tables Count:", len(tables))
    assert "tenants_tenant" in tables, "tenants_tenant table must exist"
    assert "tenants_membership" in tables, "tenants_membership table must exist"
    assert "tenants_auditlog" in tables, "tenants_auditlog table must exist"
    assert "subscriptions_plan" in tables, "subscriptions_plan table must exist"
    assert "subscriptions_subscription" in tables, "subscriptions_subscription table must exist"
    assert "common_outboxevent" in tables, "common_outboxevent table must exist"
    assert "projects_project" not in tables, "projects_project table must NOT exist"
    assert "projects_task" not in tables, "projects_task table must NOT exist"
    
    print("[PASS] Fresh database migration completed successfully with ZERO demo app tables created!")

finally:
    connections["default"].close()
    connections.databases["default"] = orig_default
    if os.path.exists(tmp_path):
        os.remove(tmp_path)

print("=" * 60)
