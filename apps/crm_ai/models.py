from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models


class AISetting(models.Model):
    """Per-tenant AI governance, model selection, budget caps, and safety settings."""

    ai_enabled = models.BooleanField(default=True)
    default_model = models.CharField(max_length=80, default="gemini-3.5-flash-lite")
    reasoning_model = models.CharField(max_length=80, default="gemini-3.5-flash")
    embedding_model = models.CharField(max_length=80, default="gemini-embedding-001")
    monthly_token_budget = models.PositiveBigIntegerField(null=True, blank=True)
    monthly_cost_limit_usd = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    redact_pii_before_llm = models.BooleanField(default=False)
    require_approval_for_agent_actions = models.BooleanField(default=True)
    updated_by_id = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        state = "Enabled" if self.ai_enabled else "Disabled"
        return f"AI Settings ({state} · {self.default_model})"


class AIExecutionLog(models.Model):
    """Audit and cost/token telemetry record for every AI invocation in a tenant DB."""

    class Feature(models.TextChoices):
        CHAT = "chat", "Chat Copilot"
        HEALTH = "health", "Relationship Health"
        MEMORY = "memory", "Customer Memory"
        EMBEDDING = "embedding", "Vector Embedding"
        AGENT = "agent", "AI Sales Agent"
        MEETING = "meeting", "Meeting Intelligence"
        AUTOPSY = "autopsy", "Deal Autopsy"
        WORKFLOW = "workflow", "Workflow Builder"
        INFRA = "infra", "Infrastructure Probe"

    class Status(models.TextChoices):
        PENDING = "pending", "In Progress"
        SUCCESS = "success", "Success"
        FALLBACK = "fallback", "Mock/Fallback"
        ERROR = "error", "Error"
        BLOCKED_BUDGET = "blocked_budget", "Blocked by Budget/Quota"

    feature = models.CharField(max_length=32, choices=Feature.choices, db_index=True)
    model_name = models.CharField(max_length=80, db_index=True)
    provider_mode = models.CharField(max_length=16, default="mock")
    actor_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    entity_type = models.CharField(max_length=32, blank=True)
    entity_id = models.BigIntegerField(null=True, blank=True)
    prompt_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    total_tokens = models.PositiveIntegerField(default=0)
    estimated_cost_usd = models.DecimalField(
        max_digits=12,
        decimal_places=6,
        default=Decimal("0.000000"),
    )
    latency_ms = models.PositiveIntegerField(default=0)
    status = models.CharField(
        max_length=24,
        choices=Status.choices,
        default=Status.SUCCESS,
        db_index=True,
    )
    error_message = models.TextField(blank=True)
    request_id = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["feature", "-created_at"], name="crm_ai_log_feat_idx"),
            models.Index(fields=["status", "-created_at"], name="crm_ai_log_stat_idx"),
        ]

    def __str__(self) -> str:
        return f"[{self.feature}] {self.model_name} ({self.total_tokens} tok · {self.status})"


