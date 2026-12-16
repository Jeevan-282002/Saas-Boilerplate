import re
from datetime import timedelta
from typing import Any

from django.utils import timezone
from pydantic import BaseModel, Field
from rest_framework.exceptions import ValidationError

from apps.common.tasks import emit_outbox_event
from apps.crm.models import CRMNote, CRMTask, Lead
from apps.crm_ai.gateway import GeminiGateway
from apps.crm_ai.models import (
    AgentActionProposal,
    AIExecutionLog,
    AIWorkflowRule,
    AIWorkflowRun,
)
from apps.crm_ai.security import wrap_untrusted_data
from apps.crm_ai.tracking import ensure_ai_settings
from apps.tenants.audit import log_audit_event

ALLOWED_TRIGGERS = {
    "lead.created",
    "lead.updated",
    "lead.stale",
    "deal.stage_changed",
    "deal.stale",
    "activity.completed",
    "health.dropped",
}
ALLOWED_OPERATORS = {"eq", "neq", "gt", "gte", "lt", "lte", "contains", "in"}
ALLOWED_ACTIONS = {
    "create_task",
    "add_note",
    "create_agent_proposal",
    "update_lead_score",
    "emit_notification",
}


class _ConditionSchema(BaseModel):
    field: str = Field(..., min_length=1)
    op: str = Field(..., min_length=1)
    value: str | int | float | list[str]


class _ActionParamsSchema(BaseModel):
    title: str | None = None
    description: str | None = None
    priority: str | None = None
    due_days: int | None = None
    content: str | None = None
    score: int | None = None
    message: str | None = None
    recipient_role: str | None = None


class _ActionSchema(BaseModel):
    type: str = Field(..., min_length=1)
    params: _ActionParamsSchema = Field(default_factory=_ActionParamsSchema)


class _CompiledWorkflowSchema(BaseModel):
    name: str = Field(..., min_length=1)
    description: str = Field(default="")
    trigger_event: str = Field(..., min_length=1)
    conditions: list[_ConditionSchema] = Field(default_factory=list)
    actions: list[_ActionSchema] = Field(default_factory=list)
    requires_approval: bool = Field(default=True)


