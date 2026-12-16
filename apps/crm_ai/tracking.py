import threading
import time
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from apps.common.tracing import get_correlation_id
from apps.crm_ai.models import AIExecutionLog, AISetting
from apps.crm_ai.security import scrub_sensitive_error
from apps.subscriptions.quota import quota_registry
from apps.subscriptions.services import get_current_subscription

# Approximate per-1M-token USD pricing for Gemini models used for cost estimation.
MODEL_PRICING_PER_1M: dict[str, tuple[Decimal, Decimal]] = {
    "gemini-3.5-flash-lite": (Decimal("0.10"), Decimal("0.40")),
    "gemini-3.5-flash": (Decimal("0.15"), Decimal("0.60")),
    "gemini-pro-latest": (Decimal("1.25"), Decimal("10.00")),
    "gemini-2.5-flash": (Decimal("0.15"), Decimal("0.60")),
    "gemini-2.5-pro": (Decimal("1.25"), Decimal("10.00")),
    "gemini-2.0-flash": (Decimal("0.10"), Decimal("0.40")),
    "gemini-embedding-001": (Decimal("0.01"), Decimal("0.00")),
    "gemini-embedding-2": (Decimal("0.01"), Decimal("0.00")),
}
_DEFAULT_PRICING = (Decimal("0.15"), Decimal("0.60"))
_TENANT_RESERVE_LOCKS: dict[str, threading.RLock] = {}
_TENANT_LOCKS_GUARD = threading.Lock()


def _get_reserve_lock(tenant_db: str) -> threading.RLock:
    with _TENANT_LOCKS_GUARD:
        lock = _TENANT_RESERVE_LOCKS.get(tenant_db)
        if lock is None:
            lock = threading.RLock()
            _TENANT_RESERVE_LOCKS[tenant_db] = lock
        return lock


def get_effective_provider_mode() -> str:
    """Return whether AI calls currently resolve to 'live' Gemini or 'mock' fallback."""
    mode = getattr(settings, "AI_PROVIDER_MODE", "auto")
    api_key = getattr(settings, "GEMINI_API_KEY", "")
    if mode == "mock":
        return "mock"
    if mode == "live":
        return "live"
    return "live" if api_key else "mock"


def ensure_ai_settings(tenant_db: str) -> AISetting:
    """Idempotently fetch or create the singleton AISetting record for a tenant database."""
    existing = AISetting.objects.using(tenant_db).order_by("id").first()
    if existing is not None:
        return existing
    defaults = {
        "default_model": getattr(settings, "GEMINI_MODEL_FAST", "gemini-3.5-flash-lite"),
        "reasoning_model": getattr(settings, "GEMINI_MODEL_REASONING", "gemini-3.5-flash"),
        "embedding_model": getattr(settings, "GEMINI_EMBEDDING_MODEL", "gemini-embedding-001"),
    }
    try:
        return AISetting.objects.using(tenant_db).create(**defaults)
    except IntegrityError:
        existing = AISetting.objects.using(tenant_db).order_by("id").first()
        if existing is not None:
            return existing
        raise


def estimate_cost_usd(model_name: str, prompt_tokens: int, output_tokens: int) -> Decimal:
    """Compute estimated USD cost with 6-decimal precision from token counts."""
    in_rate, out_rate = MODEL_PRICING_PER_1M.get(model_name, _DEFAULT_PRICING)
    in_cost = (Decimal(max(prompt_tokens, 0)) / Decimal("1000000")) * in_rate
    out_cost = (Decimal(max(output_tokens, 0)) / Decimal("1000000")) * out_rate
    return (in_cost + out_cost).quantize(Decimal("0.000001"))


def _month_start():
    now = timezone.now()
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def get_monthly_ai_usage(tenant, tenant_db: str) -> dict[str, Any]:
    """Return current-month AI request count, token consumption, and estimated cost."""
    start = _month_start()
    qs = AIExecutionLog.objects.using(tenant_db).filter(created_at__gte=start)
    agg = qs.exclude(status=AIExecutionLog.Status.BLOCKED_BUDGET).aggregate(
        prompt_tokens=Sum("prompt_tokens"),
        output_tokens=Sum("output_tokens"),
        total_tokens=Sum("total_tokens"),
        total_cost=Sum("estimated_cost_usd"),
    )
    requests_count = qs.exclude(status=AIExecutionLog.Status.BLOCKED_BUDGET).count()
    settings_obj = ensure_ai_settings(tenant_db)
    sub = get_current_subscription(tenant)
    plan_req = quota_registry.get_usage(sub, "ai_requests", tenant_database=tenant_db)
    plan_tok = quota_registry.get_usage(sub, "ai_tokens", tenant_database=tenant_db)
    total_tokens = int(agg["total_tokens"] or 0)
    total_cost = Decimal(agg["total_cost"] or Decimal("0.000000")).quantize(Decimal("0.000001"))

    return {
        "provider_mode": get_effective_provider_mode(),
        "period_start": start.isoformat(),
        "requests_count": requests_count,
        "prompt_tokens": int(agg["prompt_tokens"] or 0),
        "output_tokens": int(agg["output_tokens"] or 0),
        "total_tokens": total_tokens,
        "estimated_cost_usd": str(total_cost),
        "tenant_monthly_token_budget": settings_obj.monthly_token_budget,
        "tenant_monthly_cost_limit_usd": (
            str(settings_obj.monthly_cost_limit_usd)
            if settings_obj.monthly_cost_limit_usd is not None
            else None
        ),
        "plan_quotas": {
            "ai_requests": plan_req,
            "ai_tokens": plan_tok,
        },
    }


