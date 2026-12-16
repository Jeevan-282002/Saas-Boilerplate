from datetime import timedelta
from typing import Any

from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, Field
from rest_framework.exceptions import ValidationError

from apps.common.tasks import emit_outbox_event
from apps.contacts.models import Contact
from apps.crm.models import Activity, Company, CRMNote, CRMTask, Deal, Lead
from apps.crm.services import convert_lead_atomic, move_deal_stage_atomic
from apps.crm_ai.gateway import GeminiGateway
from apps.crm_ai.models import AgentActionProposal, AIExecutionLog, LeadPriorityInsight
from apps.crm_ai.security import wrap_untrusted_data
from apps.crm_ai.tracking import ensure_ai_settings
from apps.tenants.audit import log_audit_event


class _LeadAnalysisSchema(BaseModel):
    rationale: str = Field(..., min_length=1)
    next_best_action: str = Field(..., min_length=1)
    followup_draft: str = Field(..., min_length=1)


class _FollowupDraftSchema(BaseModel):
    subject: str = Field(..., min_length=1)
    body: str = Field(..., min_length=1)
    call_to_action: str = Field(..., min_length=1)


def _lead_tier(score: int) -> str:
    if score >= 75:
        return LeadPriorityInsight.Tier.HOT
    if score >= 45:
        return LeadPriorityInsight.Tier.WARM
    return LeadPriorityInsight.Tier.COLD


def _compute_lead_priority_score(lead: Lead, activity_count: int) -> int:
    score = int(lead.score or 0) * 0.55
    if lead.estimated_value:
        val = float(lead.estimated_value)
        score += 20 if val >= 25000 else (12 if val >= 5000 else 6)
    if lead.status == Lead.Status.QUALIFIED:
        score += 18
    elif lead.status == Lead.Status.CONTACTED:
        score += 10
    if lead.source in {Lead.Source.REFERRAL, Lead.Source.PARTNER}:
        score += 8
    score += min(12, activity_count * 4)
    return max(0, min(100, round(score)))


def _create_proposal_if_absent(
    tenant_db: str,
    *,
    action_type: str,
    title: str,
    rationale: str,
    confidence: float,
    entity_type: str,
    entity_id: int,
    proposed_payload: dict[str, Any],
    proposed_by_id: int,
) -> AgentActionProposal:
    existing = (
        AgentActionProposal.objects.using(tenant_db)
        .filter(
            status=AgentActionProposal.Status.PENDING,
            action_type=action_type,
            entity_type=entity_type,
            entity_id=entity_id,
        )
        .first()
    )
    if existing:
        return existing
    return AgentActionProposal.objects.using(tenant_db).create(
        action_type=action_type,
        title=title[:200],
        rationale=rationale,
        confidence=confidence,
        entity_type=entity_type,
        entity_id=entity_id,
        proposed_payload=proposed_payload,
        proposed_by_id=proposed_by_id,
    )


