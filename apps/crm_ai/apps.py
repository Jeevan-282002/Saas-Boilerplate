from django.apps import AppConfig
from django.db.models import Sum
from django.utils import timezone


def _month_start():
    now = timezone.now()
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _count_monthly_ai_requests(subscription, tenant_database: str) -> int:
    try:
        from apps.crm_ai.models import AIExecutionLog

        return (
            AIExecutionLog.objects.using(tenant_database)
            .filter(created_at__gte=_month_start())
            .exclude(status=AIExecutionLog.Status.BLOCKED_BUDGET)
            .count()
        )
    except Exception:
        return 0


def _count_monthly_ai_tokens(subscription, tenant_database: str) -> int:
    try:
        from apps.crm_ai.models import AIExecutionLog

        agg = (
            AIExecutionLog.objects.using(tenant_database)
            .filter(created_at__gte=_month_start())
            .aggregate(total=Sum("total_tokens"))
        )
        return int(agg["total"] or 0)
    except Exception:
        return 0


class CrmAiConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.crm_ai"

    def ready(self):
        from apps.subscriptions.quota import quota_registry

        quota_registry.register(
            "ai_requests",
            counter=_count_monthly_ai_requests,
            limit_key="ai_requests",
            display_name="Monthly AI Requests",
        )
        quota_registry.register(
            "ai_tokens",
            counter=_count_monthly_ai_tokens,
            limit_key="ai_tokens",
            display_name="Monthly AI Tokens",
        )
