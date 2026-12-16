from django.db.models import Avg, Q
from drf_spectacular.utils import extend_schema
from pydantic import BaseModel, Field
from rest_framework import generics, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.crm_ai.agent import (
    approve_and_execute_proposal,
    draft_followup_message,
    prioritize_leads,
    reject_proposal,
)
from apps.crm_ai.gateway import GeminiGateway, get_target_embedding_dim
from apps.crm_ai.intelligence import recompute_all_health_scores, recompute_health_score
from apps.crm_ai.meetings import (
    analyze_meeting_transcript,
    create_tasks_from_meeting,
    generate_deal_autopsy,
    get_autopsy_insights,
)
from apps.crm_ai.memory import (
    check_pgvector_support,
    get_entity_memory_context,
    index_memory_entry,
    semantic_search_memory,
    summarize_user_chat_history,
    sync_entity_memory,
)
from apps.crm_ai.models import (
    AgentActionProposal,
    AIExecutionLog,
    AIWorkflowRule,
    AIWorkflowRun,
    ConversationSummary,
    CustomerHealthScore,
    CustomerMemoryEntry,
    DealAutopsy,
    LeadPriorityInsight,
    MeetingIntelligence,
)
from apps.crm_ai.security import (
    CRMAIAdminPermission,
    CRMAIPermission,
    CRMAIReadOrChatPermission,
    wrap_untrusted_data,
)
from apps.crm_ai.serializers import (
    AgentActionProposalSerializer,
    AIExecutionLogSerializer,
    AIProbeInputSerializer,
    AISettingSerializer,
    AIWorkflowRuleSerializer,
    AIWorkflowRunSerializer,
    ConversationSummarySerializer,
    CustomerHealthScoreSerializer,
    CustomerMemoryEntrySerializer,
    DealAutopsySerializer,
    DraftFollowupInputSerializer,
    HealthRecomputeInputSerializer,
    LeadPriorityInsightSerializer,
    MeetingAnalyzeInputSerializer,
    MeetingIntelligenceSerializer,
    MemoryIndexInputSerializer,
    MemorySearchInputSerializer,
    PrioritizeLeadsInputSerializer,
    ProposalRejectInputSerializer,
    SummarizeChatInputSerializer,
    WorkflowCompileInputSerializer,
    WorkflowRunInputSerializer,
)
from apps.crm_ai.tracking import (
    ensure_ai_settings,
    get_effective_provider_mode,
    get_monthly_ai_usage,
)
from apps.crm_ai.workflows import (
    compile_natural_language_workflow,
    execute_workflow_rule,
)
from apps.tenants.audit import log_audit_event
from apps.tenants.models import Membership


class _ProbeOutputSchema(BaseModel):
    summary: str = Field(..., min_length=1)
    keywords: list[str] = Field(default_factory=list)


