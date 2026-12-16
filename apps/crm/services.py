from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.common.tasks import emit_outbox_event
from apps.contacts.models import Contact
from apps.crm.models import (
    Company,
    CRMSetting,
    CustomFieldDefinition,
    Deal,
    Lead,
    PipelineStage,
)
from apps.crm.permissions import enforce_crm_quota
from apps.tenants.audit import log_audit_event

User = get_user_model()

DEFAULT_PIPELINE_STAGES = [
    {
        "name": "Qualification",
        "slug": "qualification",
        "order": 1,
        "probability": 10,
        "stage_type": PipelineStage.StageType.OPEN,
        "color": "#64748b",
        "is_default": True,
    },
    {
        "name": "Discovery",
        "slug": "discovery",
        "order": 2,
        "probability": 25,
        "stage_type": PipelineStage.StageType.OPEN,
        "color": "#3b82f6",
        "is_default": False,
    },
    {
        "name": "Proposal",
        "slug": "proposal",
        "order": 3,
        "probability": 50,
        "stage_type": PipelineStage.StageType.OPEN,
        "color": "#6366f1",
        "is_default": False,
    },
    {
        "name": "Negotiation",
        "slug": "negotiation",
        "order": 4,
        "probability": 75,
        "stage_type": PipelineStage.StageType.OPEN,
        "color": "#f59e0b",
        "is_default": False,
    },
    {
        "name": "Closed Won",
        "slug": "closed-won",
        "order": 5,
        "probability": 100,
        "stage_type": PipelineStage.StageType.WON,
        "color": "#10b981",
        "is_default": False,
    },
    {
        "name": "Closed Lost",
        "slug": "closed-lost",
        "order": 6,
        "probability": 0,
        "stage_type": PipelineStage.StageType.LOST,
        "color": "#ef4444",
        "is_default": False,
    },
]


def ensure_crm_settings(tenant_db: str) -> CRMSetting:
    """Idempotently fetch or create the singleton CRMSetting record for a tenant database."""
    existing = CRMSetting.objects.using(tenant_db).order_by("id").first()
    if existing is not None:
        return existing
    try:
        return CRMSetting.objects.using(tenant_db).create()
    except IntegrityError:
        existing = CRMSetting.objects.using(tenant_db).order_by("id").first()
        if existing is not None:
            return existing
        raise


def ensure_default_pipeline_stages(tenant_db: str) -> list[PipelineStage]:
    """Seed standard B2B sales stages idempotently when a tenant has none configured."""
    qs = PipelineStage.objects.using(tenant_db).order_by("order", "id")
    if qs.exists():
        return list(qs)
    for stage_def in DEFAULT_PIPELINE_STAGES:
        try:
            PipelineStage.objects.using(tenant_db).get_or_create(
                slug=stage_def["slug"],
                defaults=stage_def,
            )
        except IntegrityError:
            pass
    return list(PipelineStage.objects.using(tenant_db).order_by("order", "id"))


def resolve_central_users_map(user_ids: Iterable[int | None]) -> dict[int, dict[str, Any]]:
    """Batch-resolve central auth users to avoid cross-DB N+1 lookups."""
    clean_ids = {int(uid) for uid in user_ids if uid is not None}
    if not clean_ids:
        return {}
    users = User.objects.using("default").in_bulk(clean_ids)
    result: dict[int, dict[str, Any]] = {}
    for uid, user in users.items():
        full_name = f"{user.first_name} {user.last_name}".strip() or user.username
        result[uid] = {
            "id": user.pk,
            "username": user.username,
            "email": user.email,
            "full_name": full_name,
        }
    return result