def reserve_ai_execution(
    tenant,
    tenant_db: str,
    *,
    feature: str,
    model_name: str,
    actor_id: int | None = None,
    entity_type: str = "",
    entity_id: int | None = None,
) -> tuple[AISetting, AIExecutionLog]:
    """Atomically enforce AI budget/quotas and reserve an in-flight AIExecutionLog slot."""
    ensure_ai_settings(tenant_db)
    subscription = get_current_subscription(tenant)
    lock = _get_reserve_lock(tenant_db)

    with lock:
        for attempt in range(4):
            blocked_msg: str | None = None
            try:
                with transaction.atomic(using=tenant_db):
                    ai_cfg = (
                        AISetting.objects.using(tenant_db)
                        .select_for_update()
                        .order_by("id")
                        .first()
                    )
                    if not ai_cfg or not ai_cfg.ai_enabled:
                        raise PermissionDenied(
                            "AI features are currently disabled for this organization."
                        )

                    start = _month_start()
                    agg = (
                        AIExecutionLog.objects.using(tenant_db)
                        .filter(created_at__gte=start)
                        .exclude(status=AIExecutionLog.Status.BLOCKED_BUDGET)
                        .aggregate(tokens=Sum("total_tokens"), cost=Sum("estimated_cost_usd"))
                    )
                    used_tokens = int(agg["tokens"] or 0)
                    used_cost = Decimal(agg["cost"] or Decimal("0.00"))

                    try:
                        quota_registry.enforce(
                            subscription,
                            "ai_requests",
                            increment=1,
                            tenant_database=tenant_db,
                        )
                        quota_registry.enforce(
                            subscription,
                            "ai_tokens",
                            increment=1,
                            tenant_database=tenant_db,
                        )
                    except PermissionDenied as exc:
                        blocked_msg = str(exc.detail)
                    else:
                        if (
                            ai_cfg.monthly_token_budget is not None
                            and used_tokens >= ai_cfg.monthly_token_budget
                        ):
                            blocked_msg = "Organization monthly AI token budget has been reached."
                        elif (
                            ai_cfg.monthly_cost_limit_usd is not None
                            and used_cost >= ai_cfg.monthly_cost_limit_usd
                        ):
                            blocked_msg = "Organization monthly AI cost limit has been reached."

                    if blocked_msg is None:
                        reserved_log = record_ai_execution(
                            tenant_db=tenant_db,
                            feature=feature,
                            model_name=model_name,
                            provider_mode=get_effective_provider_mode(),
                            actor_id=actor_id,
                            entity_type=entity_type,
                            entity_id=entity_id,
                            status=AIExecutionLog.Status.PENDING,
                        )
                        return ai_cfg, reserved_log

                # Persist BLOCKED_BUDGET outside atomic block so rollback won't drop it.
                record_ai_execution(
                    tenant_db=tenant_db,
                    feature=feature,
                    model_name=model_name,
                    provider_mode="policy",
                    actor_id=actor_id,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    status=AIExecutionLog.Status.BLOCKED_BUDGET,
                    error_message=blocked_msg,
                )
                raise PermissionDenied(blocked_msg)
            except OperationalError:
                if attempt == 3:
                    raise
                time.sleep(0.05 * (attempt + 1))


def finalize_ai_execution(
    log_obj: AIExecutionLog,
    *,
    tenant_db: str,
    model_name: str,
    provider_mode: str,
    prompt_tokens: int = 0,
    output_tokens: int = 0,
    latency_ms: int = 0,
    status: str = AIExecutionLog.Status.SUCCESS,
    error_message: str = "",
) -> AIExecutionLog:
    """Update a reserved AIExecutionLog entry with final token, cost, and outcome telemetry."""
    p_tok = max(prompt_tokens, 0)
    o_tok = max(output_tokens, 0)
    log_obj.model_name = model_name
    log_obj.provider_mode = provider_mode
    log_obj.prompt_tokens = p_tok
    log_obj.output_tokens = o_tok
    log_obj.total_tokens = p_tok + o_tok
    log_obj.estimated_cost_usd = estimate_cost_usd(model_name, p_tok, o_tok)
    log_obj.latency_ms = max(latency_ms, 0)
    log_obj.status = status
    log_obj.error_message = scrub_sensitive_error(error_message)[:2000]
    log_obj.save(
        using=tenant_db,
        update_fields=[
            "model_name",
            "provider_mode",
            "prompt_tokens",
            "output_tokens",
            "total_tokens",
            "estimated_cost_usd",
            "latency_ms",
            "status",
            "error_message",
        ],
    )
    return log_obj


def record_ai_execution(
    *,
    tenant_db: str,
    feature: str,
    model_name: str,
    provider_mode: str,
    actor_id: int | None = None,
    entity_type: str = "",
    entity_id: int | None = None,
    prompt_tokens: int = 0,
    output_tokens: int = 0,
    latency_ms: int = 0,
    status: str = AIExecutionLog.Status.SUCCESS,
    error_message: str = "",
) -> AIExecutionLog:
    """Persist an AI execution telemetry record in the tenant database."""
    total_tokens = max(prompt_tokens, 0) + max(output_tokens, 0)
    cost = estimate_cost_usd(model_name, prompt_tokens, output_tokens)
    return AIExecutionLog.objects.using(tenant_db).create(
        feature=feature,
        model_name=model_name,
        provider_mode=provider_mode,
        actor_id=actor_id,
        entity_type=entity_type,
        entity_id=entity_id,
        prompt_tokens=max(prompt_tokens, 0),
        output_tokens=max(output_tokens, 0),
        total_tokens=total_tokens,
        estimated_cost_usd=cost,
        latency_ms=max(latency_ms, 0),
        status=status,
        error_message=scrub_sensitive_error(error_message)[:2000],
        request_id=(get_correlation_id() or "")[:64],
    )
