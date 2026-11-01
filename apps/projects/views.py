from django.conf import settings
from django.db import transaction
from django.views.generic import TemplateView
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet

from apps.projects.models import Project, Task
from apps.projects.permissions import IsProjectOwnerOrHasChangePermission, IsTaskMemberOrAdmin
from apps.projects.serializers import ProjectSerializer, TaskSerializer
from apps.projects.tasks import send_task_assignment_notification
from apps.subscriptions.services import enforce_project_limit, get_current_subscription, get_usage
from apps.tenants.audit import log_audit_event
from apps.tenants.models import AuditLog, Membership, Tenant


class DashboardView(TemplateView):
    """Serves the real-world SaaS frontend application dashboard."""

    template_name = "dashboard.html"


class ProjectViewSet(ModelViewSet):
    serializer_class = ProjectSerializer
    permission_classes = [IsAuthenticated, IsProjectOwnerOrHasChangePermission]
    filterset_fields = ["owner"]
    ordering_fields = ["created_at", "name"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False) or not hasattr(self.request, "tenant"):
            return Project.objects.none()
        queryset = Project.objects.all()
        tenant = getattr(self.request, "tenant", None)
        if tenant:
            membership = getattr(self.request, "membership", None)
            if membership and membership.role in {
                Membership.Role.OWNER,
                Membership.Role.ADMIN,
                Membership.Role.VIEWER,
            }:
                return queryset
        if self.request.user.has_perm("projects.view_project"):
            return queryset
        return queryset.filter(owner=self.request.user.pk)

    def perform_create(self, serializer):
        tenant = getattr(self.request, "tenant", None)
        if tenant is not None:
            tenant_db = tenant.database_alias or settings.DEFAULT_TENANT_ALIAS
            with transaction.atomic(using="default"), transaction.atomic(using=tenant_db):
                Tenant.objects.using("default").select_for_update().get(pk=tenant.pk)
                subscription = get_current_subscription(tenant, for_update=True)
                enforce_project_limit(subscription, tenant.database_alias)
                instance = serializer.save(owner=self.request.user.pk)
            log_audit_event(
                tenant=tenant,
                action="project.created",
                resource_type="project",
                resource_id=instance.pk,
                actor=self.request.user,
                metadata={"name": instance.name},
                request=self.request,
            )
            return
        serializer.save(owner=self.request.user.pk)

    def perform_update(self, serializer):
        instance = serializer.save()
        tenant = getattr(self.request, "tenant", None)
        if tenant is not None:
            log_audit_event(
                tenant=tenant,
                action="project.updated",
                resource_type="project",
                resource_id=instance.pk,
                actor=self.request.user,
                metadata={"name": instance.name},
                request=self.request,
            )

    def perform_destroy(self, instance):
        tenant = getattr(self.request, "tenant", None)
        project_id = instance.pk
        project_name = instance.name
        instance.delete()
        if tenant is not None:
            log_audit_event(
                tenant=tenant,
                action="project.deleted",
                resource_type="project",
                resource_id=project_id,
                actor=self.request.user,
                metadata={"name": project_name},
                request=self.request,
            )


class TaskViewSet(ModelViewSet):
    serializer_class = TaskSerializer
    permission_classes = [IsAuthenticated, IsTaskMemberOrAdmin]
    filterset_fields = ["project", "status", "priority", "assignee_id"]
    ordering_fields = ["created_at", "due_date", "priority", "status", "title"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False) or not hasattr(self.request, "tenant"):
            return Task.objects.none()
        return Task.objects.all().select_related("project")

    def perform_create(self, serializer):
        tenant = getattr(self.request, "tenant", None)
        instance = serializer.save(created_by=self.request.user.pk)

        if tenant is not None:
            log_audit_event(
                tenant=tenant,
                action="task.created",
                resource_type="task",
                resource_id=instance.pk,
                actor=self.request.user,
                metadata={
                    "title": instance.title,
                    "project_id": instance.project_id,
                    "status": instance.status,
                    "assignee_id": instance.assignee_id,
                },
                request=self.request,
            )
            if instance.assignee_id:
                try:
                    send_task_assignment_notification.delay(
                        task_id=instance.pk,
                        task_title=instance.title,
                        assignee_id=instance.assignee_id,
                        tenant_slug=tenant.slug,
                        assigned_by_name=self.request.user.username,
                    )
                except Exception:
                    # Celery / Redis may be running async or offline in certain tests
                    pass

    def perform_update(self, serializer):
        old_assignee_id = serializer.instance.assignee_id
        instance = serializer.save()
        tenant = getattr(self.request, "tenant", None)

        if tenant is not None:
            log_audit_event(
                tenant=tenant,
                action="task.updated",
                resource_type="task",
                resource_id=instance.pk,
                actor=self.request.user,
                metadata={
                    "title": instance.title,
                    "status": instance.status,
                    "priority": instance.priority,
                    "assignee_id": instance.assignee_id,
                },
                request=self.request,
            )
            if instance.assignee_id and instance.assignee_id != old_assignee_id:
                try:
                    send_task_assignment_notification.delay(
                        task_id=instance.pk,
                        task_title=instance.title,
                        assignee_id=instance.assignee_id,
                        tenant_slug=tenant.slug,
                        assigned_by_name=self.request.user.username,
                    )
                except Exception:
                    pass

    def perform_destroy(self, instance):
        tenant = getattr(self.request, "tenant", None)
        task_id = instance.pk
        task_title = instance.title
        instance.delete()
        if tenant is not None:
            log_audit_event(
                tenant=tenant,
                action="task.deleted",
                resource_type="task",
                resource_id=task_id,
                actor=self.request.user,
                metadata={"title": task_title},
                request=self.request,
            )


class DashboardStatsView(APIView):
    """Provides aggregated real-time statistics for the active organization."""

    permission_classes = [IsAuthenticated, IsTaskMemberOrAdmin]
    serializer_class = TaskSerializer

    def get(self, request):
        tenant = getattr(request, "tenant", None)
        if not tenant:
            return Response(
                {"detail": "No organization selected."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Tenant database statistics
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
                    "completed_tasks": tasks_by_status[Task.Status.DONE],
                    "active_members": member_count,
                },
                "tasks_by_status": tasks_by_status,
                "tasks_by_priority": tasks_by_priority,
                "usage": usage,
                "recent_activity": recent_activity,
            }
        )
