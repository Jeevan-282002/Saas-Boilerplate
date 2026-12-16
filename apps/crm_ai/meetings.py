from collections import Counter
from datetime import timedelta
from typing import Any

from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, Field
from rest_framework.exceptions import ValidationError

from apps.common.tasks import emit_outbox_event
from apps.contacts.models import Contact
from apps.crm.models import Activity, Company, CRMNote, CRMTask, Deal, Lead
from apps.crm_ai.gateway import GeminiGateway
from apps.crm_ai.memory import index_memory_entry
from apps.crm_ai.models import (
    AIExecutionLog,
    CustomerMemoryEntry,
    DealAutopsy,
    MeetingIntelligence,
)
from apps.crm_ai.security import wrap_untrusted_data
from apps.crm_ai.tracking import ensure_ai_settings
from apps.tenants.audit import log_audit_event


class _ActionItemSchema(BaseModel):
    title: str = Field(..., min_length=1)
    priority: str = Field(default="medium")
    due_days: int = Field(default=2, ge=0, le=90)


class _MeetingAnalysisSchema(BaseModel):
    executive_summary: str = Field(..., min_length=1)
    sentiment: str = Field(default="neutral")
    key_points: list[str] = Field(default_factory=list)
    objections: list[str] = Field(default_factory=list)
    buying_signals: list[str] = Field(default_factory=list)
    action_items: list[_ActionItemSchema] = Field(default_factory=list)


class _DealAutopsySchema(BaseModel):
    primary_cause: str = Field(..., min_length=1)
    root_causes: list[str] = Field(default_factory=list)
    competitors_mentioned: list[str] = Field(default_factory=list)
    lessons_learned: str = Field(..., min_length=1)
    playbook_recommendations: list[str] = Field(default_factory=list)


def _mock_extract_meeting(title: str, transcript: str) -> dict[str, Any]:
    lines = [ln.strip() for ln in transcript.splitlines() if ln.strip()]
    obj_kws = ("concern", "expensive", "price", "budget", "blocker", "security")
    sig_kws = ("approved", "ready", "timeline", "go live", "rollout", "sign")
    objections = [ln for ln in lines if any(w in ln.lower() for w in obj_kws)][:4]
    signals = [ln for ln in lines if any(w in ln.lower() for w in sig_kws)][:4]
    actions = []
    for ln in lines:
        low = ln.lower()
        if any(k in low for k in ("todo", "action", "follow up", "send", "schedule")):
            actions.append(
                {
                    "title": ln[:160],
                    "priority": "high" if "urgent" in low or "asap" in low else "medium",
                    "due_days": 2,
                }
            )
    if not actions:
        actions.append(
            {
                "title": f"Send follow-up recap for {title}"[:160],
                "priority": "medium",
                "due_days": 2,
            }
        )

    sentiment = (
        "positive"
        if len(signals) > len(objections)
        else ("mixed" if objections else "neutral")
    )
    first_line = lines[0][:200] if lines else "Summary recorded."
    return {
        "executive_summary": f"Meeting '{title}': {first_line}",
        "sentiment": sentiment,
        "key_points": lines[:4],
        "objections": objections,
        "buying_signals": signals,
        "action_items": actions[:5],
    }


