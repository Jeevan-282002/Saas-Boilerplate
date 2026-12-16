from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)

from apps.common.views import DashboardStatsView, DashboardView
from apps.subscriptions.views import (
    CancelSubscriptionView,
    ChangePlanView,
    CurrentSubscriptionView,
    PlanListView,
    SubscriptionUsageView,
    WebhookView,
)
from apps.tenants.views import (
    AuditLogListView,
    InvitationAcceptView,
    InvitationListCreateView,
    InvitationRevokeView,
    LogoutView,
    MemberDetailView,
    MemberListView,
    OrganizationListView,
    RegisterView,
    ThrottledTokenObtainPairView,
    ThrottledTokenRefreshView,
    health,
)

# Core Reusable Django SaaS Foundation URLs
urlpatterns = [
    path("", DashboardView.as_view(), name="dashboard"),
    path("dashboard/", DashboardView.as_view(), name="dashboard-alias"),
    path("admin/", admin.site.urls),
    path("api/health/", health, name="health"),
    path("api/auth/register/", RegisterView.as_view(), name="auth-register"),
    path("api/auth/token/", ThrottledTokenObtainPairView.as_view(), name="token_obtain_pair"),
    path("api/auth/token/refresh/", ThrottledTokenRefreshView.as_view(), name="token_refresh"),
    path("api/auth/logout/", LogoutView.as_view(), name="auth-logout"),
    path("api/organizations/", OrganizationListView.as_view(), name="organizations"),
    path("api/members/", MemberListView.as_view(), name="member-list"),
    path("api/members/<int:pk>/", MemberDetailView.as_view(), name="member-detail"),
    path("api/invitations/", InvitationListCreateView.as_view(), name="invitation-list"),
    path(
        "api/invitations/<int:pk>/revoke/",
        InvitationRevokeView.as_view(),
        name="invitation-revoke",
    ),
    path("api/invitations/accept/", InvitationAcceptView.as_view(), name="invitation-accept"),
    path("api/audit-logs/", AuditLogListView.as_view(), name="audit-log-list"),
    path("api/plans/", PlanListView.as_view(), name="plan-list"),
    path("api/subscription/", CurrentSubscriptionView.as_view(), name="current-subscription"),
    path("api/subscription/usage/", SubscriptionUsageView.as_view(), name="subscription-usage"),
    path(
        "api/subscription/change-plan/",
        ChangePlanView.as_view(),
        name="subscription-change-plan",
    ),
    path(
        "api/subscription/cancel/",
        CancelSubscriptionView.as_view(),
        name="subscription-cancel",
    ),
    path(
        "api/subscriptions/webhooks/<str:provider>/",
        WebhookView.as_view(),
        name="subscription-webhook",
    ),
    path("api/dashboard/stats/", DashboardStatsView.as_view(), name="dashboard-stats"),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    path("api/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),
]

# Pluggable Demo Applications (Safe to delete or replace with your own custom SaaS app)
if "apps.projects" in settings.INSTALLED_APPS:
    urlpatterns.append(path("api/", include("apps.projects.urls")))

if "apps.contacts" in settings.INSTALLED_APPS:
    urlpatterns.append(path("api/", include("apps.contacts.urls")))

if "apps.crm" in settings.INSTALLED_APPS:
    from apps.crm.views import CrmPortalView

    urlpatterns.append(path("crm/", CrmPortalView.as_view(), name="crm-portal"))
    urlpatterns.append(path("api/crm/", include("apps.crm.urls")))

if "apps.crm_ai" in settings.INSTALLED_APPS:
    urlpatterns.append(path("api/crm/ai/", include("apps.crm_ai.urls")))
