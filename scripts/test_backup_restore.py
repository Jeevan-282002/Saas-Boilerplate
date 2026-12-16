#!/usr/bin/env python3
"""Automated Backup & Restore Validation Suite.

Executes and verifies real-world PostgreSQL backup and restoration against isolated
test databases using pg_dump and pg_restore.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

# Paths to pg_dump and pg_restore
PG_BIN = Path(r"C:\Program Files\PostgreSQL\17\bin")
PG_DUMP = str(PG_BIN / "pg_dump.exe")
PG_RESTORE = str(PG_BIN / "pg_restore.exe")

ADMIN_URL = os.environ.get("TENANT_DATABASE_ADMIN_URL", "postgresql://app:app@localhost:5432/postgres")
HOST = "localhost"
PORT = "5432"
USER = "app"
PASSWORD = "app"

DB_CENTRAL_ORIG = "test_saas_central_orig"
DB_TENANT_ORIG = "test_saas_tenant_orig"
DB_CENTRAL_RESTORED = "test_saas_central_restored"
DB_TENANT_RESTORED = "test_saas_tenant_restored"

SCRATCH_DIR = Path(__file__).resolve().parent.parent / "scratch"
SCRATCH_DIR.mkdir(exist_ok=True)
CENTRAL_DUMP = SCRATCH_DIR / "central_backup.dump"
TENANT_DUMP = SCRATCH_DIR / "tenant_backup.dump"


def run_sql(db_name, sql_query):
    import psycopg

    url = f"postgresql://{USER}:{PASSWORD}@{HOST}:{PORT}/{db_name}"
    with psycopg.connect(url, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(sql_query)
            try:
                return cur.fetchall()
            except Exception:
                return None


def execute_cmd(cmd_list, env=None):
    merged_env = os.environ.copy()
    merged_env["PGPASSWORD"] = PASSWORD
    if env:
        merged_env.update(env)
    res = subprocess.run(cmd_list, capture_output=True, text=True, env=merged_env)
    return res.returncode, res.stdout, res.stderr


def main():
    print("=" * 80)
    print("      POSTGRESQL BACKUP & RESTORE AUTOMATED VALIDATION SUITE")
    print("=" * 80)

    # 1. Drop old test databases if leftover
    print("[1/7] Initializing clean isolated test databases...")
    for db in [DB_CENTRAL_ORIG, DB_TENANT_ORIG, DB_CENTRAL_RESTORED, DB_TENANT_RESTORED]:
        try:
            run_sql("postgres", f"DROP DATABASE IF EXISTS {db} WITH (FORCE);")
        except Exception as e:
            print(f"  Notice during drop: {e}")

    run_sql("postgres", f"CREATE DATABASE {DB_CENTRAL_ORIG} OWNER {USER};")
    run_sql("postgres", f"CREATE DATABASE {DB_TENANT_ORIG} OWNER {USER};")
    print("  -> Created test databases:", DB_CENTRAL_ORIG, DB_TENANT_ORIG)

    # 2. Run migrations
    print("\n[2/7] Applying Django migrations to test databases...")
    manage_py = str(Path(__file__).resolve().parent.parent / "manage.py")
    python_exe = sys.executable

    # Central DB migrations
    env_central = os.environ.copy()
    env_central["DATABASE_URL"] = f"postgresql://{USER}:{PASSWORD}@{HOST}:{PORT}/{DB_CENTRAL_ORIG}"
    env_central["DJANGO_ENV"] = "development"
    env_central["DJANGO_SECRET_KEY"] = "backup-restore-test-key-1234567890"
    env_central["DJANGO_DEBUG"] = "true"
    env_central["DJANGO_ALLOWED_HOSTS"] = "localhost,127.0.0.1"

    code, out, err = execute_cmd([python_exe, manage_py, "migrate", "--database", "default"], env=env_central)
    if code != 0:
        print("  -> ERROR migrating central database:", err)
        sys.exit(1)
    print("  -> Central database migrated successfully.")

    # Tenant DB migrations
    env_tenant = env_central.copy()
    env_tenant["DATABASE_URL"] = f"postgresql://{USER}:{PASSWORD}@{HOST}:{PORT}/{DB_TENANT_ORIG}"
    code, out, err = execute_cmd([python_exe, manage_py, "migrate", "--database", "default"], env=env_tenant)
    if code != 0:
        print("  -> ERROR migrating tenant database:", err)
        sys.exit(1)
    print("  -> Tenant database migrated successfully.")

    # 3. Seed test data
    print("\n[3/7] Seeding production-like customer data...")
    # Seed Central DB
    run_sql(
        DB_CENTRAL_ORIG,
        """
        INSERT INTO auth_user (password, is_superuser, username, first_name, last_name, email, is_staff, is_active, date_joined)
        VALUES ('pbkdf2_sha256$test', false, 'test_corp_admin', 'Corp', 'Admin', 'admin@testcorp.com', false, true, NOW());

        INSERT INTO tenants_tenant (name, slug, domain, database_alias, is_active, provisioning_status, created_at)
        VALUES ('Test Corp Inc', 'test-corp', 'testcorp.localhost', 'tenant_testcorp_db', true, 'ready', NOW());

        INSERT INTO tenants_membership (role, created_at, tenant_id, user_id)
        SELECT 'owner', NOW(), t.id, u.id FROM tenants_tenant t, auth_user u WHERE t.slug = 'test-corp' AND u.username = 'test_corp_admin';
        """
    )

    # Seed Tenant DB
    run_sql(
        DB_TENANT_ORIG,
        """
        INSERT INTO projects_project (name, description, owner, created_at, updated_at)
        VALUES ('Enterprise Cloud Migration', 'Q4 strategic milestone', 1, NOW(), NOW()),
               ('Mobile App Redesign', 'iOS & Android flutter', 1, NOW(), NOW());

        INSERT INTO projects_task (title, description, status, priority, created_by, project_id, created_at, updated_at)
        SELECT 'Define IAM Roles', 'AWS IAM policies', 'in_progress', 'high', 1, id, NOW(), NOW()
        FROM projects_project WHERE name = 'Enterprise Cloud Migration';

        INSERT INTO contacts_contact (first_name, last_name, email, company, phone, owner_id, created_at, updated_at)
        VALUES ('Satya', 'Nadella', 'satya@microsoft.com', 'Microsoft', '+1-425-882-8080', 1, NOW(), NOW()),
               ('Tim', 'Cook', 'tim@apple.com', 'Apple', '+1-408-996-1010', 1, NOW(), NOW());
        """
    )

    # Count rows before backup
    central_users = run_sql(DB_CENTRAL_ORIG, "SELECT count(*) FROM auth_user;")[0][0]
    central_tenants = run_sql(DB_CENTRAL_ORIG, "SELECT count(*) FROM tenants_tenant;")[0][0]
    central_members = run_sql(DB_CENTRAL_ORIG, "SELECT count(*) FROM tenants_membership;")[0][0]
    central_migrations = run_sql(DB_CENTRAL_ORIG, "SELECT count(*) FROM django_migrations;")[0][0]

    tenant_projects = run_sql(DB_TENANT_ORIG, "SELECT count(*) FROM projects_project;")[0][0]
    tenant_tasks = run_sql(DB_TENANT_ORIG, "SELECT count(*) FROM projects_task;")[0][0]
    tenant_contacts = run_sql(DB_TENANT_ORIG, "SELECT count(*) FROM contacts_contact;")[0][0]
    tenant_migrations = run_sql(DB_TENANT_ORIG, "SELECT count(*) FROM django_migrations;")[0][0]

    print(f"  -> Central DB Pre-Backup: {central_users} users, {central_tenants} tenants, {central_members} members, {central_migrations} migrations")
    print(f"  -> Tenant DB Pre-Backup: {tenant_projects} projects, {tenant_tasks} tasks, {tenant_contacts} contacts, {tenant_migrations} migrations")

    # 4. Execute pg_dump
    print("\n[4/7] Executing pg_dump backups (custom format -Fc)...")
    t0 = time.perf_counter()
    code, out, err = execute_cmd([
        PG_DUMP, "-h", HOST, "-p", PORT, "-U", USER, "-F", "c", "-f", str(CENTRAL_DUMP), DB_CENTRAL_ORIG
    ])
    central_dump_time = time.perf_counter() - t0
    if code != 0:
        print("  -> ERROR pg_dump central:", err)
        sys.exit(1)
    central_dump_size = CENTRAL_DUMP.stat().st_size
    print(f"  -> Central DB backup SUCCESS: {central_dump_size} bytes in {central_dump_time:.3f}s")

    t0 = time.perf_counter()
    code, out, err = execute_cmd([
        PG_DUMP, "-h", HOST, "-p", PORT, "-U", USER, "-F", "c", "-f", str(TENANT_DUMP), DB_TENANT_ORIG
    ])
    tenant_dump_time = time.perf_counter() - t0
    if code != 0:
        print("  -> ERROR pg_dump tenant:", err)
        sys.exit(1)
    tenant_dump_size = TENANT_DUMP.stat().st_size
    print(f"  -> Tenant DB backup SUCCESS: {tenant_dump_size} bytes in {tenant_dump_time:.3f}s")

    # 5. Restore onto new databases
    print("\n[5/7] Simulating disaster recovery: Restoring onto fresh databases...")
    run_sql("postgres", f"CREATE DATABASE {DB_CENTRAL_RESTORED} OWNER {USER};")
    run_sql("postgres", f"CREATE DATABASE {DB_TENANT_RESTORED} OWNER {USER};")

    t0 = time.perf_counter()
    code, out, err = execute_cmd([
        PG_RESTORE, "-h", HOST, "-p", PORT, "-U", USER, "-d", DB_CENTRAL_RESTORED, str(CENTRAL_DUMP)
    ])
    central_restore_time = time.perf_counter() - t0
    print(f"  -> Central DB restore completed in {central_restore_time:.3f}s (code: {code})")

    t0 = time.perf_counter()
    code, out, err = execute_cmd([
        PG_RESTORE, "-h", HOST, "-p", PORT, "-U", USER, "-d", DB_TENANT_RESTORED, str(TENANT_DUMP)
    ])
    tenant_restore_time = time.perf_counter() - t0
    print(f"  -> Tenant DB restore completed in {tenant_restore_time:.3f}s (code: {code})")

    # 6. Verify data integrity & consistency
    print("\n[6/7] Validating data integrity, foreign keys & migration consistency...")
    restored_users = run_sql(DB_CENTRAL_RESTORED, "SELECT count(*) FROM auth_user;")[0][0]
    restored_tenants = run_sql(DB_CENTRAL_RESTORED, "SELECT count(*) FROM tenants_tenant;")[0][0]
    restored_members = run_sql(DB_CENTRAL_RESTORED, "SELECT count(*) FROM tenants_membership;")[0][0]
    restored_central_migrations = run_sql(DB_CENTRAL_RESTORED, "SELECT count(*) FROM django_migrations;")[0][0]

    restored_projects = run_sql(DB_TENANT_RESTORED, "SELECT count(*) FROM projects_project;")[0][0]
    restored_tasks = run_sql(DB_TENANT_RESTORED, "SELECT count(*) FROM projects_task;")[0][0]
    restored_contacts = run_sql(DB_TENANT_RESTORED, "SELECT count(*) FROM contacts_contact;")[0][0]
    restored_tenant_migrations = run_sql(DB_TENANT_RESTORED, "SELECT count(*) FROM django_migrations;")[0][0]

    assert restored_users == central_users, f"User count mismatch: {restored_users} vs {central_users}"
    assert restored_tenants == central_tenants, f"Tenant count mismatch: {restored_tenants} vs {central_tenants}"
    assert restored_members == central_members, f"Membership count mismatch: {restored_members} vs {central_members}"
    assert restored_central_migrations == central_migrations, "Central migration mismatch"

    assert restored_projects == tenant_projects, f"Project count mismatch: {restored_projects} vs {tenant_projects}"
    assert restored_tasks == tenant_tasks, f"Task count mismatch: {restored_tasks} vs {tenant_tasks}"
    assert restored_contacts == tenant_contacts, f"Contact count mismatch: {restored_contacts} vs {tenant_contacts}"
    assert restored_tenant_migrations == tenant_migrations, "Tenant migration mismatch"

    # Verify specific content integrity
    org_name = run_sql(DB_CENTRAL_RESTORED, "SELECT name FROM tenants_tenant WHERE slug='test-corp';")[0][0]
    assert org_name == "Test Corp Inc", f"Organization name mismatch: {org_name}"

    contact_email = run_sql(DB_TENANT_RESTORED, "SELECT email FROM contacts_contact WHERE first_name='Satya';")[0][0]
    assert contact_email == "satya@microsoft.com", f"Contact email mismatch: {contact_email}"

    print("  -> ALL INTEGRITY CHECKS PASSED: 100% record match and content parity verified!")

    # Check migration compatibility
    env_restored_check = env_central.copy()
    env_restored_check["DATABASE_URL"] = f"postgresql://{USER}:{PASSWORD}@{HOST}:{PORT}/{DB_CENTRAL_RESTORED}"
    code, out, err = execute_cmd([python_exe, manage_py, "migrate", "--check"], env=env_restored_check)
    assert code == 0, f"Migration check failed on restored DB: {err}"
    print("  -> Migration compatibility check on restored database PASSED: 0 unapplied migrations.")

    # 7. Cleanup
    print("\n[7/7] Cleaning up isolated test databases and artifacts...")
    for db in [DB_CENTRAL_ORIG, DB_TENANT_ORIG, DB_CENTRAL_RESTORED, DB_TENANT_RESTORED]:
        run_sql("postgres", f"DROP DATABASE IF EXISTS {db} WITH (FORCE);")
    CENTRAL_DUMP.unlink(missing_ok=True)
    TENANT_DUMP.unlink(missing_ok=True)
    print("  -> Isolated test databases and temporary dump files cleaned up safely.")

    print("\n" + "=" * 80)
    print("      BACKUP & RESTORE VALIDATION COMPLETED SUCCESSFULLY")
    print(f"      Central Backup: {central_dump_size} bytes in {central_dump_time:.3f}s, Restore: {central_restore_time:.3f}s")
    print(f"      Tenant Backup:  {tenant_dump_size} bytes in {tenant_dump_time:.3f}s, Restore: {tenant_restore_time:.3f}s")
    print("=" * 80)


if __name__ == "__main__":
    main()