def prioritize_leads(
    tenant,
    *,
    user,
    limit: int = 25,
    create_proposals: bool = True,
) -> list[LeadPriorityInsight]:
    """Score active leads, generate next-best-actions, and queue approval-gated proposals."""
    tenant_db = tenant.database_alias
    ai_cfg = ensure_ai_settings(tenant_db)
    gateway = GeminiGateway(tenant, user=user)
    leads = list(
        Lead.objects.using(tenant_db)
        .filter(status__in=[Lead.Status.NEW, Lead.Status.CONTACTED, Lead.Status.QUALIFIED])
        .order_by("-score", "-created_at")[:limit]
    )
    insights: list[LeadPriorityInsight] = []
    now = timezone.now()

    for lead in leads:
        act_count = Activity.objects.using(tenant_db).filter(lead=lead).count()
        priority_score = _compute_lead_priority_score(lead, act_count)
        tier = _lead_tier(priority_score)
        conversion_likelihood = max(10, min(95, round(priority_score * 0.9)))
        full_name = (
            f"{lead.first_name} {lead.last_name}".strip()
            or lead.email
            or f"Lead #{lead.pk}"
        )

        default_action = (
            f"Convert {full_name} into an active Deal"
            if lead.status == Lead.Status.QUALIFIED and priority_score >= 75
            else f"Schedule qualification call with {full_name}"
        )
        default_draft = (
            f"Hi {lead.first_name or 'there'},\n\n"
            f"Following up on {lead.company_name or 'your team'}'s goals — "
            "would you have 15 minutes this week to review next steps?\n\nBest regards,"
        )
        default_rationale = (
            f"Lead score {lead.score}, status '{lead.status}', "
            f"source '{lead.source}', {act_count} recorded touchpoint(s)."
        )

        res = gateway.generate_structured(
            feature=AIExecutionLog.Feature.AGENT,
            system_prompt=(
                "You are an enterprise AI Sales Agent. Analyze the lead data and produce a "
                "concise rationale, single next_best_action, and tailored follow-up draft."
            ),
            user_prompt=wrap_untrusted_data(
                {
                    "name": full_name,
                    "company": lead.company_name,
                    "title": lead.job_title,
                    "status": lead.status,
                    "source": lead.source,
                    "score": lead.score,
                    "estimated_value": str(lead.estimated_value or 0),
                    "priority_score": priority_score,
                },
                redact=ai_cfg.redact_pii_before_llm,
            ),
            response_schema=_LeadAnalysisSchema,
            entity_type="lead",
            entity_id=lead.pk,
            mock_builder=lambda da=default_action, dd=default_draft, dr=default_rationale: {
                "rationale": dr,
                "next_best_action": da,
                "followup_draft": dd,
            },
        )

        insight, _ = LeadPriorityInsight.objects.using(tenant_db).update_or_create(
            lead=lead,
            defaults={
                "ai_priority_score": priority_score,
                "priority_tier": tier,
                "conversion_likelihood": conversion_likelihood,
                "rationale": res.data["rationale"],
                "next_best_action": res.data["next_best_action"][:255],
                "suggested_followup_draft": res.data["followup_draft"],
                "computed_at": now,
            },
        )
        insights.append(insight)

        if create_proposals and priority_score >= 65:
            if lead.status == Lead.Status.QUALIFIED and priority_score >= 75:
                _create_proposal_if_absent(
                    tenant_db,
                    action_type=AgentActionProposal.ActionType.CONVERT_LEAD,
                    title=f"Convert hot lead {full_name} to Deal",
                    rationale=res.data["rationale"],
                    confidence=round(priority_score / 100.0, 2),
                    entity_type="lead",
                    entity_id=lead.pk,
                    proposed_payload={
                        "create_deal": True,
                        "deal_title": f"{lead.company_name or full_name} Opportunity",
                        "deal_amount": str(lead.estimated_value or "0.00"),
                    },
                    proposed_by_id=user.pk,
                )
            else:
                _create_proposal_if_absent(
                    tenant_db,
                    action_type=AgentActionProposal.ActionType.CREATE_TASK,
                    title=f"Follow up with {full_name}",
                    rationale=res.data["rationale"],
                    confidence=round(priority_score / 100.0, 2),
                    entity_type="lead",
                    entity_id=lead.pk,
                    proposed_payload={
                        "title": res.data["next_best_action"][:180],
                        "priority": "high" if tier == "hot" else "medium",
                        "due_days": 1 if tier == "hot" else 3,
                        "description": res.data["followup_draft"],
                    },
                    proposed_by_id=user.pk,
                )

    insights.sort(key=lambda item: item.ai_priority_score, reverse=True)
    return insights


