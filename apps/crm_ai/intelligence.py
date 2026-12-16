from datetime import timedelta
from typing import Any

from django.db.models import Q
from django.utils import timezone
from pydantic import BaseModel, Field
from rest_framework.exceptions import ValidationError

from apps.contacts.models import Contact
from apps.crm.models import Activity, Company, CRMNote, CRMTask, Deal
from apps.crm.services import ensure_crm_settings
from apps.crm_ai.gateway import AIServiceError, GeminiGateway
from apps.crm_ai.models import AIExecutionLog, CustomerHealthScore, HealthScoreSnapshot
from apps.crm_ai.security import wrap_untrusted_data
from apps.crm_ai.tracking import ensure_ai_settings


class _HealthNarrativeSchema(BaseModel):
    summary: str = Field(..., min_length=1)
    risk_factors: list[str] = Field(default_factory=list)
    recommended_actions: list[str] = Field(default_factory=list)


def _clamp(val: int, lo: int = 0, hi: int = 100) -> int:
    return max(lo, min(hi, int(val)))


def _risk_from_score(score: int) -> str:
    if score >= 75:
        return CustomerHealthScore.RiskLevel.HEALTHY
    if score >= 50:
        return CustomerHealthScore.RiskLevel.WATCH
    if score >= 30:
        return CustomerHealthScore.RiskLevel.AT_RISK
    return CustomerHealthScore.RiskLevel.CRITICAL


