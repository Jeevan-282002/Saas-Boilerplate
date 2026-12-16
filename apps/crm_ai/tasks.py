import logging

from celery import shared_task
from django.db import OperationalError
from django.utils import timezone

from apps.common.tasks import TenantAwareTask
from apps.crm.models import Lead
from apps.crm_ai.gateway import AIServiceError
from apps.crm_ai.intelligence import recompute_all_health_scores
from apps.crm_ai.memory import reindex_tenant_memories, sync_entity_memory
from apps.crm_ai.security import scrub_sensitive_error
from apps.crm_ai.workflows import trigger_workflows_for_event
from apps.tenants.context import clear_tenant_alias, get_tenant_alias, set_tenant_alias
from apps.tenants.models import Tenant
from apps.tenants.provisioning import register_tenant_database

logger = logging.getLogger(__name__)
_TRANSIENT_TASK_ERRORS = (OperationalError, ConnectionError, TimeoutError, AIServiceError)


def _resolve_active_tenant():
    active_alias = get_tenant_alias()
    if not active_alias:
        return None
    return Tenant.objects.using("default").filter(
        database_alias=active_alias,
        is_active=True,
        provisioning_status=Tenant.ProvisioningStatus.READY,
    ).first()


@shared_task(base=TenantAwareTask, bind=True, max_retries=2)
def recompute_tenant_health_scores(self, limit: int = 50) -> dict:
    """Recompute customer relationship health scores across active tenants."""
    tenant = _resolve_active_tenant()
    if tenant:
        try:
            res = recompute_all_health_scores(tenant, limit=limit, use_llm=False)
            return {"updated": len(res), "tenants": 1}
        except _TRANSIENT_TASK_ERRORS as exc:
            retries = int(getattr(self.request, "retries", 0) or 0)
            if retries < (self.max_retries or 0):
                raise self.retry(exc=exc, countdown=2**retries) from exc
            return {"updated": 0, "tenants": 1, "error": scrub_sensitive_error(str(exc))}

    tenants = list(
        Tenant.objects.using("default").filter(
            is_active=True,
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )
    )
    total = 0
    for item in tenants:
        alias = item.database_alias
        register_tenant_database(alias)
        token = set_tenant_alias(alias)
        try:
            total += len(recompute_all_health_scores(item, limit=limit, use_llm=False))
        except Exception as exc:
            logger.warning(
                "Health score recompute skipped for tenant %s: %s",
                item.slug,
                scrub_sensitive_error(str(exc)),
            )
        finally:
            clear_tenant_alias(token)
    return {"updated": total, "tenants": len(tenants)}


@shared_task(base=TenantAwareTask, bind=True, max_retries=2)
def index_entity_memory_task(self, entity_type: str, entity_id: int) -> dict:
    """Asynchronously synchronize CRM notes and activities into CustomerMemoryEntry."""
    tenant = _resolve_active_tenant()
    if not tenant:
        return {"indexed": 0, "reason": "no_active_tenant"}
    try:
        entries = sync_entity_memory(tenant, entity_type, entity_id)
        return {"indexed": len(entries), "entity_type": entity_type, "entity_id": entity_id}
    except _TRANSIENT_TASK_ERRORS as exc:
        retries = int(getattr(self.request, "retries", 0) or 0)
        if retries < (self.max_retries or 0):
            raise self.retry(exc=exc, countdown=2**retries) from exc
        logger.error(
            "Memory sync exhausted retries for %s:%s (%s)",
            entity_type,
            entity_id,
            scrub_sensitive_error(str(exc)),
        )
        return {"indexed": 0, "status": "failed", "error": scrub_sensitive_error(str(exc))}


@shared_task(base=TenantAwareTask, bind=True, max_retries=2)
def trigger_workflows_event_task(self, trigger_event: str, payload: dict) -> dict:
    """Asynchronously evaluate active AIWorkflowRules for a CRM event inside tenant context."""
    tenant = _resolve_active_tenant()
    if not tenant:
        return {"runs": 0, "reason": "no_active_tenant"}
    try:
        runs = trigger_workflows_for_event(tenant, trigger_event, payload, dedupe=True)
        return {"runs": len(runs), "trigger_event": trigger_event}
    except _TRANSIENT_TASK_ERRORS as exc:
        retries = int(getattr(self.request, "retries", 0) or 0)
        if retries < (self.max_retries or 0):
            raise self.retry(exc=exc, countdown=2**retries) from exc
        logger.error(
            "Workflow event task exhausted retries for %s (%s)",
            trigger_event,
            scrub_sensitive_error(str(exc)),
        )
        return {"runs": 0, "status": "failed", "error": scrub_sensitive_error(str(exc))}


@shared_task(base=TenantAwareTask, bind=True, max_retries=2)
def reindex_tenant_memory_task(
    self, batch_size: int = 50, only_mismatched: bool = True
) -> dict:
    """Asynchronously migrate/re-embed CustomerMemoryEntry vectors inside tenant context."""
    tenant = _resolve_active_tenant()
    if not tenant:
        return {"reindexed": 0, "reason": "no_active_tenant"}
    try:
        return reindex_tenant_memories(
            tenant,
            batch_size=batch_size,
            only_mismatched=only_mismatched,
            dry_run=False,
        )
    except _TRANSIENT_TASK_ERRORS as exc:
        retries = int(getattr(self.request, "retries", 0) or 0)
        if retries < (self.max_retries or 0):
            raise self.retry(exc=exc, countdown=2**retries) from exc
        return {"reindexed": 0, "status": "failed", "error": scrub_sensitive_error(str(exc))}


@shared_task(base=TenantAwareTask, bind=True, max_retries=2)
def scan_stale_leads_for_workflows(self, days: int = 3) -> dict:
    """Scan active tenants for unresponsive leads and trigger 'lead.stale' workflows."""
    now = timezone.now()
    tenant = _resolve_active_tenant()
    tenants = [tenant] if tenant else list(
        Tenant.objects.using("default").filter(
            is_active=True,
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )
    )
    triggered = 0
    for item in tenants:
        alias = item.database_alias
        register_tenant_database(alias)
        token = set_tenant_alias(alias)
        try:
            leads = Lead.objects.using(alias).filter(
                status__in=[Lead.Status.NEW, Lead.Status.CONTACTED, Lead.Status.QUALIFIED]
            )[:100]
            for ld in leads:
                days_since = (now - ld.updated_at).days
                if days_since >= days:
                    runs = trigger_workflows_for_event(
                        item,
                        "lead.stale",
                        {
                            "entity_type": "lead",
                            "entity_id": ld.pk,
                            "score": ld.score,
                            "days_since_response": days_since,
                            "assigned_to_id": ld.assigned_to_id or ld.owner_id,
                        },
                        dedupe=True,
                        dedupe_window_minutes=24 * 60,
                    )
                    triggered += len(runs)
        except Exception as exc:
            logger.warning(
                "Stale lead workflow scan skipped for %s: %s",
                item.slug,
                scrub_sensitive_error(str(exc)),
            )
        finally:
            clear_tenant_alias(token)
    return {"triggered_runs": triggered, "tenants": len(tenants)}
