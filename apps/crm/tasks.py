import logging

from celery import shared_task
from django.utils import timezone

from apps.common.tasks import TenantAwareTask, emit_outbox_event
from apps.crm.models import CRMTask
from apps.tenants.context import clear_tenant_alias, get_tenant_alias, set_tenant_alias
from apps.tenants.models import Tenant
from apps.tenants.provisioning import register_tenant_database

logger = logging.getLogger(__name__)


def _process_reminders_for_alias(tenant, alias: str, now) -> int:
    due_tasks = list(
        CRMTask.objects.using(alias)
        .filter(reminder_at__lte=now, reminder_sent_at__isnull=True)
        .exclude(status__in=[CRMTask.Status.COMPLETED, CRMTask.Status.CANCELED])
    )
    processed = 0
    for task in due_tasks:
        task.reminder_sent_at = now
        task.save(using=alias, update_fields=["reminder_sent_at", "updated_at"])
        emit_outbox_event(
            event_name="crm.task.reminder",
            payload={
                "task_id": task.pk,
                "title": task.title,
                "assigned_to_id": task.assigned_to_id,
                "due_at": task.due_at.isoformat() if task.due_at else None,
            },
            tenant=tenant,
        )
        processed += 1
    return processed


@shared_task(base=TenantAwareTask)
def process_due_crm_reminders() -> dict:
    """Scan active tenants (or active context tenant) and emit due CRM task reminders."""
    now = timezone.now()
    active_alias = get_tenant_alias()
    if active_alias:
        tenant = Tenant.objects.using("default").filter(database_alias=active_alias).first()
        count = _process_reminders_for_alias(tenant, active_alias, now)
        return {"processed": count, "tenants": 1}

    tenants = list(
        Tenant.objects.using("default").filter(
            is_active=True,
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )
    )
    total = 0
    for tenant in tenants:
        alias = tenant.database_alias
        register_tenant_database(alias)
        token = set_tenant_alias(alias)
        try:
            total += _process_reminders_for_alias(tenant, alias, now)
        except Exception as exc:
            logger.warning("CRM reminder scan skipped for tenant %s: %s", tenant.slug, exc)
        finally:
            clear_tenant_alias(token)
    return {"processed": total, "tenants": len(tenants)}


@shared_task(base=TenantAwareTask)
def send_crm_assignment_notification(
    entity_type: str,
    entity_id: int,
    title: str,
    assigned_to_id: int,
    tenant_slug: str = "",
) -> dict:
    """Tenant-aware Celery task recording CRM assignment notifications."""
    logger.info(
        "CRM assignment notification: %s #%s (%s) assigned to user #%s (org=%s)",
        entity_type,
        entity_id,
        title,
        assigned_to_id,
        tenant_slug,
    )
    return {
        "status": "sent",
        "entity_type": entity_type,
        "entity_id": entity_id,
        "assigned_to_id": assigned_to_id,
    }


@shared_task(base=TenantAwareTask)
def crm_heartbeat() -> dict:
    """Lightweight health check for CRM Celery integration."""
    return {"status": "ok", "module": "apps.crm"}