def _collect_entity_signals(tenant_db: str, entity_type: str, entity_id: int) -> dict[str, Any]:
    now = timezone.now()
    since_30d = now - timedelta(days=30)
    crm_cfg = ensure_crm_settings(tenant_db)
    stale_days = crm_cfg.stale_deal_days

    company_obj = None
    contact_obj = None
    deal_obj = None

    if entity_type == "company":
        company_obj = (
            Company.objects.using(tenant_db).filter(pk=entity_id, is_archived=False).first()
        )
        if not company_obj:
            raise ValidationError({"entity_id": "Company not found."})
        label = company_obj.name
        act_q = Q(company=company_obj)
        task_q = Q(company=company_obj)
        note_q = Q(company=company_obj)
        deals_qs = Deal.objects.using(tenant_db).filter(
            company=company_obj, is_archived=False
        ).select_related("stage")
    elif entity_type == "contact":
        contact_obj = (
            Contact.objects.using(tenant_db).filter(pk=entity_id, is_archived=False).first()
        )
        if not contact_obj:
            raise ValidationError({"entity_id": "Contact not found."})
        label = f"{contact_obj.first_name} {contact_obj.last_name}".strip() or contact_obj.email
        company_obj = contact_obj.company_profile
        act_q = Q(contact=contact_obj)
        task_q = Q(contact=contact_obj)
        note_q = Q(contact=contact_obj)
        deals_qs = Deal.objects.using(tenant_db).filter(
            primary_contact=contact_obj, is_archived=False
        ).select_related("stage")
    elif entity_type == "deal":
        deal_obj = (
            Deal.objects.using(tenant_db)
            .filter(pk=entity_id, is_archived=False)
            .select_related("stage", "company", "primary_contact")
            .first()
        )
        if not deal_obj:
            raise ValidationError({"entity_id": "Deal not found."})
        label = deal_obj.title
        company_obj = deal_obj.company
        contact_obj = deal_obj.primary_contact
        act_q = Q(deal=deal_obj)
        task_q = Q(deal=deal_obj)
        note_q = Q(deal=deal_obj)
        deals_qs = Deal.objects.using(tenant_db).filter(pk=deal_obj.pk).select_related("stage")
    else:
        raise ValidationError({"entity_type": "entity_type must be contact, company, or deal."})

    activities = Activity.objects.using(tenant_db).filter(act_q)
    recent_activities_30d = activities.filter(created_at__gte=since_30d).count()
    completed_activities_30d = activities.filter(
        status=Activity.Status.COMPLETED, created_at__gte=since_30d
    ).count()
    latest_act = activities.order_by("-created_at").first()
    days_since_activity = (
        (now - latest_act.created_at).days if latest_act else 45
    )

    if contact_obj and contact_obj.last_contacted_at:
        days_since_contact = (now - contact_obj.last_contacted_at).days
        days_since_activity = min(days_since_activity, max(0, days_since_contact))

    open_tasks_qs = CRMTask.objects.using(tenant_db).filter(task_q).exclude(
        status__in=[CRMTask.Status.COMPLETED, CRMTask.Status.CANCELED]
    )
    overdue_tasks = open_tasks_qs.filter(due_at__lt=now).count()
    open_tasks = open_tasks_qs.count()
    recent_notes_qs = CRMNote.objects.using(tenant_db).filter(
        note_q, created_at__gte=since_30d
    )
    recent_notes_30d = recent_notes_qs.count()

    complaint_kws = (
        "complaint",
        "unhappy",
        "escalat",
        "cancel",
        "churn",
        "refund",
        "disappointed",
        "outage",
        "unresolved",
        "urgent bug",
    )
    complaint_signals = 0
    for note in recent_notes_qs[:20]:
        low = (note.content or "").lower()
        if any(kw in low for kw in complaint_kws):
            complaint_signals += 1
    for act in activities.filter(created_at__gte=since_30d)[:20]:
        low = f"{act.subject} {act.description} {act.outcome}".lower()
        if any(kw in low for kw in complaint_kws):
            complaint_signals += 1

    open_deals = [d for d in deals_qs if d.stage.stage_type == "open"]
    won_deals = [d for d in deals_qs if d.stage.stage_type == "won"]
    lost_deals = [d for d in deals_qs if d.stage.stage_type == "lost"]
    stale_open_deals = sum(
        1 for d in open_deals if (now - d.updated_at).days >= stale_days
    )
    past_close_deals = sum(
        1
        for d in open_deals
        if d.expected_close_date and d.expected_close_date < now.date()
    )

    # Component scores (0-100)
    engagement = _clamp(
        40
        + (recent_activities_30d * 12)
        + (completed_activities_30d * 8)
        + (recent_notes_30d * 6)
        - (complaint_signals * 14)
    )
    if days_since_activity > 21:
        engagement = _clamp(engagement - min(35, (days_since_activity - 21) * 2))

    momentum = _clamp(
        65
        + (len(won_deals) * 15)
        - (stale_open_deals * 22)
        - (past_close_deals * 18)
        - (len(lost_deals) * 12)
        - (complaint_signals * 10)
    )
    responsiveness = _clamp(
        85 - (overdue_tasks * 18) - max(0, days_since_activity - 7) * 2 - (complaint_signals * 18)
    )

    overall = _clamp(round(engagement * 0.40 + momentum * 0.35 + responsiveness * 0.25))
    risk_level = _risk_from_score(overall)

    risk_factors: list[str] = []
    if complaint_signals > 0:
        risk_factors.append(
            f"{complaint_signals} unresolved complaint or escalation signal(s) detected."
        )
    if days_since_activity >= 14:
        risk_factors.append(f"No recorded touchpoint in {days_since_activity} days.")
    if overdue_tasks > 0:
        risk_factors.append(f"{overdue_tasks} overdue follow-up task(s) pending.")
    if stale_open_deals > 0:
        risk_factors.append(f"{stale_open_deals} deal(s) stagnant beyond {stale_days} days.")
    if past_close_deals > 0:
        risk_factors.append(f"{past_close_deals} open deal(s) past expected close date.")
    if recent_activities_30d == 0:
        risk_factors.append("Zero activities logged in the last 30 days.")

    actions: list[str] = []
    if complaint_signals > 0:
        actions.append(f"Initiate executive recovery outreach to resolve {label}'s complaints.")
    if overdue_tasks > 0:
        actions.append("Complete or reschedule overdue follow-up tasks immediately.")
    if days_since_activity >= 10:
        actions.append(f"Schedule a check-in call or email with {label}.")
    if stale_open_deals > 0 or past_close_deals > 0:
        actions.append("Review deal blockers and update close date or next stage milestone.")
    if not actions:
        actions.append(f"Maintain cadence with {label} and confirm next value milestone.")

    return {
        "entity_type": entity_type,
        "entity_id": entity_id,
        "entity_label": label,
        "company": company_obj,
        "contact": contact_obj,
        "deal": deal_obj,
        "score": overall,
        "risk_level": risk_level,
        "engagement_score": engagement,
        "momentum_score": momentum,
        "responsiveness_score": responsiveness,
        "signals": {
            "recent_activities_30d": recent_activities_30d,
            "completed_activities_30d": completed_activities_30d,
            "days_since_activity": days_since_activity,
            "overdue_tasks": overdue_tasks,
            "open_tasks": open_tasks,
            "recent_notes_30d": recent_notes_30d,
            "open_deals_count": len(open_deals),
            "won_deals_count": len(won_deals),
            "stale_open_deals": stale_open_deals,
            "past_close_deals": past_close_deals,
            "complaint_signals": complaint_signals,
        },
        "default_risk_factors": risk_factors,
        "default_actions": actions,
    }


