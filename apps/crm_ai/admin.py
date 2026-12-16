from django.contrib import admin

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

admin.site.register(AISetting)
admin.site.register(AIExecutionLog)
admin.site.register(CustomerHealthScore)
admin.site.register(HealthScoreSnapshot)
admin.site.register(CustomerMemoryEntry)
admin.site.register(ConversationSummary)
admin.site.register(LeadPriorityInsight)
admin.site.register(AgentActionProposal)
admin.site.register(MeetingIntelligence)
admin.site.register(DealAutopsy)
admin.site.register(AIWorkflowRule)
admin.site.register(AIWorkflowRun)