def validate_workflow_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Enforce strict allowlists on compiled workflow triggers, operators, and actions."""
    trigger = spec.get("trigger_event")
    if trigger not in ALLOWED_TRIGGERS:
        raise ValidationError(
            {
                "trigger_event": (
                    f"Unsupported trigger '{trigger}'. Allowed: {sorted(ALLOWED_TRIGGERS)}"
                )
            }
        )

    conditions = spec.get("conditions") or []
    if not isinstance(conditions, list):
        raise ValidationError({"conditions": "Conditions must be a list."})
    for idx, cond in enumerate(conditions):
        if not isinstance(cond, dict) or cond.get("op") not in ALLOWED_OPERATORS:
            raise ValidationError(
                {"conditions": f"Condition #{idx} has unsupported operator."}
            )
        field_name = str(cond.get("field") or "").strip()
        if not re.fullmatch(r"[a-zA-Z0-9_]{1,64}", field_name):
            raise ValidationError({"conditions": f"Condition #{idx} has invalid field name."})

    actions = spec.get("actions") or []
    if not isinstance(actions, list) or not actions:
        raise ValidationError({"actions": "At least one valid workflow action is required."})
    for idx, act in enumerate(actions):
        if not isinstance(act, dict) or act.get("type") not in ALLOWED_ACTIONS:
            bad_type = act.get("type") if isinstance(act, dict) else act
            raise ValidationError(
                {"actions": f"Action #{idx} type '{bad_type}' is not permitted."}
            )
    return spec


_WORD_NUMBERS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "ten": 10,
    "fourteen": 14,
    "thirty": 30,
}


def _parse_days_count(lower: str) -> int | None:
    m_digit = re.search(r"(\d+)\s+days?", lower)
    if m_digit:
        return int(m_digit.group(1))
    for word, val in _WORD_NUMBERS.items():
        if re.search(rf"\b{word}\s+days?\b", lower):
            return val
    return None


def _mock_compile_instruction(instruction: str) -> dict[str, Any]:
    lower = instruction.lower()
    trigger = "lead.created"
    if "deal" in lower and ("stage" in lower or "won" in lower or "lost" in lower):
        trigger = "deal.stage_changed"
    elif "deal" in lower and "stale" in lower:
        trigger = "deal.stale"
    elif "lead" in lower and any(
        k in lower for k in ("not responded", "no response", "inactive", "stale")
    ):
        trigger = "lead.stale"
    elif "stale" in lower:
        trigger = "deal.stale"
    elif "health" in lower or "risk" in lower:
        trigger = "health.dropped"
    elif "activity" in lower or "meeting" in lower or "call" in lower:
        trigger = "activity.completed"

    conditions: list[dict[str, Any]] = []
    days_n = _parse_days_count(lower)
    if days_n is not None and any(
        k in lower for k in ("not responded", "no response", "inactive", "stale", "for ")
    ):
        conditions.append({"field": "days_since_response", "op": "gte", "value": days_n})
    score_match = re.search(r"score\s*(?:>=|>|above|over)\s*(\d+)", lower)
    if score_match:
        conditions.append({"field": "score", "op": "gte", "value": int(score_match.group(1))})
    amount_match = re.search(r"(?:amount|value)\s*(?:>=|>|above|over)\s*(\d+)", lower)
    if amount_match:
        conditions.append({"field": "amount", "op": "gte", "value": int(amount_match.group(1))})
    if "hot" in lower and not score_match:
        conditions.append({"field": "score", "op": "gte", "value": 75})
    if "at_risk" in lower or "at risk" in lower or "critical" in lower:
        conditions.append({"field": "risk_level", "op": "in", "value": ["at_risk", "critical"]})

    actions: list[dict[str, Any]] = []
    if "task" in lower or "follow" in lower or "remind" in lower:
        actions.append(
            {
                "type": "create_task",
                "params": {
                    "title": f"Auto follow-up: {instruction[:90]}",
                    "priority": "high" if "urgent" in lower or "high" in lower else "medium",
                    "due_days": 1,
                },
            }
        )
    if "note" in lower:
        actions.append(
            {"type": "add_note", "params": {"content": f"Workflow note: {instruction[:180]}"}}
        )
    if "notify" in lower or "alert" in lower:
        notif_params: dict[str, Any] = {"message": f"CRM Alert: {instruction[:140]}"}
        if "assigned" in lower or "salesperson" in lower or "owner" in lower:
            notif_params["recipient_role"] = "assigned_to"
        actions.append({"type": "emit_notification", "params": notif_params})
    if not actions:
        actions.append(
            {
                "type": "create_task",
                "params": {
                    "title": f"Workflow task: {instruction[:100]}",
                    "priority": "medium",
                    "due_days": 2,
                },
            }
        )

    requires_approval = "auto" not in lower and "without approval" not in lower
    return {
        "name": instruction[:80].strip().rstrip("."),
        "description": f"Compiled from natural language: {instruction[:240]}",
        "trigger_event": trigger,
        "conditions": conditions,
        "actions": actions,
        "requires_approval": requires_approval,
    }


def compile_natural_language_workflow(tenant, instruction: str, *, user) -> dict[str, Any]:
    """Convert natural-language automation instructions into a validated declarative rule AST."""
    clean = (instruction or "").strip()
    if not clean:
        raise ValidationError({"instruction": "Natural-language instruction cannot be empty."})

    tenant_db = tenant.database_alias
    ai_cfg = ensure_ai_settings(tenant_db)
    gateway = GeminiGateway(tenant, user=user)

    res = gateway.generate_structured(
        feature=AIExecutionLog.Feature.WORKFLOW,
        system_prompt=(
            "Convert the CRM automation instruction into a safe declarative rule JSON. "
            f"Allowed trigger_event values: {sorted(ALLOWED_TRIGGERS)}. "
            f"Allowed condition operators: {sorted(ALLOWED_OPERATORS)}. "
            f"Allowed action types: {sorted(ALLOWED_ACTIONS)}. "
            "For stale lead / unresponsive lead rules, use trigger_event='lead.stale' and "
            "condition field='days_since_response' with op='gte'. "
            "Always set requires_approval=true unless the instruction explicitly says "
            "'automatically without approval' or 'without approval'."
        ),
        user_prompt=wrap_untrusted_data(clean, redact=ai_cfg.redact_pii_before_llm),
        response_schema=_CompiledWorkflowSchema,
        mock_builder=lambda: _mock_compile_instruction(clean),
    )
    compiled = dict(res.data)
    for act in compiled.get("actions") or []:
        if isinstance(act.get("params"), dict):
            act["params"] = {k: v for k, v in act["params"].items() if v is not None}
    return validate_workflow_spec(compiled)


def evaluate_conditions(conditions: list[dict[str, Any]], payload: dict[str, Any]) -> bool:
    """Safely evaluate declarative rule conditions against a trigger event payload."""
    for cond in conditions or []:
        field = cond["field"]
        op = cond["op"]
        expected = cond.get("value")
        actual = payload.get(field)

        if op == "eq" and actual != expected:
            return False
        if op == "neq" and actual == expected:
            return False
        if op in {"gt", "gte", "lt", "lte"}:
            try:
                a_num = float(actual)
                e_num = float(expected)
            except (TypeError, ValueError):
                return False
            if op == "gt" and not (a_num > e_num):
                return False
            if op == "gte" and not (a_num >= e_num):
                return False
            if op == "lt" and not (a_num < e_num):
                return False
            if op == "lte" and not (a_num <= e_num):
                return False
        if op == "contains":
            if expected is None or str(expected).lower() not in str(actual or "").lower():
                return False
        if op == "in":
            if not isinstance(expected, list) or actual not in expected:
                return False
    return True


def execute_workflow_rule(
    tenant,
    rule: AIWorkflowRule,
    payload: dict[str, Any],
    *,
    actor=None,
    depth: int = 0,
    dedupe: bool = False,
    dedupe_window_minutes: int | None = None,
) -> AIWorkflowRun:
    """Execute or stage an AIWorkflowRule safely with loop protection and deduplication."""
    tenant_db = tenant.database_alias
    if depth > 1:
        return AIWorkflowRun.objects.using(tenant_db).create(
            rule=rule,
            trigger_event=rule.trigger_event,
            trigger_payload=payload,
            status=AIWorkflowRun.Status.FAILED,
            error_message="Maximum workflow recursion depth exceeded.",
            finished_at=timezone.now(),
        )

    validate_workflow_spec(
        {
            "trigger_event": rule.trigger_event,
            "conditions": rule.conditions,
            "actions": rule.actions,
        }
    )

    entity_type = str(payload.get("entity_type") or "")
    raw_entity_id = payload.get("entity_id")
    try:
        entity_id = int(raw_entity_id) if raw_entity_id not in (None, "") else None
    except (TypeError, ValueError):
        entity_id = None

    if dedupe and entity_type and entity_id:
        window_mins = (
            dedupe_window_minutes
            if dedupe_window_minutes is not None
            else (24 * 60 if rule.trigger_event in {"lead.stale", "deal.stale"} else 5)
        )
        cutoff = timezone.now() - timedelta(minutes=max(1, window_mins))
        recent_dup = (
            AIWorkflowRun.objects.using(tenant_db)
            .filter(
                rule=rule,
                trigger_event=rule.trigger_event,
                started_at__gte=cutoff,
                status__in=[
                    AIWorkflowRun.Status.SUCCESS,
                    AIWorkflowRun.Status.AWAITING_APPROVAL,
                ],
                trigger_payload__entity_type=entity_type,
                trigger_payload__entity_id=entity_id,
            )
            .exists()
        )
        if recent_dup:
            return AIWorkflowRun.objects.using(tenant_db).create(
                rule=rule,
                trigger_event=rule.trigger_event,
                trigger_payload=payload,
                status=AIWorkflowRun.Status.SKIPPED,
                error_message="Duplicate trigger suppressed within deduplication window.",
                finished_at=timezone.now(),
            )

    if not evaluate_conditions(rule.conditions, payload):
        return AIWorkflowRun.objects.using(tenant_db).create(
            rule=rule,
            trigger_event=rule.trigger_event,
            trigger_payload=payload,
            status=AIWorkflowRun.Status.SKIPPED,
            finished_at=timezone.now(),
        )

    actor_id = getattr(actor, "pk", None) or rule.created_by_id
    link_kwargs = (
        {f"{entity_type}_id": int(entity_id)}
        if entity_type in {"contact", "company", "lead", "deal"} and entity_id
        else {}
    )

    executed_records: list[dict[str, Any]] = []
    if rule.requires_approval:
        for act in rule.actions:
            atype = act["type"]
            mapped = (
                AgentActionProposal.ActionType.CREATE_TASK
                if atype == "create_task"
                else (
                    AgentActionProposal.ActionType.ADD_NOTE
                    if atype == "add_note"
                    else AgentActionProposal.ActionType.LOG_ACTIVITY
                )
            )
            prop = AgentActionProposal.objects.using(tenant_db).create(
                action_type=mapped,
                title=f"[Workflow: {rule.name[:80]}] {atype}",
                rationale=f"Triggered by rule '{rule.name}' on {rule.trigger_event}.",
                confidence=0.9,
                entity_type=entity_type if entity_id else "",
                entity_id=int(entity_id or 0),
                proposed_payload=act.get("params") or {},
                proposed_by_id=actor_id,
            )
            executed_records.append({"proposal_id": prop.pk, "action": atype})
        run_status = AIWorkflowRun.Status.AWAITING_APPROVAL
    else:
        for act in rule.actions:
            atype = act["type"]
            params = act.get("params") or {}
            if atype == "create_task":
                due_days = int(params.get("due_days", 2))
                task = CRMTask.objects.using(tenant_db).create(
                    title=str(params.get("title") or rule.name)[:200],
                    description=str(params.get("description") or ""),
                    priority=params.get("priority", CRMTask.Priority.MEDIUM),
                    due_at=timezone.now() + timedelta(days=max(0, due_days)),
                    owner_id=actor_id,
                    assigned_to_id=actor_id,
                    **link_kwargs,
                )
                executed_records.append({"type": atype, "task_id": task.pk})
            elif atype == "add_note":
                note = CRMNote.objects.using(tenant_db).create(
                    content=str(params.get("content") or rule.description or rule.name),
                    author_id=actor_id,
                    **link_kwargs,
                )
                executed_records.append({"type": atype, "note_id": note.pk})
            elif atype == "update_lead_score" and entity_type == "lead" and entity_id:
                lead = Lead.objects.using(tenant_db).filter(pk=int(entity_id)).first()
                if lead:
                    new_score = max(0, min(100, int(params.get("score", lead.score))))
                    lead.score = new_score
                    lead.save(using=tenant_db, update_fields=["score", "updated_at"])
                    executed_records.append({"type": atype, "lead_id": lead.pk, "score": new_score})
            elif atype == "emit_notification":
                emit_outbox_event(
                    event_name="crm_ai.workflow.notification",
                    payload={
                        "rule_id": rule.pk,
                        "message": params.get("message", rule.name),
                        **payload,
                    },
                    tenant=tenant,
                )
                executed_records.append({"type": atype, "notified": True})
            elif atype == "create_agent_proposal":
                prop = AgentActionProposal.objects.using(tenant_db).create(
                    action_type=AgentActionProposal.ActionType.CREATE_TASK,
                    title=str(params.get("title") or rule.name)[:200],
                    rationale=rule.description or rule.name,
                    entity_type=entity_type or "lead",
                    entity_id=int(entity_id or 0),
                    proposed_payload=params,
                    proposed_by_id=actor_id,
                )
                executed_records.append({"type": atype, "proposal_id": prop.pk})
        run_status = AIWorkflowRun.Status.SUCCESS

    now = timezone.now()
    rule.last_run_at = now
    rule.run_count = rule.run_count + 1
    rule.save(using=tenant_db, update_fields=["last_run_at", "run_count", "updated_at"])

    run = AIWorkflowRun.objects.using(tenant_db).create(
        rule=rule,
        trigger_event=rule.trigger_event,
        trigger_payload=payload,
        status=run_status,
        actions_executed=executed_records,
        finished_at=now,
    )
    log_audit_event(
        tenant=tenant,
        action="crm_ai.workflow.executed",
        resource_type="AIWorkflowRule",
        resource_id=rule.pk,
        actor=actor,
        metadata={"status": run_status, "run_id": run.pk},
    )
    return run


def trigger_workflows_for_event(
    tenant,
    trigger_event: str,
    payload: dict[str, Any],
    *,
    actor=None,
    dedupe: bool = True,
    dedupe_window_minutes: int | None = None,
) -> list[AIWorkflowRun]:
    """Evaluate and run all active workflow rules listening to trigger_event."""
    tenant_db = tenant.database_alias
    rules = list(
        AIWorkflowRule.objects.using(tenant_db).filter(
            trigger_event=trigger_event,
            is_active=True,
        )
    )
    return [
        execute_workflow_rule(
            tenant,
            rule,
            payload,
            actor=actor,
            dedupe=dedupe,
            dedupe_window_minutes=dedupe_window_minutes,
        )
        for rule in rules
    ]