def recompute_health_score(
    tenant,
    entity_type: str,
    entity_id: int,
    *,
    user=None,
    use_llm: bool = True,
) -> CustomerHealthScore:
    """Compute and persist a relationship health score and trend snapshot in tenant DB."""
    tenant_db = tenant.database_alias
    info = _collect_entity_signals(tenant_db, entity_type, entity_id)
    now = timezone.now()

    summary = (
        f"{info['entity_label']} is {info['risk_level'].replace('_', ' ')} "
        f"(score {info['score']}/100) with {info['signals']['recent_activities_30d']} "
        f"touchpoint(s) in the last 30 days and {info['signals']['overdue_tasks']} overdue task(s)."
    )
    risk_factors = info["default_risk_factors"]
    actions = info["default_actions"]

    ai_cfg = ensure_ai_settings(tenant_db)
    if use_llm and ai_cfg.ai_enabled:
        try:
            gateway = GeminiGateway(tenant, user=user)
            prompt_data = {
                "entity": info["entity_label"],
                "entity_type": entity_type,
                "score": info["score"],
                "risk_level": info["risk_level"],
                "signals": info["signals"],
                "detected_risks": risk_factors,
            }
            res = gateway.generate_structured(
                feature=AIExecutionLog.Feature.HEALTH,
                system_prompt=(
                    "You are a B2B Customer Relationship Intelligence analyst. "
                    "Given quantitative CRM health signals, produce a concise executive summary, "
                    "key risk factors, and concrete next actions."
                ),
                user_prompt=wrap_untrusted_data(prompt_data, redact=ai_cfg.redact_pii_before_llm),
                response_schema=_HealthNarrativeSchema,
                entity_type=entity_type,
                entity_id=entity_id,
                mock_builder=lambda: {
                    "summary": summary,
                    "risk_factors": risk_factors,
                    "recommended_actions": actions,
                },
            )
            summary = res.data["summary"]
            risk_factors = res.data["risk_factors"] or risk_factors
            actions = res.data["recommended_actions"] or actions
        except AIServiceError:
            # Keep quantitative score resilient if upstream Gemini fails
            pass

    prev = (
        CustomerHealthScore.objects.using(tenant_db)
        .filter(entity_type=entity_type, entity_id=entity_id)
        .values("score")
        .first()
    )
    obj, _ = CustomerHealthScore.objects.using(tenant_db).update_or_create(
        entity_type=entity_type,
        entity_id=entity_id,
        defaults={
            "entity_label": info["entity_label"][:220],
            "company": info["company"],
            "contact": info["contact"],
            "deal": info["deal"],
            "score": info["score"],
            "risk_level": info["risk_level"],
            "engagement_score": info["engagement_score"],
            "momentum_score": info["momentum_score"],
            "responsiveness_score": info["responsiveness_score"],
            "signals": info["signals"],
            "risk_factors": risk_factors,
            "recommended_actions": actions,
            "ai_summary": summary,
            "computed_at": now,
        },
    )
    HealthScoreSnapshot.objects.using(tenant_db).create(
        health_score=obj,
        score=obj.score,
        risk_level=obj.risk_level,
    )
    if obj.score < 50 and (prev is None or prev["score"] >= 50):
        try:
            from apps.crm_ai.workflows import trigger_workflows_for_event

            trigger_workflows_for_event(
                tenant,
                "health.dropped",
                {
                    "entity_type": entity_type,
                    "entity_id": entity_id,
                    "score": obj.score,
                    "risk_level": obj.risk_level,
                },
                actor=user,
            )
        except Exception:
            pass
    return obj


def recompute_all_health_scores(
    tenant,
    *,
    user=None,
    limit: int = 50,
    use_llm: bool = True,
) -> list[CustomerHealthScore]:
    """Recompute health scores for active companies, contacts, and open deals."""
    tenant_db = tenant.database_alias
    updated: list[CustomerHealthScore] = []
    for comp in Company.objects.using(tenant_db).filter(is_archived=False)[:limit]:
        updated.append(
            recompute_health_score(tenant, "company", comp.pk, user=user, use_llm=use_llm)
        )
    for deal in (
        Deal.objects.using(tenant_db)
        .filter(is_archived=False, stage__stage_type="open")[:limit]
    ):
        updated.append(
            recompute_health_score(tenant, "deal", deal.pk, user=user, use_llm=use_llm)
        )
    for contact in Contact.objects.using(tenant_db).filter(is_archived=False)[:limit]:
        updated.append(
            recompute_health_score(tenant, "contact", contact.pk, user=user, use_llm=use_llm)
        )
    return updated