def convert_lead_atomic(
    lead_id: int,
    tenant,
    actor,
    options: dict[str, Any],
    request=None,
) -> dict[str, Any]:
    """Atomically convert a Lead into a Contact, optional Company, and optional Deal."""
    tenant_db = tenant.database_alias
    crm_settings = ensure_crm_settings(tenant_db)
    create_company = options.get(
        "create_company",
        crm_settings.auto_create_company_on_lead_convert,
    )
    existing_company_id = options.get("existing_company_id")
    create_deal = bool(options.get("create_deal", False))

    stages = ensure_default_pipeline_stages(tenant_db) if create_deal else []

    with transaction.atomic(using=tenant_db):
        lead = (
            Lead.objects.using(tenant_db)
            .select_for_update()
            .filter(pk=lead_id)
            .first()
        )
        if not lead:
            raise ValidationError({"lead": "Lead not found."})
        if lead.status == Lead.Status.CONVERTED:
            raise ValidationError({"lead": "This lead has already been converted."})

        company = None
        if existing_company_id:
            company = (
                Company.objects.using(tenant_db)
                .filter(pk=existing_company_id, is_archived=False)
                .first()
            )
            if not company:
                raise ValidationError({"existing_company_id": "Selected company was not found."})
        elif create_company and lead.company_name.strip():
            clean_company_name = lead.company_name.strip()
            company = (
                Company.objects.using(tenant_db)
                .filter(name__iexact=clean_company_name, is_archived=False)
                .first()
            )
            if company is None:
                enforce_crm_quota(tenant, "companies")
                company = Company.objects.using(tenant_db).create(
                    name=clean_company_name,
                    owner_id=lead.assigned_to_id or lead.owner_id or actor.pk,
                )

        contact = None
        if lead.email.strip():
            contact = (
                Contact.objects.using(tenant_db)
                .filter(email__iexact=lead.email.strip(), is_archived=False)
                .first()
            )
        if contact is None:
            enforce_crm_quota(tenant, "contacts")
            contact = Contact.objects.using(tenant_db).create(
                first_name=lead.first_name,
                last_name=lead.last_name,
                email=lead.email.strip().lower() if lead.email else "",
                phone=lead.phone,
                company=company.name if company else lead.company_name,
                company_profile=company,
                job_title=lead.job_title,
                lifecycle_stage=Contact.LifecycleStage.OPPORTUNITY,
                lead_source=lead.source,
                owner_id=lead.assigned_to_id or lead.owner_id or actor.pk,
            )
        elif company and not contact.company_profile_id:
            contact.company_profile = company
            if not contact.company:
                contact.company = company.name
            contact.save(using=tenant_db)

        deal = None
        if create_deal:
            target_stage = None
            stage_id = options.get("stage_id")
            if stage_id:
                target_stage = (
                    PipelineStage.objects.using(tenant_db)
                    .filter(pk=stage_id, is_active=True)
                    .first()
                )
                if not target_stage:
                    raise ValidationError({"stage_id": "Selected pipeline stage is invalid."})
            else:
                target_stage = next(
                    (
                        s
                        for s in stages
                        if s.is_active and s.stage_type == PipelineStage.StageType.OPEN
                    ),
                    stages[0] if stages else None,
                )
                if not target_stage:
                    raise ValidationError({"stage_id": "No active pipeline stage available."})

            enforce_crm_quota(tenant, "deals")
            base_name = company.name if company else f"{lead.first_name} {lead.last_name}".strip()
            deal_title = (options.get("deal_title") or "").strip() or f"{base_name} Opportunity"
            deal_amount = options.get("deal_amount")
            if deal_amount is None:
                deal_amount = lead.estimated_value or Decimal("0.00")

            deal = Deal.objects.using(tenant_db).create(
                title=deal_title,
                company=company,
                primary_contact=contact,
                stage=target_stage,
                amount=deal_amount,
                currency=crm_settings.default_currency,
                probability=target_stage.probability,
                source=lead.source,
                owner_id=lead.assigned_to_id or lead.owner_id or actor.pk,
                assigned_to_id=lead.assigned_to_id,
                actual_close_date=(
                    timezone.localdate()
                    if target_stage.stage_type
                    in {PipelineStage.StageType.WON, PipelineStage.StageType.LOST}
                    else None
                ),
            )

        lead.status = Lead.Status.CONVERTED
        lead.converted_at = timezone.now()
        lead.converted_contact = contact
        lead.converted_company = company
        lead.converted_deal = deal
        lead.save(using=tenant_db)

    log_audit_event(
        tenant=tenant,
        action="crm.lead.converted",
        resource_type="lead",
        resource_id=lead.pk,
        actor=actor,
        metadata={
            "contact_id": contact.pk,
            "company_id": company.pk if company else None,
            "deal_id": deal.pk if deal else None,
            "lead_name": str(lead),
        },
        request=request,
    )
    emit_outbox_event(
        event_name="crm.lead.converted",
        payload={
            "lead_id": lead.pk,
            "contact_id": contact.pk,
            "company_id": company.pk if company else None,
            "deal_id": deal.pk if deal else None,
        },
        tenant=tenant,
    )

    return {
        "lead": lead,
        "contact": contact,
        "company": company,
        "deal": deal,
    }