def draft_followup_message(
    tenant,
    *,
    entity_type: str,
    entity_id: int,
    channel: str = "email",
    tone: str = "consultative",
    stage_proposal: bool = True,
    user=None,
) -> dict[str, Any]:
    """Generate a contextual follow-up draft for a Contact, Lead, or Deal."""
    tenant_db = tenant.database_alias
    ai_cfg = ensure_ai_settings(tenant_db)
    gateway = GeminiGateway(tenant, user=user)

    if entity_type == "lead":
        obj = Lead.objects.using(tenant_db).filter(pk=entity_id).first()
        if not obj:
            raise ValidationError({"entity_id": "Lead not found."})
        name = f"{obj.first_name} {obj.last_name}".strip() or obj.email
        context = {"type": "lead", "name": name, "company": obj.company_name, "status": obj.status}
    elif entity_type == "contact":
        obj = (
            Contact.objects.using(tenant_db)
            .filter(pk=entity_id)
            .select_related("company_profile")
            .first()
        )
        if not obj:
            raise ValidationError({"entity_id": "Contact not found."})
        name = f"{obj.first_name} {obj.last_name}".strip() or obj.email
        comp_name = obj.company_profile.name if obj.company_profile else obj.company
        context = {
            "type": "contact",
            "name": name,
            "company": comp_name,
            "stage": obj.lifecycle_stage,
        }
    elif entity_type == "deal":
        obj = (
            Deal.objects.using(tenant_db)
            .filter(pk=entity_id)
            .select_related("stage", "company", "primary_contact")
            .first()
        )
        if not obj:
            raise ValidationError({"entity_id": "Deal not found."})
        name = obj.title
        context = {
            "type": "deal",
            "title": obj.title,
            "stage": obj.stage.name,
            "amount": str(obj.amount),
            "company": obj.company.name if obj.company else "",
        }
    else:
        raise ValidationError(
            {"entity_type": "Follow-up drafting supports lead, contact, or deal."}
        )

    recent_notes = list(
        CRMNote.objects.using(tenant_db).filter(**{entity_type: entity_id})[:3]
    )
    context["recent_notes"] = [n.content[:200] for n in recent_notes]

    default_subject = f"Next steps regarding {name}"
    default_body = (
        f"Hi {name},\n\n"
        f"I wanted to share a quick follow-up via {channel} regarding {name} "
        "and confirm our next milestone. Let me know a time that works best for you.\n\n"
        "Best regards,"
    )
    res = gateway.generate_structured(
        feature=AIExecutionLog.Feature.AGENT,
        system_prompt=(
            f"Draft a concise, high-converting B2B {channel} follow-up in a {tone} tone. "
            "Use only facts from the provided CRM context."
        ),
        user_prompt=wrap_untrusted_data(context, redact=ai_cfg.redact_pii_before_llm),
        response_schema=_FollowupDraftSchema,
        entity_type=entity_type,
        entity_id=entity_id,
        mock_builder=lambda: {
            "subject": default_subject,
            "body": default_body,
            "call_to_action": "Reply with your preferred 15-minute slot this week.",
        },
    )

    proposal_id = None
    if stage_proposal and user is not None:
        proposal = _create_proposal_if_absent(
            tenant_db,
            action_type=AgentActionProposal.ActionType.LOG_ACTIVITY,
            title=f"Log {channel} follow-up for {name}",
            rationale="Generated personalized follow-up draft ready for approval.",
            confidence=0.88,
            entity_type=entity_type,
            entity_id=entity_id,
            proposed_payload={
                "activity_type": "email" if channel == "email" else "follow_up",
                "subject": res.data["subject"][:180],
                "description": res.data["body"],
            },
            proposed_by_id=user.pk,
        )
        proposal_id = proposal.pk

    return {
        "entity_type": entity_type,
        "entity_id": entity_id,
        "channel": channel,
        "tone": tone,
        "draft": res.data,
        "proposal_id": proposal_id,
    }


def _validated_link_kwargs(tenant_db: str, etype: str, eid: int | None) -> dict[str, Any]:
    if not eid or int(eid) <= 0 or etype not in {"contact", "company", "lead", "deal"}:
        return {}
    model_map = {
        "contact": Contact,
        "company": Company,
        "lead": Lead,
        "deal": Deal,
    }
    if not model_map[etype].objects.using(tenant_db).filter(pk=int(eid)).exists():
        raise ValidationError({"entity_id": f"Target {etype} #{eid} no longer exists."})
    return {f"{etype}_id": int(eid)}


def _execute_proposal_payload(tenant, proposal: AgentActionProposal, reviewer) -> dict[str, Any]:
    tenant_db = tenant.database_alias
    payload = proposal.proposed_payload or {}
    atype = proposal.action_type
    etype = proposal.entity_type
    eid = proposal.entity_id

    if atype == AgentActionProposal.ActionType.CREATE_TASK:
        due_days = int(payload.get("due_days", 2))
        link_kwargs = _validated_link_kwargs(tenant_db, etype, eid)
        task = CRMTask.objects.using(tenant_db).create(
            title=(payload.get("title") or proposal.title)[:200],
            description=payload.get("description", ""),
            priority=payload.get("priority", CRMTask.Priority.MEDIUM),
            due_at=timezone.now() + timedelta(days=max(0, due_days)),
            owner_id=reviewer.pk,
            assigned_to_id=reviewer.pk,
            **link_kwargs,
        )
        return {"created_task_id": task.pk}

    if atype == AgentActionProposal.ActionType.LOG_ACTIVITY:
        link_kwargs = _validated_link_kwargs(tenant_db, etype, eid)
        act = Activity.objects.using(tenant_db).create(
            activity_type=payload.get("activity_type", Activity.ActivityType.FOLLOW_UP),
            subject=(payload.get("subject") or payload.get("message") or proposal.title)[:200],
            description=payload.get("description", ""),
            status=Activity.Status.COMPLETED,
            completed_at=timezone.now(),
            owner_id=reviewer.pk,
            assigned_to_id=reviewer.pk,
            **link_kwargs,
        )
        return {"created_activity_id": act.pk}

    if atype == AgentActionProposal.ActionType.ADD_NOTE:
        link_kwargs = _validated_link_kwargs(tenant_db, etype, eid)
        note = CRMNote.objects.using(tenant_db).create(
            content=payload.get("content") or proposal.rationale or proposal.title,
            author_id=reviewer.pk,
            **link_kwargs,
        )
        return {"created_note_id": note.pk}

    if atype == AgentActionProposal.ActionType.UPDATE_LEAD_STATUS:
        if etype != "lead":
            raise ValidationError({"entity_type": "Expected lead entity for status update."})
        lead = Lead.objects.using(tenant_db).filter(pk=eid).first()
        if not lead:
            raise ValidationError({"entity_id": "Lead not found."})
        new_status = payload.get("status", Lead.Status.QUALIFIED)
        if new_status not in set(Lead.Status.values):
            raise ValidationError({"status": "Invalid lead status."})
        lead.status = new_status
        lead.save(using=tenant_db, update_fields=["status", "updated_at"])
        return {"lead_id": lead.pk, "status": lead.status}

    if atype == AgentActionProposal.ActionType.MOVE_DEAL_STAGE:
        if etype != "deal":
            raise ValidationError({"entity_type": "Expected deal entity for stage move."})
        stage_id = payload.get("stage_id")
        if not stage_id:
            raise ValidationError({"stage_id": "Target pipeline stage_id is required."})
        moved = move_deal_stage_atomic(
            deal_id=eid,
            stage_id=int(stage_id),
            tenant=tenant,
            actor=reviewer,
            lost_reason=payload.get("lost_reason", ""),
        )
        return {"deal_id": moved.pk, "stage": moved.stage.name}

    if atype == AgentActionProposal.ActionType.CONVERT_LEAD:
        if etype != "lead":
            raise ValidationError({"entity_type": "Expected lead entity for conversion."})
        options = {
            "create_deal": bool(payload.get("create_deal", True)),
            "deal_title": payload.get("deal_title", ""),
            "deal_amount": payload.get("deal_amount"),
        }
        result = convert_lead_atomic(
            lead_id=eid,
            tenant=tenant,
            actor=reviewer,
            options=options,
        )
        return {
            "lead_id": result["lead"].pk,
            "contact_id": result["contact"].pk,
            "company_id": result["company"].pk if result["company"] else None,
            "deal_id": result["deal"].pk if result["deal"] else None,
        }

    raise ValidationError({"action_type": f"Unsupported action type: {atype}"})


