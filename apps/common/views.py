from django.apps import apps
from django.views.generic import TemplateView
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.subscriptions.services import get_current_subscription, get_usage
from apps.tenants.models import AuditLog, Membership


class DashboardView(TemplateView):
    """Serves the SaaS developer and customer management dashboard portal."""

    template_name = "dashboard.html"


class DashboardStatsView(APIView):
    """Aggregates high-level metrics for the active organization dashboard."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        tenant = getattr(request, "tenant", None)
        if not tenant:
            return Response(
                {"detail": "No organization selected."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Query projects and tasks if demo app is installed, otherwise default to 0
        projects_count = 0
        total_tasks = 0
        completed_tasks = 0
        tasks_by_status = {"todo": 0, "in_progress": 0, "done": 0, "blocked": 0}
        tasks_by_priority = {"low": 0, "medium": 0, "high": 0, "urgent": 0}

        if apps.is_installed("apps.projects"):
            try:
                from apps.projects.models import Project, Task

                projects_count = Project.objects.count()
                tasks = Task.objects.all()
                total_tasks = tasks.count()
                tasks_by_status = {
                    Task.Status.TODO: tasks.filter(status=Task.Status.TODO).count(),
                    Task.Status.IN_PROGRESS: tasks.filter(status=Task.Status.IN_PROGRESS).count(),
                    Task.Status.DONE: tasks.filter(status=Task.Status.DONE).count(),
                    Task.Status.BLOCKED: tasks.filter(status=Task.Status.BLOCKED).count(),
                }
                tasks_by_priority = {
                    Task.Priority.LOW: tasks.filter(priority=Task.Priority.LOW).count(),
                    Task.Priority.MEDIUM: tasks.filter(priority=Task.Priority.MEDIUM).count(),
                    Task.Priority.HIGH: tasks.filter(priority=Task.Priority.HIGH).count(),
                    Task.Priority.URGENT: tasks.filter(priority=Task.Priority.URGENT).count(),
                }
                completed_tasks = tasks_by_status.get(Task.Status.DONE, 0)
            except Exception:
                pass

        # Central database statistics
        member_count = (
            Membership.objects.using("default").filter(tenant_id=tenant.pk).count()
        )
        recent_activity_qs = (
            AuditLog.objects.using("default")
            .filter(tenant=tenant)
            .select_related("actor")
            .order_by("-created_at")[:8]
        )
        recent_activity = [
            {
                "id": log.pk,
                "action": log.action,
                "actor": log.actor.username if log.actor else "System",
                "resource_type": log.resource_type,
                "resource_id": log.resource_id,
                "metadata": log.metadata,
                "created_at": log.created_at.isoformat(),
            }
            for log in recent_activity_qs
        ]

        # Subscription & limits
        usage = {}
        try:
            subscription = get_current_subscription(tenant)
            usage = get_usage(subscription, tenant.database_alias)
            plan_code = subscription.plan.code
            plan_name = subscription.plan.name
        except Exception:
            plan_code = "none"
            plan_name = "None"

        return Response(
            {
                "organization": {
                    "id": tenant.pk,
                    "name": tenant.name,
                    "slug": tenant.slug,
                    "domain": tenant.domain,
                    "plan": plan_code,
                    "plan_name": plan_name,
                },
                "metrics": {
                    "total_projects": projects_count,
                    "total_tasks": total_tasks,
                    "completed_tasks": completed_tasks,
                    "active_members": member_count,
                },
                "tasks_by_status": tasks_by_status,
                "tasks_by_priority": tasks_by_priority,
                "usage": usage,
                "recent_activity": recent_activity,
            }
        )