def move_deal_stage_atomic(
    deal_id: int,
    stage_id: int,
    tenant,
    actor,
    position: int | None = None,
    lost_reason: str = "",
    request=None,
) -> Deal:
    """Atomically move a Deal to another PipelineStage and update forecast fields."""
    tenant_db = tenant.database_alias
    with transaction.atomic(using=tenant_db):
        deal = (
            Deal.objects.using(tenant_db)
            .select_related("stage", "company", "primary_contact")
            .filter(pk=deal_id, is_archived=False)
            .first()
        )
        if not deal:
            raise ValidationError({"deal": "Deal not found."})

        target_stage = (
            PipelineStage.objects.using(tenant_db)
            .filter(pk=stage_id, is_active=True)
            .first()
        )
        if not target_stage:
            raise ValidationError({"stage_id": "Target pipeline stage not found or inactive."})

        previous_stage_name = deal.stage.name
        deal.stage = target_stage
        deal.probability = target_stage.probability
        if position is not None:
            deal.position = max(0, int(position))

        if target_stage.stage_type == PipelineStage.StageType.WON:
            deal.actual_close_date = timezone.localdate()
            deal.lost_reason = ""
        elif target_stage.stage_type == PipelineStage.StageType.LOST:
            deal.actual_close_date = timezone.localdate()
            if lost_reason:
                deal.lost_reason = lost_reason[:255]
        else:
            deal.actual_close_date = None
            deal.lost_reason = ""

        deal.save(using=tenant_db)

    log_audit_event(
        tenant=tenant,
        action="crm.deal.stage_changed",
        resource_type="deal",
        resource_id=deal.pk,
        actor=actor,
        metadata={
            "title": deal.title,
            "from_stage": previous_stage_name,
            "to_stage": target_stage.name,
            "amount": str(deal.amount),
        },
        request=request,
    )
    emit_outbox_event(
        event_name="crm.deal.stage_changed",
        payload={
            "deal_id": deal.pk,
            "from_stage": previous_stage_name,
            "to_stage": target_stage.name,
            "stage_type": target_stage.stage_type,
        },
        tenant=tenant,
    )
    dispatch_ai_workflow_event(
        tenant,
        "deal.stage_changed",
        {
            "entity_type": "deal",
            "entity_id": deal.pk,
            "from_stage": previous_stage_name,
            "to_stage": target_stage.name,
            "stage_type": target_stage.stage_type,
            "amount": float(deal.amount),
        },
        actor=actor,
    )
    return deal


def dispatch_ai_workflow_event(
    tenant,
    trigger_event: str,
    payload: dict[str, Any],
    *,
    actor=None,
) -> None:
    """Safely invoke active AIWorkflowRules when apps.crm_ai is installed."""
    if "apps.crm_ai" not in settings.INSTALLED_APPS:
        return
    try:
        from apps.crm_ai.workflows import trigger_workflows_for_event

        trigger_workflows_for_event(tenant, trigger_event, payload, actor=actor, dedupe=True)
    except Exception:
        pass


def validate_entity_custom_fields(
    entity_type: str,
    incoming: Any,
    tenant_db: str,
    existing: dict[str, Any] | None = None,
    is_partial: bool = False,
) -> dict[str, Any]:
    """Validate entity custom_fields JSON against tenant CustomFieldDefinition schema."""
    if incoming is None:
        incoming = {}
    if not isinstance(incoming, dict):
        raise ValidationError({"custom_fields": "Custom fields must be a JSON object."})

    merged = dict(existing or {})
    merged.update(incoming)

    definitions = list(
        CustomFieldDefinition.objects.using(tenant_db).filter(
            entity_type=entity_type,
            is_active=True,
        )
    )
    field_errors: dict[str, str] = {}

    for defn in definitions:
        has_val = defn.key in merged
        val = merged.get(defn.key)

        if defn.is_required and (not has_val or val is None or val == ""):
            if not is_partial or defn.key in incoming:
                field_errors[defn.key] = f"{defn.label} is required."
            continue

        if not has_val or val is None or val == "":
            continue

        if defn.field_type == CustomFieldDefinition.FieldType.NUMBER:
            if isinstance(val, bool):
                field_errors[defn.key] = f"{defn.label} must be a valid number."
                continue
            try:
                num = float(val)
                merged[defn.key] = int(num) if num.is_integer() and isinstance(val, int) else num
            except (TypeError, ValueError):
                field_errors[defn.key] = f"{defn.label} must be a valid number."

        elif defn.field_type == CustomFieldDefinition.FieldType.DATE:
            if isinstance(val, str):
                try:
                    date.fromisoformat(val)
                except ValueError:
                    field_errors[defn.key] = f"{defn.label} must use YYYY-MM-DD format."
            else:
                field_errors[defn.key] = f"{defn.label} must use YYYY-MM-DD format."

        elif defn.field_type == CustomFieldDefinition.FieldType.BOOLEAN:
            if isinstance(val, bool):
                pass
            elif isinstance(val, str) and val.lower() in {"true", "false"}:
                merged[defn.key] = val.lower() == "true"
            else:
                field_errors[defn.key] = f"{defn.label} must be true or false."

        elif defn.field_type == CustomFieldDefinition.FieldType.SELECT:
            if val not in (defn.options or []):
                opts = ", ".join(str(o) for o in (defn.options or []))
                field_errors[defn.key] = f"{defn.label} must be one of: {opts}."

    if field_errors:
        raise ValidationError({"custom_fields": field_errors})
    return merged