def approve_and_execute_proposal(
    tenant,
    proposal_id: int,
    *,
    reviewer,
    request=None,
) -> AgentActionProposal:
    """Explicitly approve and atomically execute a pending AI Sales Agent proposal."""
    tenant_db = tenant.database_alias
    with transaction.atomic(using=tenant_db):
        proposal = (
            AgentActionProposal.objects.using(tenant_db)
            .select_for_update()
            .filter(pk=proposal_id)
            .first()
        )
        if not proposal:
            raise ValidationError({"proposal_id": "Action proposal not found."})
        if proposal.status != AgentActionProposal.Status.PENDING:
            raise ValidationError(
                {"status": f"Proposal is already '{proposal.status}' and cannot be approved."}
            )

        now = timezone.now()
        exec_result = _execute_proposal_payload(tenant, proposal, reviewer)
        proposal.status = AgentActionProposal.Status.EXECUTED
        proposal.reviewed_by_id = reviewer.pk
        proposal.reviewed_at = now
        proposal.executed_at = now
        proposal.execution_result = exec_result
        proposal.save(using=tenant_db)

    log_audit_event(
        tenant=tenant,
        action="crm_ai.agent_proposal.executed",
        resource_type="AgentActionProposal",
        resource_id=proposal.pk,
        actor=reviewer,
        metadata={"action_type": proposal.action_type, "result": exec_result},
        request=request,
    )
    emit_outbox_event(
        event_name="crm_ai.agent_proposal.executed",
        payload={"proposal_id": proposal.pk, "action_type": proposal.action_type, **exec_result},
        tenant=tenant,
    )
    return proposal


def reject_proposal(
    tenant,
    proposal_id: int,
    *,
    reviewer,
    reason: str = "",
    request=None,
) -> AgentActionProposal:
    """Reject a pending AI Sales Agent proposal without mutating CRM records."""
    tenant_db = tenant.database_alias
    proposal = AgentActionProposal.objects.using(tenant_db).filter(pk=proposal_id).first()
    if not proposal:
        raise ValidationError({"proposal_id": "Action proposal not found."})
    if proposal.status != AgentActionProposal.Status.PENDING:
        raise ValidationError(
            {"status": f"Proposal is already '{proposal.status}' and cannot be rejected."}
        )
    proposal.status = AgentActionProposal.Status.REJECTED
    proposal.reviewed_by_id = reviewer.pk
    proposal.reviewed_at = timezone.now()
    proposal.execution_result = {"rejected_reason": reason} if reason else {}
    proposal.save(using=tenant_db)

    log_audit_event(
        tenant=tenant,
        action="crm_ai.agent_proposal.rejected",
        resource_type="AgentActionProposal",
        resource_id=proposal.pk,
        actor=reviewer,
        metadata={"action_type": proposal.action_type, "reason": reason},
        request=request,
    )
    return proposal
