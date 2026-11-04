import time

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from apps.tenants.models import Tenant
from apps.tenants.provisioning import register_tenant_database


class Command(BaseCommand):
    help = "Run database migrations across all provisioned tenant databases."

    def add_arguments(self, parser):
        parser.add_argument(
            "--tenant",
            type=str,
            help="Migrate a specific tenant by slug.",
        )
        parser.add_argument(
            "--plan",
            action="store_true",
            help="Show a list of migrations that will be applied without running them.",
        )
        parser.add_argument(
            "--fake",
            action="store_true",
            help="Mark migrations as run without actually running the SQL.",
        )
        parser.add_argument(
            "--continue-on-error",
            action="store_true",
            help="Continue migrating subsequent tenants even if one tenant fails.",
        )

    def handle(self, *args, **options):
        tenant_slug = options.get("tenant")
        plan = options.get("plan", False)
        fake = options.get("fake", False)
        continue_on_error = options.get("continue_on_error", False)
        verbosity = options.get("verbosity", 1)

        queryset = Tenant.objects.using("default").filter(
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )

        if tenant_slug:
            queryset = queryset.filter(slug=tenant_slug)
            if not queryset.exists():
                raise CommandError(f"No ready tenant found with slug: {tenant_slug}")

        tenants = list(queryset)
        if not tenants:
            self.stdout.write(self.style.WARNING("No provisioned tenant databases found."))
            return

        mode_str = "[PLAN ONLY]" if plan else "[MIGRATING]"
        self.stdout.write(
            self.style.MIGRATE_HEADING(
                f"\n=== {mode_str} Tenant Database Migrations ({len(tenants)} tenants) ===\n"
            )
        )

        success_count = 0
        failure_count = 0
        errors = []

        start_all = time.monotonic()

        for idx, tenant in enumerate(tenants, start=1):
            self.stdout.write(
                f"[{idx}/{len(tenants)}] Tenant '{tenant.slug}' (alias: {tenant.database_alias})..."
            )
            t0 = time.monotonic()
            try:
                register_tenant_database(tenant.database_alias)
                call_command(
                    "migrate",
                    database=tenant.database_alias,
                    plan=plan,
                    fake=fake,
                    verbosity=max(0, verbosity - 1),
                    interactive=False,
                )
                elapsed = time.monotonic() - t0
                self.stdout.write(self.style.SUCCESS(f"  -> SUCCESS ({elapsed:.2f}s)"))
                success_count += 1
            except Exception as exc:
                elapsed = time.monotonic() - t0
                failure_count += 1
                error_msg = f"Tenant {tenant.slug} ({tenant.database_alias}): {exc}"
                errors.append(error_msg)
                self.stdout.write(self.style.ERROR(f"  -> FAILED ({elapsed:.2f}s): {exc}"))
                if not continue_on_error:
                    break

        total_elapsed = time.monotonic() - start_all
        self.stdout.write(
            self.style.MIGRATE_HEADING(
                f"\n=== Tenant Migration Summary: {success_count} succeeded, "
                f"{failure_count} failed in {total_elapsed:.2f}s ==="
            )
        )

        if errors and not continue_on_error:
            for err in errors:
                self.stdout.write(self.style.ERROR(f"  - {err}"))
            raise CommandError(f"{failure_count} tenant migration(s) failed.")