class AISettingView(APIView):
    """Retrieve or update per-tenant AI configuration, budgets, and safety policies."""

    permission_classes = [CRMAIAdminPermission]

    @extend_schema(responses=AISettingSerializer)
    def get(self, request):
        obj = ensure_ai_settings(request.tenant_db)
        return Response(AISettingSerializer(obj).data)

    @extend_schema(request=AISettingSerializer, responses=AISettingSerializer)
    def patch(self, request):
        obj = ensure_ai_settings(request.tenant_db)
        ser = AISettingSerializer(obj, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        updated = ser.save(updated_by_id=request.user.pk)
        log_audit_event(
            tenant=request.tenant,
            action="crm_ai.settings.updated",
            resource_type="AISetting",
            resource_id=updated.pk,
            actor=request.user,
            metadata={"ai_enabled": updated.ai_enabled, "default_model": updated.default_model},
            request=request,
        )
        return Response(AISettingSerializer(updated).data)


class AIUsageView(APIView):
    """Monthly AI token consumption, cost tracking, and plan quota status."""

    permission_classes = [CRMAIPermission]

    def get(self, request):
        return Response(get_monthly_ai_usage(request.tenant, request.tenant_db))


class AIExecutionLogListView(generics.ListAPIView):
    """Paginated tenant-isolated AI execution and cost audit logs (non-Viewer)."""

    permission_classes = [CRMAIPermission]
    serializer_class = AIExecutionLogSerializer
    filterset_fields = ["feature", "status", "provider_mode", "model_name"]
    ordering_fields = ["created_at", "total_tokens", "estimated_cost_usd", "latency_ms"]

    def get_queryset(self):
        if self.request.membership.role == Membership.Role.VIEWER:
            raise PermissionDenied("Viewers cannot access AI execution audit logs.")
        return AIExecutionLog.objects.using(self.request.tenant_db).all()


class AIProbeView(APIView):
    """Structured-output diagnostic endpoint verifying Gemini gateway & tracking."""

    permission_classes = [CRMAIPermission]

    @extend_schema(request=AIProbeInputSerializer)
    def post(self, request):
        ser = AIProbeInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        ai_cfg = ensure_ai_settings(request.tenant_db)
        prompt = ser.validated_data["prompt"]
        gateway = GeminiGateway(request.tenant, user=request.user)
        result = gateway.generate_structured(
            feature=AIExecutionLog.Feature.INFRA,
            system_prompt="Summarize the user prompt and extract up to 3 keywords as JSON.",
            user_prompt=wrap_untrusted_data(prompt, redact=ai_cfg.redact_pii_before_llm),
            response_schema=_ProbeOutputSchema,
            use_reasoning_model=ser.validated_data["use_reasoning"],
            mock_builder=lambda: {
                "summary": f"Structured analysis: {prompt[:160]}",
                "keywords": [w.strip(".,!?").lower() for w in prompt.split()[:3] if w.strip()],
            },
        )
        return Response(
            {
                "output": result.data,
                "model_name": result.model_name,
                "provider_mode": result.provider_mode,
                "prompt_tokens": result.prompt_tokens,
                "output_tokens": result.output_tokens,
                "latency_ms": result.latency_ms,
                "log_id": result.log_id,
            },
            status=status.HTTP_200_OK,
        )


class HealthScoreListView(generics.ListAPIView):
    """List tenant customer relationship health scores with risk filtering."""

    permission_classes = [CRMAIPermission]
    serializer_class = CustomerHealthScoreSerializer
    filterset_fields = ["entity_type", "risk_level"]
    ordering_fields = ["score", "computed_at"]

    def get_queryset(self):
        return (
            CustomerHealthScore.objects.using(self.request.tenant_db)
            .prefetch_related("snapshots")
            .all()
        )


class HealthScoreDetailView(generics.RetrieveAPIView):
    """Retrieve a single customer health score with trend snapshots."""

    permission_classes = [CRMAIPermission]
    serializer_class = CustomerHealthScoreSerializer

    def get_queryset(self):
        return (
            CustomerHealthScore.objects.using(self.request.tenant_db)
            .prefetch_related("snapshots")
            .all()
        )


class HealthScoreRecomputeView(APIView):
    """Recompute relationship health scores for one record or across active CRM records."""

    permission_classes = [CRMAIPermission]

    @extend_schema(request=HealthRecomputeInputSerializer)
    def post(self, request):
        ser = HealthRecomputeInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        etype = ser.validated_data.get("entity_type")
        eid = ser.validated_data.get("entity_id")
        use_llm = ser.validated_data.get("use_llm", True)
        if etype and eid:
            obj = recompute_health_score(
                request.tenant, etype, eid, user=request.user, use_llm=use_llm
            )
            return Response(CustomerHealthScoreSerializer(obj).data, status=status.HTTP_200_OK)
        objs = recompute_all_health_scores(request.tenant, user=request.user, use_llm=use_llm)
        return Response(
            {
                "recomputed": len(objs),
                "results": CustomerHealthScoreSerializer(objs, many=True).data,
            },
            status=status.HTTP_200_OK,
        )


class RiskDetectionListView(generics.ListAPIView):
    """List at-risk and critical relationships sorted by lowest health score."""

    permission_classes = [CRMAIPermission]
    serializer_class = CustomerHealthScoreSerializer

    def get_queryset(self):
        return (
            CustomerHealthScore.objects.using(self.request.tenant_db)
            .filter(
                risk_level__in=[
                    CustomerHealthScore.RiskLevel.AT_RISK,
                    CustomerHealthScore.RiskLevel.CRITICAL,
                ]
            )
            .prefetch_related("snapshots")
            .order_by("score", "-computed_at")
        )


class MemoryIndexView(APIView):
    """Index a manual customer memory or sync an entity's notes and activities."""

    permission_classes = [CRMAIPermission]

    @extend_schema(request=MemoryIndexInputSerializer)
    def post(self, request):
        ser = MemoryIndexInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        etype = ser.validated_data["entity_type"]
        eid = ser.validated_data["entity_id"]
        if ser.validated_data.get("sync_entity"):
            entries = sync_entity_memory(request.tenant, etype, eid, user=request.user)
            return Response(
                {
                    "indexed": len(entries),
                    "entries": CustomerMemoryEntrySerializer(entries, many=True).data,
                },
                status=status.HTTP_200_OK,
            )
        entry = index_memory_entry(
            request.tenant,
            entity_type=etype,
            entity_id=eid,
            source_type=CustomerMemoryEntry.SourceType.MANUAL,
            title=ser.validated_data.get("title") or "Manual Memory",
            content=ser.validated_data["content"],
            user=request.user,
        )
        return Response(CustomerMemoryEntrySerializer(entry).data, status=status.HTTP_201_CREATED)


class MemorySearchView(APIView):
    """Semantic vector search across tenant-isolated customer memories."""

    permission_classes = [CRMAIReadOrChatPermission]

    @extend_schema(request=MemorySearchInputSerializer)
    def post(self, request):
        ser = MemorySearchInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        results = semantic_search_memory(
            request.tenant,
            ser.validated_data["query"],
            entity_type=ser.validated_data.get("entity_type"),
            entity_id=ser.validated_data.get("entity_id"),
            top_k=ser.validated_data.get("top_k", 5),
            user=request.user,
        )
        return Response({"results": results}, status=status.HTTP_200_OK)


class MemoryContextView(APIView):
    """Retrieve unified customer history and contextual AI answer for an entity."""

    permission_classes = [CRMAIReadOrChatPermission]

    def get(self, request):
        etype = request.query_params.get("entity_type", "").strip()
        eid_raw = request.query_params.get("entity_id", "").strip()
        if not etype or not eid_raw.isdigit():
            return Response(
                {"detail": "Provide valid entity_type and numeric entity_id."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        ctx = get_entity_memory_context(
            request.tenant,
            etype,
            int(eid_raw),
            query=request.query_params.get("q", "").strip(),
            user=request.user,
        )
        return Response(ctx, status=status.HTTP_200_OK)


class SummarizeChatView(APIView):
    """Summarize the authenticated user's CRM copilot thread into persistent memory."""

    permission_classes = [CRMAIPermission]

    @extend_schema(request=SummarizeChatInputSerializer, responses=ConversationSummarySerializer)
    def post(self, request):
        ser = SummarizeChatInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        summary_obj = summarize_user_chat_history(
            request.tenant,
            request.user,
            entity_type=ser.validated_data.get("entity_type", ""),
            entity_id=ser.validated_data.get("entity_id"),
        )
        return Response(ConversationSummarySerializer(summary_obj).data, status=status.HTTP_200_OK)


class AgentPrioritizeLeadsView(APIView):
    """Run AI Sales Agent lead prioritization and queue approval-gated actions."""

    permission_classes = [CRMAIPermission]

    @extend_schema(request=PrioritizeLeadsInputSerializer)
    def post(self, request):
        ser = PrioritizeLeadsInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        insights = prioritize_leads(
            request.tenant,
            user=request.user,
            limit=ser.validated_data["limit"],
            create_proposals=ser.validated_data["create_proposals"],
        )
        return Response(
            {
                "prioritized": len(insights),
                "results": LeadPriorityInsightSerializer(insights, many=True).data,
            },
            status=status.HTTP_200_OK,
        )


class AgentRecommendationsListView(generics.ListAPIView):
    """List AI-prioritized leads and recommended sales next-best-actions."""

    permission_classes = [CRMAIPermission]
    serializer_class = LeadPriorityInsightSerializer
    filterset_fields = ["priority_tier"]

    def get_queryset(self):
        return (
            LeadPriorityInsight.objects.using(self.request.tenant_db)
            .select_related("lead")
            .all()
        )


class AgentDraftFollowupView(APIView):
    """Generate a tailored follow-up message and optionally stage a proposal."""

    permission_classes = [CRMAIPermission]

    @extend_schema(request=DraftFollowupInputSerializer)
    def post(self, request):
        ser = DraftFollowupInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        res = draft_followup_message(
            request.tenant,
            entity_type=ser.validated_data["entity_type"],
            entity_id=ser.validated_data["entity_id"],
            channel=ser.validated_data["channel"],
            tone=ser.validated_data["tone"],
            stage_proposal=ser.validated_data["stage_proposal"],
            user=request.user,
        )
        return Response(res, status=status.HTTP_200_OK)


class AgentProposalListView(generics.ListAPIView):
    """List pending and historical AI Sales Agent action proposals."""

    permission_classes = [CRMAIPermission]
    serializer_class = AgentActionProposalSerializer
    filterset_fields = ["status", "action_type", "entity_type"]

    def get_queryset(self):
        return AgentActionProposal.objects.using(self.request.tenant_db).all()


class AgentProposalApproveView(APIView):
    """Approve and atomically execute a pending AI Sales Agent action proposal."""

    permission_classes = [CRMAIPermission]

    def post(self, request, pk: int):
        proposal = approve_and_execute_proposal(
            request.tenant,
            pk,
            reviewer=request.user,
            request=request,
        )
        return Response(AgentActionProposalSerializer(proposal).data, status=status.HTTP_200_OK)


class AgentProposalRejectView(APIView):
    """Reject a pending AI Sales Agent action proposal without mutating CRM records."""

    permission_classes = [CRMAIPermission]

    @extend_schema(request=ProposalRejectInputSerializer)
    def post(self, request, pk: int):
        ser = ProposalRejectInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        proposal = reject_proposal(
            request.tenant,
            pk,
            reviewer=request.user,
            reason=ser.validated_data.get("reason", ""),
            request=request,
        )
        return Response(AgentActionProposalSerializer(proposal).data, status=status.HTTP_200_OK)


class MeetingAnalyzeListCreateView(generics.ListCreateAPIView):
    """List analyzed meetings or analyze a new meeting transcript."""

    permission_classes = [CRMAIPermission]
    serializer_class = MeetingIntelligenceSerializer
    filterset_fields = ["sentiment", "deal", "company", "contact"]

    def get_queryset(self):
        return MeetingIntelligence.objects.using(self.request.tenant_db).all()

    @extend_schema(request=MeetingAnalyzeInputSerializer, responses=MeetingIntelligenceSerializer)
    def post(self, request, *args, **kwargs):
        ser = MeetingAnalyzeInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        meeting = analyze_meeting_transcript(
            request.tenant,
            title=ser.validated_data["title"],
            transcript=ser.validated_data["transcript"],
            activity_id=ser.validated_data.get("activity_id"),
            company_id=ser.validated_data.get("company_id"),
            contact_id=ser.validated_data.get("contact_id"),
            deal_id=ser.validated_data.get("deal_id"),
            lead_id=ser.validated_data.get("lead_id"),
            auto_create_tasks=ser.validated_data.get("auto_create_tasks", False),
            user=request.user,
        )
        return Response(MeetingIntelligenceSerializer(meeting).data, status=status.HTTP_201_CREATED)


class MeetingDetailView(generics.RetrieveAPIView):
    """Retrieve a single MeetingIntelligence record."""

    permission_classes = [CRMAIPermission]
    serializer_class = MeetingIntelligenceSerializer

    def get_queryset(self):
        return MeetingIntelligence.objects.using(self.request.tenant_db).all()


class MeetingCreateTasksView(APIView):
    """Create CRMTasks from extracted action items of an analyzed meeting."""

    permission_classes = [CRMAIPermission]

    def post(self, request, pk: int):
        task_ids = create_tasks_from_meeting(request.tenant, pk, user=request.user)
        return Response({"created_task_ids": task_ids}, status=status.HTTP_200_OK)


class DealAutopsyView(APIView):
    """Retrieve or generate a Won/Lost DealAutopsy for a closed Deal."""

    permission_classes = [CRMAIPermission]

    def get(self, request, deal_id: int):
        autopsy = (
            DealAutopsy.objects.using(request.tenant_db)
            .select_related("deal")
            .filter(deal_id=deal_id)
            .first()
        )
        if not autopsy:
            return Response(
                {"detail": "No autopsy generated for this deal yet."},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(DealAutopsySerializer(autopsy).data)

    def post(self, request, deal_id: int):
        autopsy = generate_deal_autopsy(request.tenant, deal_id, user=request.user)
        return Response(DealAutopsySerializer(autopsy).data, status=status.HTTP_200_OK)


class AutopsyInsightsView(APIView):
    """Aggregated organization-wide win/loss autopsy trends and insights."""

    permission_classes = [CRMAIPermission]

    def get(self, request):
        autopsies = (
            DealAutopsy.objects.using(request.tenant_db)
            .select_related("deal")
            .order_by("-updated_at")[:20]
        )
        return Response(
            {
                "summary": get_autopsy_insights(request.tenant_db),
                "recent_autopsies": DealAutopsySerializer(autopsies, many=True).data,
            }
        )


class WorkflowCompileView(APIView):
    """Compile a natural-language instruction into a validated CRM workflow rule."""

    permission_classes = [CRMAIPermission]

    @extend_schema(request=WorkflowCompileInputSerializer)
    def post(self, request):
        ser = WorkflowCompileInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        instruction = ser.validated_data["instruction"]
        compiled = compile_natural_language_workflow(
            request.tenant, instruction, user=request.user
        )
        if not ser.validated_data.get("save"):
            return Response({"compiled": compiled, "saved": False}, status=status.HTTP_200_OK)

        is_active = bool(ser.validated_data.get("is_active", False))
        if (
            is_active
            and not compiled.get("requires_approval", True)
            and request.membership.role not in {Membership.Role.OWNER, Membership.Role.ADMIN}
        ):
            raise PermissionDenied(
                "Only admins or owners can activate autonomous (no-approval) workflows."
            )

        rule = AIWorkflowRule.objects.using(request.tenant_db).create(
            name=compiled["name"][:160],
            description=compiled.get("description", ""),
            natural_language_prompt=instruction,
            trigger_event=compiled["trigger_event"],
            conditions=compiled.get("conditions", []),
            actions=compiled.get("actions", []),
            requires_approval=bool(compiled.get("requires_approval", True)),
            is_active=is_active,
            created_by_id=request.user.pk,
        )
        log_audit_event(
            tenant=request.tenant,
            action="crm_ai.workflow.created",
            resource_type="AIWorkflowRule",
            resource_id=rule.pk,
            actor=request.user,
            metadata={"trigger_event": rule.trigger_event, "is_active": rule.is_active},
            request=request,
        )
        return Response(
            {"compiled": compiled, "saved": True, "rule": AIWorkflowRuleSerializer(rule).data},
            status=status.HTTP_201_CREATED,
        )


class AIWorkflowRuleViewSet(viewsets.ModelViewSet):
    """Tenant-isolated CRUD and safe execution for AIWorkflowRule records."""

    permission_classes = [CRMAIPermission]
    serializer_class = AIWorkflowRuleSerializer
    filterset_fields = ["trigger_event", "is_active", "requires_approval"]

    def get_queryset(self):
        return AIWorkflowRule.objects.using(self.request.tenant_db).all()

    def perform_create(self, serializer):
        is_active = serializer.validated_data.get("is_active", False)
        req_app = serializer.validated_data.get("requires_approval", True)
        if (
            is_active
            and not req_app
            and self.request.membership.role not in {Membership.Role.OWNER, Membership.Role.ADMIN}
        ):
            raise PermissionDenied(
                "Only admins or owners can activate autonomous (no-approval) workflows."
            )
        rule = serializer.save(created_by_id=self.request.user.pk)
        log_audit_event(
            tenant=self.request.tenant,
            action="crm_ai.workflow.created",
            resource_type="AIWorkflowRule",
            resource_id=rule.pk,
            actor=self.request.user,
            metadata={"trigger_event": rule.trigger_event},
            request=self.request,
        )

    def perform_update(self, serializer):
        instance = self.get_object()
        is_active = serializer.validated_data.get("is_active", instance.is_active)
        req_app = serializer.validated_data.get("requires_approval", instance.requires_approval)
        if (
            is_active
            and not req_app
            and self.request.membership.role not in {Membership.Role.OWNER, Membership.Role.ADMIN}
        ):
            raise PermissionDenied(
                "Only admins or owners can activate autonomous (no-approval) workflows."
            )
        rule = serializer.save()
        log_audit_event(
            tenant=self.request.tenant,
            action="crm_ai.workflow.updated",
            resource_type="AIWorkflowRule",
            resource_id=rule.pk,
            actor=self.request.user,
            metadata={"is_active": rule.is_active, "requires_approval": rule.requires_approval},
            request=self.request,
        )

    @extend_schema(request=WorkflowRunInputSerializer, responses=AIWorkflowRunSerializer)
    @action(detail=True, methods=["post"], url_path="run")
    def run_rule(self, request, pk=None):
        rule = self.get_object()
        ser = WorkflowRunInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        run = execute_workflow_rule(
            request.tenant,
            rule,
            ser.validated_data.get("payload") or {},
            actor=request.user,
        )
        return Response(AIWorkflowRunSerializer(run).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["get"], url_path="runs")
    def list_runs(self, request, pk=None):
        rule = self.get_object()
        runs = AIWorkflowRun.objects.using(request.tenant_db).filter(rule=rule)[:50]
        return Response(AIWorkflowRunSerializer(runs, many=True).data)


class AIDashboardView(APIView):
    """Unified Intelligence Dashboard aggregating health, memory, agent, autopsies & workflows."""

    permission_classes = [CRMAIPermission]

    def get(self, request):
        tenant_db = request.tenant_db
        ai_cfg = ensure_ai_settings(tenant_db)
        usage = get_monthly_ai_usage(request.tenant, tenant_db)

        health_qs = CustomerHealthScore.objects.using(tenant_db)
        avg_health = health_qs.aggregate(avg=Avg("score"))["avg"]
        risk_counts = {
            level: health_qs.filter(risk_level=level).count()
            for level in CustomerHealthScore.RiskLevel.values
        }
        top_risks = list(
            health_qs.filter(
                risk_level__in=[
                    CustomerHealthScore.RiskLevel.AT_RISK,
                    CustomerHealthScore.RiskLevel.CRITICAL,
                ]
            ).order_by("score")[:5]
        )

        pending_proposals = list(
            AgentActionProposal.objects.using(tenant_db)
            .filter(status=AgentActionProposal.Status.PENDING)
            .order_by("-created_at")[:8]
        )
        top_leads = list(
            LeadPriorityInsight.objects.using(tenant_db)
            .select_related("lead")
            .order_by("-ai_priority_score")[:5]
        )
        recent_meetings = list(
            MeetingIntelligence.objects.using(tenant_db).order_by("-created_at")[:5]
        )

        return Response(
            {
                "provider_mode": get_effective_provider_mode(),
                "settings": AISettingSerializer(ai_cfg).data,
                "usage": usage,
                "health": {
                    "total_scored": health_qs.count(),
                    "avg_score": round(float(avg_health), 1) if avg_health is not None else None,
                    "risk_counts": risk_counts,
                    "top_risks": CustomerHealthScoreSerializer(top_risks, many=True).data,
                },
                "memory": {
                    "total_entries": CustomerMemoryEntry.objects.using(tenant_db).count(),
                    "summaries_count": ConversationSummary.objects.using(tenant_db).count(),
                    "mismatched_embeddings": CustomerMemoryEntry.objects.using(tenant_db)
                    .filter(
                        ~Q(embedding_dim=get_target_embedding_dim())
                        | ~Q(embedding_model=ai_cfg.embedding_model or "gemini-embedding-001")
                    )
                    .count(),
                    "vector_backend": check_pgvector_support(tenant_db),
                },
                "agent": {
                    "pending_proposals_count": AgentActionProposal.objects.using(tenant_db)
                    .filter(status=AgentActionProposal.Status.PENDING)
                    .count(),
                    "executed_proposals_count": AgentActionProposal.objects.using(tenant_db)
                    .filter(status=AgentActionProposal.Status.EXECUTED)
                    .count(),
                    "hot_leads_count": LeadPriorityInsight.objects.using(tenant_db)
                    .filter(priority_tier=LeadPriorityInsight.Tier.HOT)
                    .count(),
                    "top_leads": LeadPriorityInsightSerializer(top_leads, many=True).data,
                    "pending_proposals": AgentActionProposalSerializer(
                        pending_proposals, many=True
                    ).data,
                },
                "meetings": {
                    "total_analyzed": MeetingIntelligence.objects.using(tenant_db).count(),
                    "recent_meetings": MeetingIntelligenceSerializer(
                        recent_meetings, many=True
                    ).data,
                },
                "autopsies": get_autopsy_insights(tenant_db),
                "workflows": {
                    "total_rules": AIWorkflowRule.objects.using(tenant_db).count(),
                    "active_rules": AIWorkflowRule.objects.using(tenant_db)
                    .filter(is_active=True)
                    .count(),
                    "total_runs": AIWorkflowRun.objects.using(tenant_db).count(),
                },
            }
        )