class CustomerHealthScore(models.Model):
    """AI-assisted relationship health, engagement, and churn/slippage risk score."""

    class EntityType(models.TextChoices):
        CONTACT = "contact", "Contact"
        COMPANY = "company", "Company"
        DEAL = "deal", "Deal"

    class RiskLevel(models.TextChoices):
        HEALTHY = "healthy", "Healthy"
        WATCH = "watch", "Watch"
        AT_RISK = "at_risk", "At Risk"
        CRITICAL = "critical", "Critical"

    entity_type = models.CharField(max_length=16, choices=EntityType.choices, db_index=True)
    entity_id = models.BigIntegerField(db_index=True)
    entity_label = models.CharField(max_length=220, blank=True)
    company = models.ForeignKey(
        "crm.Company",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="ai_health_scores",
    )
    contact = models.ForeignKey(
        "contacts.Contact",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="ai_health_scores",
    )
    deal = models.ForeignKey(
        "crm.Deal",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="ai_health_scores",
    )
    score = models.PositiveSmallIntegerField(default=50)
    risk_level = models.CharField(
        max_length=16,
        choices=RiskLevel.choices,
        default=RiskLevel.WATCH,
        db_index=True,
    )
    engagement_score = models.PositiveSmallIntegerField(default=50)
    momentum_score = models.PositiveSmallIntegerField(default=50)
    responsiveness_score = models.PositiveSmallIntegerField(default=50)
    signals = models.JSONField(default=dict, blank=True)
    risk_factors = models.JSONField(default=list, blank=True)
    recommended_actions = models.JSONField(default=list, blank=True)
    ai_summary = models.TextField(blank=True)
    computed_at = models.DateTimeField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["score", "-computed_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["entity_type", "entity_id"],
                name="crm_ai_unique_health_entity",
            ),
        ]
        indexes = [
            models.Index(fields=["risk_level", "score"], name="crm_ai_health_risk_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.entity_type}:{self.entity_id} ({self.score}/100 · {self.risk_level})"


class HealthScoreSnapshot(models.Model):
    """Historical health score checkpoint for trend analysis."""

    health_score = models.ForeignKey(
        CustomerHealthScore,
        on_delete=models.CASCADE,
        related_name="snapshots",
    )
    score = models.PositiveSmallIntegerField()
    risk_level = models.CharField(max_length=16, choices=CustomerHealthScore.RiskLevel.choices)
    recorded_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-recorded_at", "-id"]


class CustomerMemoryEntry(models.Model):
    """Tenant-isolated semantic memory chunk with JSONField embedding vector."""

    class EntityType(models.TextChoices):
        CONTACT = "contact", "Contact"
        COMPANY = "company", "Company"
        LEAD = "lead", "Lead"
        DEAL = "deal", "Deal"

    class SourceType(models.TextChoices):
        NOTE = "note", "Note"
        ACTIVITY = "activity", "Activity"
        CHAT = "chat", "Chat Summary"
        MEETING = "meeting", "Meeting Intelligence"
        DEAL_EVENT = "deal_event", "Deal Event"
        MANUAL = "manual", "Manual Memory"

    entity_type = models.CharField(max_length=16, choices=EntityType.choices, db_index=True)
    entity_id = models.BigIntegerField(db_index=True)
    company = models.ForeignKey(
        "crm.Company",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="ai_memories",
    )
    contact = models.ForeignKey(
        "contacts.Contact",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="ai_memories",
    )
    lead = models.ForeignKey(
        "crm.Lead",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="ai_memories",
    )
    deal = models.ForeignKey(
        "crm.Deal",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="ai_memories",
    )
    source_type = models.CharField(max_length=20, choices=SourceType.choices, db_index=True)
    source_id = models.BigIntegerField(null=True, blank=True)
    content_hash = models.CharField(max_length=64, db_index=True)
    title = models.CharField(max_length=200)
    content = models.TextField()
    summary = models.TextField(blank=True)
    embedding = models.JSONField(default=list, blank=True)
    embedding_dim = models.PositiveSmallIntegerField(default=0)
    embedding_model = models.CharField(max_length=80, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_by_id = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["entity_type", "entity_id"], name="crm_ai_mem_entity_idx"),
            models.Index(fields=["source_type", "source_id"], name="crm_ai_mem_source_idx"),
        ]

    def __str__(self) -> str:
        return f"[{self.entity_type}:{self.entity_id}] {self.title[:50]}"


class ConversationSummary(models.Model):
    """Compacted conversational memory per user and optional CRM entity."""

    user_id = models.BigIntegerField(db_index=True)
    entity_type = models.CharField(max_length=16, blank=True, db_index=True)
    entity_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    summary_text = models.TextField()
    key_facts = models.JSONField(default=list, blank=True)
    message_count = models.PositiveIntegerField(default=0)
    last_message_id = models.BigIntegerField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-id"]


class LeadPriorityInsight(models.Model):
    """AI lead prioritization, conversion likelihood, and recommended follow-up."""

    class Tier(models.TextChoices):
        HOT = "hot", "Hot"
        WARM = "warm", "Warm"
        COLD = "cold", "Cold"

    lead = models.OneToOneField(
        "crm.Lead",
        on_delete=models.CASCADE,
        related_name="ai_insight",
    )
    ai_priority_score = models.PositiveSmallIntegerField(default=50, db_index=True)
    priority_tier = models.CharField(
        max_length=16,
        choices=Tier.choices,
        default=Tier.WARM,
        db_index=True,
    )
    conversion_likelihood = models.PositiveSmallIntegerField(default=50)
    rationale = models.TextField(blank=True)
    next_best_action = models.CharField(max_length=255, blank=True)
    suggested_followup_draft = models.TextField(blank=True)
    computed_at = models.DateTimeField()

    class Meta:
        ordering = ["-ai_priority_score", "-computed_at"]

    def __str__(self) -> str:
        return f"Lead #{self.lead_id} ({self.priority_tier} · {self.ai_priority_score})"


class AgentActionProposal(models.Model):
    """Human-in-the-loop AI Sales Agent action queue requiring explicit approval."""

    class ActionType(models.TextChoices):
        CREATE_TASK = "create_task", "Create Follow-Up Task"
        LOG_ACTIVITY = "log_activity", "Log Activity"
        ADD_NOTE = "add_note", "Add CRM Note"
        UPDATE_LEAD_STATUS = "update_lead_status", "Update Lead Status"
        MOVE_DEAL_STAGE = "move_deal_stage", "Move Deal Stage"
        CONVERT_LEAD = "convert_lead", "Convert Lead"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending Approval"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        EXECUTED = "executed", "Executed"
        FAILED = "failed", "Execution Failed"

    action_type = models.CharField(max_length=32, choices=ActionType.choices, db_index=True)
    title = models.CharField(max_length=200)
    rationale = models.TextField(blank=True)
    confidence = models.FloatField(default=0.85)
    entity_type = models.CharField(max_length=16, db_index=True)
    entity_id = models.BigIntegerField(db_index=True)
    proposed_payload = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    proposed_by_id = models.BigIntegerField(db_index=True)
    reviewed_by_id = models.BigIntegerField(null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    executed_at = models.DateTimeField(null=True, blank=True)
    execution_result = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["status", "-created_at"], name="crm_ai_prop_stat_idx"),
            models.Index(fields=["entity_type", "entity_id"], name="crm_ai_prop_ent_idx"),
        ]

    def __str__(self) -> str:
        return f"[{self.status}] {self.action_type}: {self.title}"