def analyze_meeting_transcript(
    tenant,
    *,
    title: str,
    transcript: str,
    activity_id: int | None = None,
    company_id: int | None = None,
    contact_id: int | None = None,
    deal_id: int | None = None,
    lead_id: int | None = None,
    auto_create_tasks: bool = False,
    user,
) -> MeetingIntelligence:
    """Analyze a meeting transcript into summary, objections, signals, and action items."""
    tenant_db = tenant.database_alias
    clean_transcript = (transcript or "").strip()
    if not clean_transcript:
        raise ValidationError({"raw_transcript": "Meeting transcript cannot be empty."})

    activity = (
        Activity.objects.using(tenant_db).filter(pk=activity_id).first()
        if activity_id
        else None
    )
    if activity_id and not activity:
        raise ValidationError({"activity_id": "Activity not found."})

    company = Company.objects.using(tenant_db).filter(pk=company_id).first() if company_id else None
    contact = Contact.objects.using(tenant_db).filter(pk=contact_id).first() if contact_id else None
    deal = Deal.objects.using(tenant_db).filter(pk=deal_id).first() if deal_id else None
    lead = Lead.objects.using(tenant_db).filter(pk=lead_id).first() if lead_id else None

    if activity:
        company = company or activity.company
        contact = contact or activity.contact
        deal = deal or activity.deal
        lead = lead or activity.lead

    ai_cfg = ensure_ai_settings(tenant_db)
    gateway = GeminiGateway(tenant, user=user)
    res = gateway.generate_structured(
        feature=AIExecutionLog.Feature.MEETING,
        system_prompt=(
            "Analyze the B2B sales meeting transcript. Extract executive_summary, sentiment "
            "(positive/neutral/mixed/negative), key_points, objections, buying_signals, and "
            "action_items (with title, priority low/medium/high/urgent, due_days)."
        ),
        user_prompt=wrap_untrusted_data(
            {"title": title, "transcript": clean_transcript},
            redact=ai_cfg.redact_pii_before_llm,
        ),
        response_schema=_MeetingAnalysisSchema,
        entity_type="deal" if deal else ("company" if company else ""),
        entity_id=deal.pk if deal else (company.pk if company else None),
        mock_builder=lambda: _mock_extract_meeting(title, clean_transcript),
    )

    sentiment_val = res.data.get("sentiment", "neutral").lower()
    if sentiment_val not in set(MeetingIntelligence.Sentiment.values):
        sentiment_val = MeetingIntelligence.Sentiment.NEUTRAL

    meeting = MeetingIntelligence.objects.using(tenant_db).create(
        activity=activity,
        company=company,
        contact=contact,
        deal=deal,
        lead=lead,
        title=title[:200],
        raw_transcript=clean_transcript,
        executive_summary=res.data["executive_summary"],
        sentiment=sentiment_val,
        key_points=res.data["key_points"],
        objections=res.data["objections"],
        buying_signals=res.data["buying_signals"],
        action_items=res.data["action_items"],
        created_by_id=user.pk,
    )

    # Index meeting intelligence into Customer Memory Engine for linked primary entity
    mem_target = None
    if deal:
        mem_target = ("deal", deal.pk)
    elif company:
        mem_target = ("company", company.pk)
    elif contact:
        mem_target = ("contact", contact.pk)
    if mem_target:
        index_memory_entry(
            tenant,
            entity_type=mem_target[0],
            entity_id=mem_target[1],
            source_type=CustomerMemoryEntry.SourceType.MEETING,
            source_id=meeting.pk,
            title=f"Meeting: {meeting.title}",
            content=f"{meeting.executive_summary}\nObjections: {', '.join(meeting.objections)}",
            metadata={"sentiment": meeting.sentiment},
            user=user,
        )

    if auto_create_tasks:
        create_tasks_from_meeting(tenant, meeting.pk, user=user)
        meeting.refresh_from_db(using=tenant_db)

    return meeting


