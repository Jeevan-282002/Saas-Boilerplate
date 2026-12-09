import uuid

import psycopg
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import connections, router
from rest_framework.test import APIClient

from apps.common.tasks import health_check
from apps.subscriptions.models import Subscription
from apps.tenants.context import tenant_context
from apps.tenants.models import AuditLog, Membership, Tenant
from apps.tenants.provisioning import deprovision_tenant_database, deregister_tenant_database


class Command(BaseCommand):
    help = (
        "End-to-end verification of SaaSForge database-per-tenant provisioning, "
        "migrations, routing, Celery tenant context execution, isolation, and cleanup."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--timeout",
            type=int,
            default=20,
            help="Seconds to wait for live Celery worker task verification.",
        )

    def handle(self, *args, **options):
        timeout = options["timeout"]
        if connections["default"].vendor != "postgresql":
            raise CommandError(
                "Tenant lifecycle verification requires PostgreSQL as the default database."
            )
        if not settings.TENANT_DATABASE_ADMIN_URL:
            raise CommandError("TENANT_DATABASE_ADMIN_URL must be configured.")

        run_id = uuid.uuid4().hex[:8]
        User = get_user_model()
        created_tenants = []
        created_users = []
        default_owner = settings.DATABASES["default"].get("USER")

        self.stdout.write(f"Starting isolated tenant lifecycle verification (run {run_id})...")

        try:
            # 1. Create two isolated test users & organizations via /api/organizations/
            user_a = User.objects.db_manager("default").create_user(
                username=f"sf_verify_a_{run_id}",
                email=f"sf_verify_a_{run_id}@example.com",
                password=uuid.uuid4().hex + "!Aa1",
            )
            created_users.append(user_a)
            user_b = User.objects.db_manager("default").create_user(
                username=f"sf_verify_b_{run_id}",
                email=f"sf_verify_b_{run_id}@example.com",
                password=uuid.uuid4().hex + "!Bb2",
            )
            created_users.append(user_b)

            client_a = APIClient()
            client_a.force_authenticate(user=user_a)
            client_b = APIClient()
            client_b.force_authenticate(user=user_b)

            org_a_name = f"SF Verify Alpha {run_id}"
            org_b_name = f"SF Verify Beta {run_id}"

            res_a = client_a.post(
                "/api/organizations/",
                {"name": org_a_name},
                format="json",
                HTTP_HOST="localhost",
            )
            tenant_a = Tenant.objects.using("default").filter(
                slug=f"sf-verify-alpha-{run_id}"
            ).first()
            if tenant_a:
                created_tenants.append(tenant_a)
            if res_a.status_code != 201 or not tenant_a:
                raise CommandError(
                    f"Organization A creation failed ({res_a.status_code}): {res_a.data}"
                )
            slug_a = res_a.data["slug"]
            self.stdout.write(
                f"  [1/7] Created Organization A '{slug_a}' -> DB '{tenant_a.database_alias}'"
            )

            res_b = client_b.post(
                "/api/organizations/",
                {"name": org_b_name},
                format="json",
                HTTP_HOST="localhost",
            )
            tenant_b = Tenant.objects.using("default").filter(
                slug=f"sf-verify-beta-{run_id}"
            ).first()
            if tenant_b:
                created_tenants.append(tenant_b)
            if res_b.status_code != 201 or not tenant_b:
                raise CommandError(
                    f"Organization B creation failed ({res_b.status_code}): {res_b.data}"
                )
            slug_b = res_b.data["slug"]
            self.stdout.write(
                f"  [2/7] Created Organization B '{slug_b}' -> DB '{tenant_b.database_alias}'"
            )

            # 2. Verify PostgreSQL tenant DB existence & owner
            with psycopg.connect(settings.TENANT_DATABASE_ADMIN_URL) as admin_conn:
                for tenant in created_tenants:
                    row = admin_conn.execute(
                        """
                        SELECT pg_catalog.pg_get_userbyid(datdba)
                        FROM pg_catalog.pg_database
                        WHERE datname = %s
                        """,
                        (tenant.database_alias,),
                    ).fetchone()
                    if not row:
                        raise CommandError(
                            f"Tenant database '{tenant.database_alias}' was not created."
                        )
                    if default_owner and row[0] != default_owner:
                        raise CommandError(
                            f"Tenant database '{tenant.database_alias}' owner mismatch: {row[0]}"
                        )
            self.stdout.write("  [3/7] Verified PostgreSQL database creation and ownership.")

            # 3. Verify tenant-specific migrations and isolation from central tables
            tenant_a_tables = set(connections[tenant_a.database_alias].introspection.table_names())
            if "django_migrations" not in tenant_a_tables:
                raise CommandError("Tenant database missing django_migrations table.")
            if "tenants_tenant" in tenant_a_tables:
                raise CommandError("Central table tenants_tenant leaked into tenant database.")
            if apps.is_installed("apps.projects") and "projects_project" not in tenant_a_tables:
                raise CommandError("Tenant table projects_project missing from tenant database.")
            self.stdout.write("  [4/7] Verified tenant-specific migrations and schema isolation.")

            # 4 & 5. Create tenant-specific test data and verify routing
            created_project_id = None
            if apps.is_installed("apps.projects"):
                from apps.projects.models import Project

                proj_res = client_a.post(
                    "/api/projects/",
                    {"name": f"Isolated Project {run_id}", "description": "Lifecycle test"},
                    format="json",
                    HTTP_HOST="localhost",
                    HTTP_X_ORGANIZATION=slug_a,
                )
                if proj_res.status_code != 201:
                    raise CommandError(
                        f"Tenant A project creation failed ({proj_res.status_code}): "
                        f"{proj_res.data}"
                    )
                created_project_id = proj_res.data["id"]

                with tenant_context(tenant_a.database_alias):
                    routed_db = router.db_for_read(Project)
                    if routed_db != tenant_a.database_alias:
                        raise CommandError(
                            f"Database router returned {routed_db!r}, expected "
                            f"{tenant_a.database_alias!r}."
                        )
                    if not Project.objects.filter(pk=created_project_id).exists():
                        raise CommandError("Project not found in Tenant A database via router.")

                if Project.objects.using(tenant_b.database_alias).filter(
                    pk=created_project_id
                ).exists():
                    raise CommandError("Tenant A project leaked into Tenant B database.")
            else:
                # Verify router routing behavior even when demo apps are disabled
                if router.db_for_read(Tenant) not in (None, "default"):
                    raise CommandError("Central model Tenant was not routed to default database.")
            self.stdout.write("  [5/7] Verified tenant data creation and database routing.")

            # 6. Verify Celery execution using the tenant context
            corr_id = f"verify_{run_id}"
            async_result = health_check.apply_async(
                kwargs={
                    "probe": f"tenant-{run_id}",
                    "_tenant_alias": tenant_a.database_alias,
                    "_correlation_id": corr_id,
                }
            )
            task_result = async_result.get(timeout=timeout, propagate=True)
            if (
                not isinstance(task_result, dict)
                or task_result.get("status") != "ok"
                or task_result.get("tenant_alias") != tenant_a.database_alias
                or task_result.get("database") != tenant_a.database_alias
                or task_result.get("correlation_id") != corr_id
            ):
                raise CommandError(
                    f"Celery tenant context verification returned unexpected payload: {task_result}"
                )
            self.stdout.write("  [6/7] Verified live Celery execution with tenant context.")

            # 7. Verify cross-tenant isolation via API
            if apps.is_installed("apps.projects") and created_project_id is not None:
                list_b = client_b.get(
                    "/api/projects/",
                    HTTP_HOST="localhost",
                    HTTP_X_ORGANIZATION=slug_b,
                )
                if list_b.status_code != 200:
                    raise CommandError(f"Tenant B project list failed ({list_b.status_code}).")
                b_ids = [item["id"] for item in list_b.data.get("results", [])]
                if created_project_id in b_ids:
                    raise CommandError("Cross-tenant leakage: Tenant B listed Tenant A's project.")

                detail_b = client_b.get(
                    f"/api/projects/{created_project_id}/",
                    HTTP_HOST="localhost",
                    HTTP_X_ORGANIZATION=slug_b,
                )
                if detail_b.status_code != 404:
                    raise CommandError(
                        f"Expected 404 accessing Tenant A project from Tenant B, got "
                        f"{detail_b.status_code}."
                    )

            forbidden_cross = client_b.get(
                "/api/members/",
                HTTP_HOST="localhost",
                HTTP_X_ORGANIZATION=slug_a,
            )
            if forbidden_cross.status_code != 403:
                raise CommandError(
                    f"Expected 403 for non-member accessing Tenant A, got "
                    f"{forbidden_cross.status_code}."
                )
            self.stdout.write("  [7/7] Verified cross-tenant API and database isolation.")

        finally:
            self.stdout.write("Cleaning up isolated verification resources...")
            cleanup_errors = []
            for tenant in created_tenants:
                alias = tenant.database_alias
                try:
                    deprovision_tenant_database(tenant)
                except Exception as exc:
                    cleanup_errors.append(f"Failed to drop tenant database {alias}: {exc}")
                finally:
                    deregister_tenant_database(alias)

                try:
                    AuditLog.objects.using("default").filter(tenant=tenant).delete()
                    Subscription.objects.using("default").filter(tenant=tenant).delete()
                    Membership.objects.using("default").filter(tenant=tenant).delete()
                    tenant.delete(using="default")
                except Exception as exc:
                    cleanup_errors.append(f"Failed to delete test tenant {tenant.slug}: {exc}")

            for user in created_users:
                try:
                    user.delete(using="default")
                except Exception as exc:
                    cleanup_errors.append(f"Failed to delete test user {user.username}: {exc}")

            if cleanup_errors:
                raise CommandError(
                    "Verification cleanup encountered errors: " + "; ".join(cleanup_errors)
                )

        self.stdout.write(
            self.style.SUCCESS(
                "Tenant lifecycle verification passed and test resources were cleaned up."
            )
        )
