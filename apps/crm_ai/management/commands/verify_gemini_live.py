from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.test import override_settings
from pydantic import BaseModel, Field

from apps.crm_ai.gateway import AIServiceError, GeminiGateway
from apps.crm_ai.models import AIExecutionLog
from apps.tenants.models import Tenant


class _LiveHealthProbeSchema(BaseModel):
    status: str = Field(..., min_length=1)
    summary: str = Field(..., min_length=1)
    keywords: list[str] = Field(default_factory=list)


class Command(BaseCommand):
    help = "Verify live Google Gemini API connectivity, structured JSON output, and embeddings."

    def add_arguments(self, parser):
        parser.add_argument(
            "--tenant-slug",
            default="",
            help="Target tenant slug (defaults to first active READY tenant).",
        )
        parser.add_argument(
            "--skip-embeddings",
            action="store_true",
            help="Only probe structured generation and skip gemini-embedding-001 call.",
        )

    def handle(self, *args, **options):
        api_key = getattr(settings, "GEMINI_API_KEY", "").strip()
        if not api_key:
            raise CommandError(
                "GEMINI_API_KEY is not configured. Export GEMINI_API_KEY or set it in .env."
            )

        qs = Tenant.objects.using("default").filter(
            is_active=True,
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )
        if options["tenant_slug"]:
            qs = qs.filter(slug=options["tenant_slug"])
        tenant = qs.order_by("id").first()
        if tenant is None:
            raise CommandError("No active READY tenant found to scope verification.")

        with override_settings(AI_PROVIDER_MODE="live"):
            gw = GeminiGateway(tenant)
            try:
                res = gw.generate_structured(
                    feature=AIExecutionLog.Feature.INFRA,
                    system_prompt="Return a concise JSON health confirmation.",
                    user_prompt=(
                        "Respond with status='ok', a one-sentence summary confirming live "
                        "Gemini connectivity for SaaSForge CRM, and 2 keywords."
                    ),
                    response_schema=_LiveHealthProbeSchema,
                )
            except AIServiceError as exc:
                raise CommandError(f"Live Gemini structured call failed: {exc}") from exc

            if res.provider_mode != "live":
                raise CommandError(f"Expected provider_mode='live', got {res.provider_mode!r}")

            self.stdout.write(
                self.style.SUCCESS(
                    f"[LIVE_GEN_PASS] model={res.model_name} prompt_tok={res.prompt_tokens} "
                    f"out_tok={res.output_tokens} latency_ms={res.latency_ms} log_id={res.log_id}"
                )
            )

            if not options["skip_embeddings"]:
                try:
                    vec, emb_model = gw.embed_text(
                        "SaaSForge CRM enterprise SSO deployment renewal note",
                        task_type="RETRIEVAL_DOCUMENT",
                    )
                except AIServiceError as exc:
                    raise CommandError(f"Live Gemini embedding call failed: {exc}") from exc

                self.stdout.write(
                    self.style.SUCCESS(
                        f"[LIVE_EMB_PASS] model={emb_model} dim={len(vec)}"
                    )
                )