def create_tasks_from_meeting(tenant, meeting_id: int, *, user) -> list[int]:
    """Convert extracted meeting action_items into tenant CRMTask records idempotently."""
    tenant_db = tenant.database_alias
    now = timezone.now()
    valid_priorities = set(CRMTask.Priority.values)

    with transaction.atomic(using=tenant_db):
        meeting = (
            MeetingIntelligence.objects.using(tenant_db)
            .select_for_update()
            .filter(pk=meeting_id)
            .first()
        )
        if not meeting:
            raise ValidationError({"meeting_id": "Meeting intelligence record not found."})
        if meeting.created_task_ids:
            return list(meeting.created_task_ids)

        created_ids: list[int] = []
        for item in meeting.action_items or []:
            if not isinstance(item, dict) or not item.get("title"):
                continue
            prio = str(item.get("priority", "medium")).lower()
            if prio not in valid_priorities:
                prio = CRMTask.Priority.MEDIUM
            due_days = int(item.get("due_days", 2) or 2)
            task = CRMTask.objects.using(tenant_db).create(
                title=str(item["title"])[:200],
                description=f"Auto-extracted from meeting: {meeting.title}",
                priority=prio,
                due_at=now + timedelta(days=max(0, due_days)),
                company=meeting.company,
                contact=meeting.contact,
                deal=meeting.deal,
                lead=meeting.lead,
                owner_id=user.pk,
                assigned_to_id=user.pk,
            )
            created_ids.append(task.pk)

        meeting.created_task_ids = created_ids
        meeting.save(using=tenant_db, update_fields=["created_task_ids"])

    if created_ids:
        log_audit_event(
            tenant=tenant,
            action="crm_ai.meeting_tasks.created",
            resource_type="MeetingIntelligence",
            resource_id=meeting.pk,
            actor=user,
            metadata={"created_task_ids": created_ids},
        )
        emit_outbox_event(
            event_name="crm_ai.meeting_tasks.created",
            payload={"meeting_id": meeting.pk, "created_task_ids": created_ids},
            tenant=tenant,
        )
    return created_ids


def generate_deal_autopsy(tenant, deal_id: int, *, user) -> DealAutopsy:
    """Analyze a closed Won or Lost deal into root causes, competitors, and playbook lessons."""
    tenant_db = tenant.database_alias
    deal = (
        Deal.objects.using(tenant_db)
        .filter(pk=deal_id)
        .select_related("stage", "company", "primary_contact")
        .first()
    )
    if not deal:
        raise ValidationError({"deal_id": "Deal not found."})
    if deal.stage.stage_type not in {"won", "lost"}:
        raise ValidationError(
            {"stage": "Deal autopsy can only be generated for deals in a Won or Lost stage."}
        )

    outcome = (
        DealAutopsy.Outcome.WON
        if deal.stage.stage_type == "won"
        else DealAutopsy.Outcome.LOST
    )
    notes = list(CRMNote.objects.using(tenant_db).filter(deal=deal)[:10])
    acts = list(Activity.objects.using(tenant_db).filter(deal=deal)[:15])
    meetings = list(MeetingIntelligence.objects.using(tenant_db).filter(deal=deal)[:5])

    close_dt = deal.actual_close_date or timezone.now().date()
    cycle_days = max(0, (close_dt - deal.created_at.date()).days)
    velocity_summary = {
        "cycle_days": cycle_days,
        "activities_count": len(acts),
        "notes_count": len(notes),
        "meetings_count": len(meetings),
        "amount": str(deal.amount),
        "stage_name": deal.stage.name,
    }

    ai_cfg = ensure_ai_settings(tenant_db)
    gateway = GeminiGateway(tenant, user=user)
    all_objections = [obj for m in meetings for obj in (m.objections or [])]

    evidence_count = len(notes) + len(acts) + len(meetings) + (1 if deal.lost_reason else 0)
    if evidence_count == 0:
        default_cause = (
            "Insufficient evidence (no notes, meetings, activities, or lost reason recorded)"
        )
        default_root_causes = [
            "Uncertain: zero deal notes, activities, or meeting transcripts were logged."
        ]
        default_lessons = (
            f"Deal '{deal.title}' closed {outcome} after {cycle_days} days with insufficient "
            "recorded CRM evidence to determine a verified root cause."
        )
        default_recs = [
            "Require reps to record structured exit reasons and discovery notes "
            "before closing deals."
        ]
    else:
        default_cause = (
            deal.lost_reason
            if outcome == "lost" and deal.lost_reason
            else (
                "Strong executive sponsorship & value fit"
                if outcome == "won"
                else "Unresolved deal blockers (review notes and meeting objections)"
            )
        )
        default_root_causes = [default_cause, *all_objections[:2]]
        default_lessons = (
            f"Deal '{deal.title}' closed {outcome} after {cycle_days} days with "
            f"{len(acts)} logged activity touchpoints."
        )
        default_recs = [
            "Document decision criteria and security requirements before Proposal stage.",
            "Maintain multi-threaded executive stakeholder alignment.",
        ]

    context_payload = {
        "title": deal.title,
        "outcome": outcome,
        "amount": str(deal.amount),
        "lost_reason": deal.lost_reason,
        "evidence_count": evidence_count,
        "cycle_days": cycle_days,
        "notes": [n.content[:250] for n in notes],
        "activities": [f"{a.activity_type}: {a.subject} ({a.outcome})" for a in acts],
        "meeting_objections": all_objections,
    }

    res = gateway.generate_structured(
        feature=AIExecutionLog.Feature.AUTOPSY,
        system_prompt=(
            "You are a Revenue Operations Deal Autopsy analyst. Inspect this closed deal and "
            "return primary_cause, root_causes, competitors_mentioned, lessons_learned, and "
            "playbook_recommendations. If evidence_count is 0, explicitly mark primary_cause as "
            "insufficient evidence / uncertain instead of inventing reasons."
        ),
        user_prompt=wrap_untrusted_data(context_payload, redact=ai_cfg.redact_pii_before_llm),
        response_schema=_DealAutopsySchema,
        use_reasoning_model=True,
        entity_type="deal",
        entity_id=deal.pk,
        mock_builder=lambda: {
            "primary_cause": default_cause[:160],
            "root_causes": default_root_causes,
            "competitors_mentioned": [],
            "lessons_learned": default_lessons,
            "playbook_recommendations": default_recs,
        },
    )

    autopsy, _ = DealAutopsy.objects.using(tenant_db).update_or_create(
        deal=deal,
        defaults={
            "outcome": outcome,
            "primary_cause": res.data["primary_cause"][:160],
            "root_causes": res.data["root_causes"],
            "competitors_mentioned": res.data["competitors_mentioned"],
            "stage_velocity_summary": velocity_summary,
            "lessons_learned": res.data["lessons_learned"],
            "playbook_recommendations": res.data["playbook_recommendations"],
            "generated_by_id": user.pk,
        },
    )
    return autopsy


