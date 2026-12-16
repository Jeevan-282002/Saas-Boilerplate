from rest_framework import serializers

from apps.crm.serializers import CentralUserResolverMixin
from apps.crm_ai.models import (
    AgentActionProposal,
    AIExecutionLog,
    AISetting,
    AIWorkflowRule,
    AIWorkflowRun,
    ConversationSummary,
    CustomerHealthScore,
    CustomerMemoryEntry,
    DealAutopsy,
    HealthScoreSnapshot,
    LeadPriorityInsight,
    MeetingIntelligence,
)
from apps.crm_ai.workflows import validate_workflow_spec


class AISettingSerializer(CentralUserResolverMixin, serializers.ModelSerializer):
    user_id_fields = ("updated_by_id",)
    updated_by_detail = serializers.SerializerMethodField()

    class Meta:
        model = AISetting
        fields = [
            "id",
            "ai_enabled",
            "default_model",
            "reasoning_model",
            "embedding_model",
            "monthly_token_budget",
            "monthly_cost_limit_usd",
            "redact_pii_before_llm",
            "require_approval_for_agent_actions",
            "updated_by_id",
            "updated_by_detail",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "updated_by_id", "updated_by_detail", "created_at", "updated_at"]

    def get_updated_by_detail(self, obj):
        return self.get_user_summary(obj.updated_by_id)


class AIExecutionLogSerializer(CentralUserResolverMixin, serializers.ModelSerializer):
    user_id_fields = ("actor_id",)
    actor_detail = serializers.SerializerMethodField()

    class Meta:
        model = AIExecutionLog
        fields = [
            "id",
            "feature",
            "model_name",
            "provider_mode",
            "actor_id",
            "actor_detail",
            "entity_type",
            "entity_id",
            "prompt_tokens",
            "output_tokens",
            "total_tokens",
            "estimated_cost_usd",
            "latency_ms",
            "status",
            "error_message",
            "request_id",
            "created_at",
        ]
        read_only_fields = fields

    def get_actor_detail(self, obj):
        return self.get_user_summary(obj.actor_id)


class AIProbeInputSerializer(serializers.Serializer):
    prompt = serializers.CharField(max_length=1000)
    use_reasoning = serializers.BooleanField(default=False)


class HealthScoreSnapshotSerializer(serializers.ModelSerializer):
    class Meta:
        model = HealthScoreSnapshot
        fields = ["id", "score", "risk_level", "recorded_at"]
        read_only_fields = fields


class CustomerHealthScoreSerializer(serializers.ModelSerializer):
    recent_snapshots = serializers.SerializerMethodField()

    class Meta:
        model = CustomerHealthScore
        fields = [
            "id",
            "entity_type",
            "entity_id",
            "entity_label",
            "company",
            "contact",
            "deal",
            "score",
            "risk_level",
            "engagement_score",
            "momentum_score",
            "responsiveness_score",
            "signals",
            "risk_factors",
            "recommended_actions",
            "ai_summary",
            "computed_at",
            "updated_at",
            "recent_snapshots",
        ]
        read_only_fields = fields

    def get_recent_snapshots(self, obj):
        snaps = list(obj.snapshots.all()[:10])
        return HealthScoreSnapshotSerializer(snaps, many=True).data


class HealthRecomputeInputSerializer(serializers.Serializer):
    entity_type = serializers.ChoiceField(
        choices=CustomerHealthScore.EntityType.choices,
        required=False,
    )
    entity_id = serializers.IntegerField(required=False, min_value=1)
    use_llm = serializers.BooleanField(default=True)

    def validate(self, attrs):
        has_type = "entity_type" in attrs
        has_id = "entity_id" in attrs
        if has_type != has_id:
            raise serializers.ValidationError(
                "Provide both entity_type and entity_id, or omit both to recompute all."
            )
        return attrs


class CustomerMemoryEntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = CustomerMemoryEntry
        fields = [
            "id",
            "entity_type",
            "entity_id",
            "source_type",
            "source_id",
            "title",
            "content",
            "summary",
            "embedding_dim",
            "embedding_model",
            "metadata",
            "created_by_id",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class MemoryIndexInputSerializer(serializers.Serializer):
    entity_type = serializers.ChoiceField(choices=CustomerMemoryEntry.EntityType.choices)
    entity_id = serializers.IntegerField(min_value=1)
    sync_entity = serializers.BooleanField(default=False)
    title = serializers.CharField(max_length=200, required=False, allow_blank=True)
    content = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        if not attrs.get("sync_entity") and not (attrs.get("content") or "").strip():
            raise serializers.ValidationError(
                {"content": "Provide content or set sync_entity=true."}
            )
        return attrs


class MemorySearchInputSerializer(serializers.Serializer):
    query = serializers.CharField(max_length=1000)
    entity_type = serializers.ChoiceField(
        choices=CustomerMemoryEntry.EntityType.choices, required=False
    )
    entity_id = serializers.IntegerField(min_value=1, required=False)
    top_k = serializers.IntegerField(min_value=1, max_value=20, default=5)


class ConversationSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = ConversationSummary
        fields = [
            "id",
            "user_id",
            "entity_type",
            "entity_id",
            "summary_text",
            "key_facts",
            "message_count",
            "last_message_id",
            "updated_at",
        ]
        read_only_fields = fields


class SummarizeChatInputSerializer(serializers.Serializer):
    entity_type = serializers.ChoiceField(
        choices=CustomerMemoryEntry.EntityType.choices, required=False
    )
    entity_id = serializers.IntegerField(min_value=1, required=False)


class LeadPriorityInsightSerializer(serializers.ModelSerializer):
    lead_name = serializers.SerializerMethodField()
    lead_status = serializers.CharField(source="lead.status", read_only=True)
    lead_company = serializers.CharField(source="lead.company_name", read_only=True)
    estimated_value = serializers.DecimalField(
        source="lead.estimated_value", max_digits=14, decimal_places=2, read_only=True
    )

    class Meta:
        model = LeadPriorityInsight
        fields = [
            "id",
            "lead",
            "lead_name",
            "lead_status",
            "lead_company",
            "estimated_value",
            "ai_priority_score",
            "priority_tier",
            "conversion_likelihood",
            "rationale",
            "next_best_action",
            "suggested_followup_draft",
            "computed_at",
        ]
        read_only_fields = fields

    def get_lead_name(self, obj):
        return str(obj.lead)


class AgentActionProposalSerializer(CentralUserResolverMixin, serializers.ModelSerializer):
    user_id_fields = ("proposed_by_id", "reviewed_by_id")
    proposed_by_detail = serializers.SerializerMethodField()
    reviewed_by_detail = serializers.SerializerMethodField()

    class Meta:
        model = AgentActionProposal
        fields = [
            "id",
            "action_type",
            "title",
            "rationale",
            "confidence",
            "entity_type",
            "entity_id",
            "proposed_payload",
            "status",
            "proposed_by_id",
            "proposed_by_detail",
            "reviewed_by_id",
            "reviewed_by_detail",
            "reviewed_at",
            "executed_at",
            "execution_result",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_proposed_by_detail(self, obj):
        return self.get_user_summary(obj.proposed_by_id)

    def get_reviewed_by_detail(self, obj):
        return self.get_user_summary(obj.reviewed_by_id)


class PrioritizeLeadsInputSerializer(serializers.Serializer):
    limit = serializers.IntegerField(min_value=1, max_value=100, default=25)
    create_proposals = serializers.BooleanField(default=True)


class DraftFollowupInputSerializer(serializers.Serializer):
    entity_type = serializers.ChoiceField(choices=["lead", "contact", "deal"])
    entity_id = serializers.IntegerField(min_value=1)
    channel = serializers.ChoiceField(choices=["email", "call", "linkedin"], default="email")
    tone = serializers.ChoiceField(
        choices=["consultative", "executive", "friendly", "urgent"],
        default="consultative",
    )
    stage_proposal = serializers.BooleanField(default=True)


class ProposalRejectInputSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class MeetingIntelligenceSerializer(serializers.ModelSerializer):
    class Meta:
        model = MeetingIntelligence
        fields = [
            "id",
            "activity",
            "company",
            "contact",
            "deal",
            "lead",
            "title",
            "raw_transcript",
            "executive_summary",
            "sentiment",
            "key_points",
            "objections",
            "buying_signals",
            "action_items",
            "created_task_ids",
            "created_by_id",
            "created_at",
        ]
        read_only_fields = fields


class MeetingAnalyzeInputSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=200)
    transcript = serializers.CharField()
    activity_id = serializers.IntegerField(min_value=1, required=False)
    company_id = serializers.IntegerField(min_value=1, required=False)
    contact_id = serializers.IntegerField(min_value=1, required=False)
    deal_id = serializers.IntegerField(min_value=1, required=False)
    lead_id = serializers.IntegerField(min_value=1, required=False)
    auto_create_tasks = serializers.BooleanField(default=False)


class DealAutopsySerializer(serializers.ModelSerializer):
    deal_title = serializers.CharField(source="deal.title", read_only=True)
    deal_amount = serializers.DecimalField(
        source="deal.amount", max_digits=14, decimal_places=2, read_only=True
    )

    class Meta:
        model = DealAutopsy
        fields = [
            "id",
            "deal",
            "deal_title",
            "deal_amount",
            "outcome",
            "primary_cause",
            "root_causes",
            "competitors_mentioned",
            "stage_velocity_summary",
            "lessons_learned",
            "playbook_recommendations",
            "generated_by_id",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class AIWorkflowRuleSerializer(CentralUserResolverMixin, serializers.ModelSerializer):
    user_id_fields = ("created_by_id",)
    created_by_detail = serializers.SerializerMethodField()

    class Meta:
        model = AIWorkflowRule
        fields = [
            "id",
            "name",
            "description",
            "natural_language_prompt",
            "trigger_event",
            "conditions",
            "actions",
            "requires_approval",
            "is_active",
            "created_by_id",
            "created_by_detail",
            "last_run_at",
            "run_count",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "created_by_id",
            "created_by_detail",
            "last_run_at",
            "run_count",
            "created_at",
            "updated_at",
        ]

    def get_created_by_detail(self, obj):
        return self.get_user_summary(obj.created_by_id)

    def validate(self, attrs):
        spec = {
            "trigger_event": attrs.get(
                "trigger_event", getattr(self.instance, "trigger_event", None)
            ),
            "conditions": attrs.get("conditions", getattr(self.instance, "conditions", [])),
            "actions": attrs.get("actions", getattr(self.instance, "actions", [])),
        }
        validate_workflow_spec(spec)
        return attrs


class AIWorkflowRunSerializer(serializers.ModelSerializer):
    class Meta:
        model = AIWorkflowRun
        fields = [
            "id",
            "rule",
            "trigger_event",
            "trigger_payload",
            "status",
            "actions_executed",
            "error_message",
            "started_at",
            "finished_at",
        ]
        read_only_fields = fields


class WorkflowCompileInputSerializer(serializers.Serializer):
    instruction = serializers.CharField(max_length=1500)
    save = serializers.BooleanField(default=False)
    is_active = serializers.BooleanField(default=False)


class WorkflowRunInputSerializer(serializers.Serializer):
    payload = serializers.DictField(default=dict)
