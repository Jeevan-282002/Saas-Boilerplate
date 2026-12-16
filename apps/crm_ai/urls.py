from django.urls import include, path
from rest_framework.routers import DefaultRouter

from apps.crm_ai.views import (
    AgentDraftFollowupView,
    AgentPrioritizeLeadsView,
    AgentProposalApproveView,
    AgentProposalListView,
    AgentProposalRejectView,
    AgentRecommendationsListView,
    AIDashboardView,
    AIExecutionLogListView,
    AIProbeView,
    AISettingView,
    AIUsageView,
    AIWorkflowRuleViewSet,
    AutopsyInsightsView,
    DealAutopsyView,
    HealthScoreDetailView,
    HealthScoreListView,
    HealthScoreRecomputeView,
    MeetingAnalyzeListCreateView,
    MeetingCreateTasksView,
    MeetingDetailView,
    MemoryContextView,
    MemoryIndexView,
    MemorySearchView,
    RiskDetectionListView,
    SummarizeChatView,
    WorkflowCompileView,
)

router = DefaultRouter()
router.register("workflows", AIWorkflowRuleViewSet, basename="crm-ai-workflow")

urlpatterns = [
    path("dashboard/", AIDashboardView.as_view(), name="crm-ai-dashboard"),
    path("settings/", AISettingView.as_view(), name="crm-ai-settings"),
    path("usage/", AIUsageView.as_view(), name="crm-ai-usage"),
    path("logs/", AIExecutionLogListView.as_view(), name="crm-ai-logs"),
    path("probe/", AIProbeView.as_view(), name="crm-ai-probe"),
    path("health-scores/", HealthScoreListView.as_view(), name="crm-ai-health-list"),
    path(
        "health-scores/recompute/",
        HealthScoreRecomputeView.as_view(),
        name="crm-ai-health-recompute",
    ),
    path(
        "health-scores/<int:pk>/",
        HealthScoreDetailView.as_view(),
        name="crm-ai-health-detail",
    ),
    path("risks/", RiskDetectionListView.as_view(), name="crm-ai-risks"),
    path("memory/index/", MemoryIndexView.as_view(), name="crm-ai-memory-index"),
    path("memory/search/", MemorySearchView.as_view(), name="crm-ai-memory-search"),
    path("memory/context/", MemoryContextView.as_view(), name="crm-ai-memory-context"),
    path("memory/summarize-chat/", SummarizeChatView.as_view(), name="crm-ai-memory-summarize"),
    path(
        "agent/prioritize-leads/",
        AgentPrioritizeLeadsView.as_view(),
        name="crm-ai-agent-prioritize",
    ),
    path(
        "agent/recommendations/",
        AgentRecommendationsListView.as_view(),
        name="crm-ai-agent-recs",
    ),
    path("agent/draft-followup/", AgentDraftFollowupView.as_view(), name="crm-ai-agent-draft"),
    path("agent/proposals/", AgentProposalListView.as_view(), name="crm-ai-agent-proposals"),
    path(
        "agent/proposals/<int:pk>/approve/",
        AgentProposalApproveView.as_view(),
        name="crm-ai-agent-approve",
    ),
    path(
        "agent/proposals/<int:pk>/reject/",
        AgentProposalRejectView.as_view(),
        name="crm-ai-agent-reject",
    ),
    path(
        "meetings/analyze/",
        MeetingAnalyzeListCreateView.as_view(),
        name="crm-ai-meetings-analyze",
    ),
    path("meetings/<int:pk>/", MeetingDetailView.as_view(), name="crm-ai-meetings-detail"),
    path(
        "meetings/<int:pk>/create-tasks/",
        MeetingCreateTasksView.as_view(),
        name="crm-ai-meetings-tasks",
    ),
    path("deals/<int:deal_id>/autopsy/", DealAutopsyView.as_view(), name="crm-ai-deal-autopsy"),
    path("autopsies/insights/", AutopsyInsightsView.as_view(), name="crm-ai-autopsy-insights"),
    path("workflows/compile/", WorkflowCompileView.as_view(), name="crm-ai-workflow-compile"),
    path("", include(router.urls)),
]