def get_autopsy_insights(tenant_db: str) -> dict[str, Any]:
    """Aggregate win/loss autopsy patterns across the organization."""
    autopsies = list(DealAutopsy.objects.using(tenant_db).select_related("deal").all())
    won_count = sum(1 for a in autopsies if a.outcome == DealAutopsy.Outcome.WON)
    lost_count = sum(1 for a in autopsies if a.outcome == DealAutopsy.Outcome.LOST)
    lost_causes = Counter(
        a.primary_cause for a in autopsies if a.outcome == DealAutopsy.Outcome.LOST
    )
    won_drivers = Counter(
        a.primary_cause for a in autopsies if a.outcome == DealAutopsy.Outcome.WON
    )
    competitors = Counter(
        comp for a in autopsies for comp in (a.competitors_mentioned or [])
    )
    cycle_days = [
        int((a.stage_velocity_summary or {}).get("cycle_days", 0))
        for a in autopsies
        if a.stage_velocity_summary
    ]
    avg_cycle = round(sum(cycle_days) / len(cycle_days), 1) if cycle_days else 0.0
    return {
        "total_autopsies": len(autopsies),
        "won_analyzed": won_count,
        "lost_analyzed": lost_count,
        "avg_cycle_days": avg_cycle,
        "top_loss_reasons": [
            {"cause": k, "count": v} for k, v in lost_causes.most_common(5)
        ],
        "top_win_drivers": [
            {"cause": k, "count": v} for k, v in won_drivers.most_common(5)
        ],
        "competitors_mentioned": [
            {"name": k, "count": v} for k, v in competitors.most_common(5)
        ],
    }
