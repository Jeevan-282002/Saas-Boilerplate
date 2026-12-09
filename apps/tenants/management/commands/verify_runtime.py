import json
import uuid
from pathlib import Path

import psycopg
import redis
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connections

from apps.common.tasks import health_check
from apps.subscriptions.models import Plan
from apps.tenants.provisioning import deregister_tenant_database, register_tenant_database
from config.celery import app as celery_app


class Command(BaseCommand):
    help = "Verify SaaSForge database, provisioning, Redis, Celery, staticfiles, and admin state."

    def add_arguments(self, parser):
        parser.add_argument(
            "--phase",
            choices=("prestart", "full"),
            default="full",
            help="Verification phase: prestart (DB/provisioning) or full (including Celery/admin).",
        )
        parser.add_argument(
            "--timeout",
            type=int,
            default=20,
            help="Timeout in seconds for Celery task verification.",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            dest="json_output",
            help="Emit verification results as JSON.",
        )

    def handle(self, *args, **options):
        phase = options["phase"]
        timeout = options["timeout"]
        results = {}

        results["postgresql"] = self._check_postgresql()
        results["migrations"] = self._check_migrations()
        results["plans"] = self._check_default_plans()
        results["tenant_provisioning"] = self._check_tenant_provisioning()
        results["redis"] = self._check_redis()
        results["staticfiles"] = self._check_staticfiles()

        if phase == "full":
            results["admin"] = self._check_admin()
            results["celery_beat_schedule"] = self._check_celery_beat_schedule()
            results["celery_worker"] = self._check_celery_worker(timeout=timeout)

        if options["json_output"]:
            self.stdout.write(json.dumps(results))
        else:
            for key, info in results.items():
                self.stdout.write(self.style.SUCCESS(f"{key}: OK ({info})"))

    def _check_postgresql(self):
        default_conn = connections["default"]
        if default_conn.vendor != "postgresql":
            raise CommandError(
                f"Central database must be PostgreSQL, got {default_conn.vendor!r}."
            )
        with default_conn.cursor() as cursor:
            cursor.execute("SELECT current_database(), current_user")
            db_name, db_user = cursor.fetchone()
        return {"database": db_name, "user": db_user}

    def _check_migrations(self):
        try:
            call_command("migrate", database="default", check=True, verbosity=0)
        except SystemExit as exc:
            raise CommandError("Central database has unapplied migrations.") from exc
        tables = set(connections["default"].introspection.table_names())
        required = {"django_migrations", "auth_user", "tenants_tenant", "subscriptions_plan"}
        missing = sorted(required - tables)
        if missing:
            raise CommandError(f"Missing expected central database tables: {', '.join(missing)}")
        return {"applied": True}

    def _check_default_plans(self):
        codes = set(
            Plan.objects.using("default")
            .filter(is_active=True)
            .values_list("code", flat=True)
        )
        missing = sorted({"free", "pro", "business"} - codes)
        if missing:
            raise CommandError(f"Missing seeded subscription plans: {', '.join(missing)}")
        return {"plans": sorted(codes)}

    def _check_tenant_provisioning(self):
        admin_url = getattr(settings, "TENANT_DATABASE_ADMIN_URL", None)
        if not admin_url:
            raise CommandError("TENANT_DATABASE_ADMIN_URL is not configured.")

        default_user = settings.DATABASES["default"].get("USER")
        if not default_user:
            raise CommandError("Default PostgreSQL user is not configured.")

        with psycopg.connect(admin_url) as conn:
            row = conn.execute(
                """
                SELECT rolsuper, rolcreatedb, pg_has_role(current_user, %s, 'MEMBER')
                FROM pg_catalog.pg_roles
                WHERE rolname = current_user
                """,
                (default_user,),
            ).fetchone()

        if not row:
            raise CommandError("Could not inspect PostgreSQL provisioning role privileges.")
        is_super, can_createdb, is_member = row
        if not (is_super or can_createdb):
            raise CommandError(
                "Provisioning role in TENANT_DATABASE_ADMIN_URL lacks CREATEDB privilege."
            )
        if not (is_super or is_member):
            raise CommandError(
                f"Provisioning role lacks membership in owner role '{default_user}' "
                "required by PostgreSQL to create tenant databases."
            )

        test_alias = f"tenant_{uuid.uuid4().hex}"
        try:
            registered = register_tenant_database(test_alias)
            if registered != test_alias or test_alias not in connections.databases:
                raise CommandError("Failed to dynamically register tenant database alias.")
            if connections.databases[test_alias].get("NAME") != test_alias:
                raise CommandError("Registered tenant database config has unexpected NAME.")
        finally:
            deregister_tenant_database(test_alias)

        return {"can_createdb": bool(is_super or can_createdb), "dynamic_alias": "ok"}

    def _check_redis(self):
        for name, url in (("broker", settings.REDIS_URL), ("cache", settings.DJANGO_CACHE_URL)):
            client = redis.Redis.from_url(url, socket_connect_timeout=5, socket_timeout=5)
            try:
                if not client.ping():
                    raise CommandError(f"Redis {name} ping returned false.")
            finally:
                client.close()
        return {"broker": "pong", "cache": "pong"}

    def _check_staticfiles(self):
        static_root = Path(settings.STATIC_ROOT)
        manifest = static_root / "staticfiles.json"
        if not static_root.exists() or not manifest.exists():
            raise CommandError(
                f"Collected static files manifest missing at {manifest}. "
                "Run collectstatic --noinput."
            )
        return {"static_root": str(static_root)}

    def _check_admin(self):
        User = get_user_model()
        admin = (
            User.objects.using("default")
            .filter(is_superuser=True, is_active=True)
            .order_by("pk")
            .first()
        )
        if not admin:
            raise CommandError("No active administrator (superuser) account exists.")
        return {"username": admin.username}

    def _check_celery_beat_schedule(self):
        celery_app.loader.import_default_modules()
        schedule = getattr(settings, "CELERY_BEAT_SCHEDULE", {})
        if "expire-subscriptions-hourly" not in schedule:
            raise CommandError("Scheduled task 'expire-subscriptions-hourly' is missing.")
        task_name = schedule["expire-subscriptions-hourly"].get("task")
        if task_name not in celery_app.tasks:
            raise CommandError(f"Scheduled task {task_name!r} was not discovered by Celery.")
        return {"scheduled_tasks": sorted(schedule.keys())}

    def _check_celery_worker(self, *, timeout):
        celery_app.loader.import_default_modules()
        if health_check.name not in celery_app.tasks:
            raise CommandError(f"Health-check task {health_check.name!r} was not discovered.")
        if "apps.subscriptions.tasks.expire_subscriptions" not in celery_app.tasks:
            raise CommandError("Subscription expiry task was not discovered by Celery.")

        inspector = celery_app.control.inspect(timeout=5)
        pings = inspector.ping() or {}
        if not pings:
            raise CommandError("No Celery workers responded to inspect ping.")

        probe = f"setup-verify-{uuid.uuid4().hex[:8]}"
        async_result = health_check.apply_async(kwargs={"probe": probe})
        result = async_result.get(timeout=timeout, propagate=True)
        if (
            not isinstance(result, dict)
            or result.get("status") != "ok"
            or result.get("probe") != probe
        ):
            raise CommandError(f"Celery health-check task returned unexpected result: {result}")
        return {"workers": len(pings), "task_status": "ok"}
