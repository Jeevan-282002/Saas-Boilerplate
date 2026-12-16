from django.urls import include, path
from rest_framework.routers import DefaultRouter

from apps.crm.views import (
    ActivityViewSet,
    CompanyViewSet,
    CRMChatHistoryView,
    CRMChatView,
    CRMContactViewSet,
    CRMDashboardView,
    CRMExportView,
    CRMImportView,
    CRMNoteViewSet,
    CRMReportsView,
    CRMSearchView,
    CRMSettingView,
    CRMTaskViewSet,
    CRMTimelineView,
    CustomFieldDefinitionViewSet,
    DealViewSet,
    LeadViewSet,
    PipelineStageViewSet,
)

router = DefaultRouter()
router.register("companies", CompanyViewSet, basename="crm-company")
router.register("contacts", CRMContactViewSet, basename="crm-contact")
router.register("leads", LeadViewSet, basename="crm-lead")
router.register("stages", PipelineStageViewSet, basename="crm-stage")
router.register("deals", DealViewSet, basename="crm-deal")
router.register("activities", ActivityViewSet, basename="crm-activity")
router.register("tasks", CRMTaskViewSet, basename="crm-task")
router.register("notes", CRMNoteViewSet, basename="crm-note")
router.register("custom-fields", CustomFieldDefinitionViewSet, basename="crm-custom-field")

urlpatterns = [
    path("settings/", CRMSettingView.as_view(), name="crm-settings"),
    path("timeline/", CRMTimelineView.as_view(), name="crm-timeline"),
    path("dashboard/", CRMDashboardView.as_view(), name="crm-dashboard"),
    path("reports/", CRMReportsView.as_view(), name="crm-reports"),
    path("search/", CRMSearchView.as_view(), name="crm-search"),
    path("chat/", CRMChatView.as_view(), name="crm-chat"),
    path("chat/history/", CRMChatHistoryView.as_view(), name="crm-chat-history"),
    path("export/<str:entity>/", CRMExportView.as_view(), name="crm-export"),
    path("import/<str:entity>/", CRMImportView.as_view(), name="crm-import"),
    path("", include(router.urls)),
]
