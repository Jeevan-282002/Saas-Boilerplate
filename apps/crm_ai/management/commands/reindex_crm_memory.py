import json

from django.core.management.base import BaseCommand, CommandError

from apps.crm_ai.memory import reindex_tenant_memories
from apps.tenants.context import clear_tenant_alias, set_tenant_alias
from apps.tenants.models import Tenant
from apps.tenants.provisioning import register_tenant_database


class Command(BaseCommand):
    help = "Safely reindex CustomerMemoryEntry embeddings to the active embedding model/dimension."

    def add_arguments(self, parser):
        parser.add_argument(
            "--tenant-slug", default="", help="Only reindex a specific tenant slug."
        )
        parser.add_argument("--batch-size", type=int, default=50, help="Max entries per tenant.")
        parser.add_argument(
            "--force-all",
            action="store_true",
            help="Reindex all entries, even if dimension and model already match.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report candidate counts without calling the embedding API or writing changes.",
        )

    def handle(self, *args, **options):
        qs = Tenant.objects.using("default").filter(
            is_active=True,
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )
        if options["tenant_slug"]:
            qs = qs.filter(slug=options["tenant_slug"])
        tenants = list(qs.order_by("id"))
        if not tenants:
            raise CommandError("No matching active READY tenants found.")

        results = []
        for tenant in tenants:
            register_tenant_database(tenant.database_alias)
            token = set_tenant_alias(tenant.database_alias)
            try:
                res = reindex_tenant_memories(
                    tenant,
                    only_mismatched=not options["force_all"],
                    batch_size=options["batch_size"],
                    dry_run=options["dry_run"],
                )
                results.append(res)
            finally:
                clear_tenant_alias(token)

        self.stdout.write(json.dumps(results, indent=2))