class MeetingIntelligence(models.Model):
    """Structured AI summary, sentiment, objections, and action items from meetings."""

    class Sentiment(models.TextChoices):
        POSITIVE = "positive", "Positive"
        NEUTRAL = "neutral", "Neutral"
        MIXED = "mixed", "Mixed"
        NEGATIVE = "negative", "Negative"

    activity = models.OneToOneField(
        "crm.Activity",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ai_intelligence",
    )
    company = models.ForeignKey(
        "crm.Company",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ai_meetings",
    )
    contact = models.ForeignKey(
        "contacts.Contact",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ai_meetings",
    )
    deal = models.ForeignKey(
        "crm.Deal",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ai_meetings",
    )
    lead = models.ForeignKey(
        "crm.Lead",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ai_meetings",
    )
    title = models.CharField(max_length=200)
    raw_transcript = models.TextField()
    executive_summary = models.TextField()
    sentiment = models.CharField(
        max_length=16,
        choices=Sentiment.choices,
        default=Sentiment.NEUTRAL,
    )
    key_points = models.JSONField(default=list, blank=True)
    objections = models.JSONField(default=list, blank=True)
    buying_signals = models.JSONField(default=list, blank=True)
    action_items = models.JSONField(default=list, blank=True)
    created_task_ids = models.JSONField(default=list, blank=True)
    created_by_id = models.BigIntegerField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Meeting: {self.title} ({self.sentiment})"


class DealAutopsy(models.Model):
    """Post-close AI root-cause analysis for Won and Lost deals."""

    class Outcome(models.TextChoices):
        WON = "won", "Won"
        LOST = "lost", "Lost"

    deal = models.OneToOneField(
        "crm.Deal",
        on_delete=models.CASCADE,
        related_name="ai_autopsy",
    )
    outcome = models.CharField(max_length=8, choices=Outcome.choices, db_index=True)
    primary_cause = models.CharField(max_length=160)
    root_causes = models.JSONField(default=list, blank=True)
    competitors_mentioned = models.JSONField(default=list, blank=True)
    stage_velocity_summary = models.JSONField(default=dict, blank=True)
    lessons_learned = models.TextField()
    playbook_recommendations = models.JSONField(default=list, blank=True)
    generated_by_id = models.BigIntegerField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-id"]

    def __str__(self) -> str:
        return f"Autopsy ({self.outcome}): {self.deal.title}"


class AIWorkflowRule(models.Model):
    """Natural-language compiled declarative CRM automation rule."""

    name = models.CharField(max_length=160)
    description = models.TextField(blank=True)
    natural_language_prompt = models.TextField()
    trigger_event = models.CharField(max_length=64, db_index=True)
    conditions = models.JSONField(default=list, blank=True)
    actions = models.JSONField(default=list, blank=True)
    requires_approval = models.BooleanField(default=True)
    is_active = models.BooleanField(default=False, db_index=True)
    created_by_id = models.BigIntegerField(db_index=True)
    last_run_at = models.DateTimeField(null=True, blank=True)
    run_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-id"]

    def __str__(self) -> str:
        state = "Active" if self.is_active else "Draft"
        return f"[{state}] {self.name} ({self.trigger_event})"


class AIWorkflowRun(models.Model):
    """Execution audit record for an AIWorkflowRule trigger."""

    class Status(models.TextChoices):
        SUCCESS = "success", "Success"
        SKIPPED = "skipped", "Conditions Not Met"
        AWAITING_APPROVAL = "awaiting_approval", "Awaiting Approval"
        FAILED = "failed", "Failed"

    rule = models.ForeignKey(
        AIWorkflowRule,
        on_delete=models.CASCADE,
        related_name="runs",
    )
    trigger_event = models.CharField(max_length=64)
    trigger_payload = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=24, choices=Status.choices, db_index=True)
    actions_executed = models.JSONField(default=list, blank=True)
    error_message = models.TextField(blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-started_at", "-id"]
