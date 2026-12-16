from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from django.views.generic import TemplateView
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema
from rest_framework import filters, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.contacts.models import Contact
from apps.crm.assistant import CRMChatbotService
from apps.crm.csv_utils import (
    import_contacts_csv,
    import_leads_csv,
    parse_csv_input,
    stream_csv_response,
)
from apps.crm.filters import (
    ActivityFilter,
    CompanyFilter,
    CRMContactFilter,
    CRMNoteFilter,
    CRMTaskFilter,
    CustomFieldDefinitionFilter,
    DealFilter,
    LeadFilter,
)
from apps.crm.models import (
    Activity,
    Company,
    CRMChatMessage,
    CRMNote,
    CRMTask,
    CustomFieldDefinition,
    Deal,
    Lead,
    PipelineStage,
)
from apps.crm.permissions import (
    CRMAdminPermission,
    CRMChatPermission,
    CRMResourcePermission,
    enforce_crm_quota,
)
from apps.crm.serializers import (
    ActivitySerializer,
    CompanySerializer,
    CRMChatInputSerializer,
    CRMChatMessageSerializer,
    CRMContactSerializer,
    CRMNoteSerializer,
    CRMSettingSerializer,
    CRMTaskSerializer,
    CustomFieldDefinitionSerializer,
    DealMoveStageSerializer,
    DealSerializer,
    LeadConvertSerializer,
    LeadSerializer,
    PipelineStageSerializer,
    StageReorderItemSerializer,
)
from apps.crm.services import (
    convert_lead_atomic,
    dispatch_ai_workflow_event,
    ensure_crm_settings,
    ensure_default_pipeline_stages,
    move_deal_stage_atomic,
    resolve_central_users_map,
)
from apps.subscriptions.services import get_current_subscription, get_usage
from apps.tenants.audit import log_audit_event
from apps.tenants.models import AuditLog


class CrmPortalView(TemplateView):
    """Serves the SaaSForge Commercial CRM application shell."""

    template_name = "crm.html"


class CRMSettingView(APIView):
    """Retrieve or update tenant-scoped CRM configuration."""

    permission_classes = [CRMAdminPermission]

    @extend_schema(responses=CRMSettingSerializer)
    def get(self, request):
        settings_obj = ensure_crm_settings(request.tenant.database_alias)
        return Response(CRMSettingSerializer(settings_obj).data)

    @extend_schema(request=CRMSettingSerializer, responses=CRMSettingSerializer)
    def patch(self, request):
        settings_obj = ensure_crm_settings(request.tenant.database_alias)
        serializer = CRMSettingSerializer(settings_obj, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        updated = serializer.save(updated_by_id=request.user.pk)
        log_audit_event(
            tenant=request.tenant,
            action="crm.settings.updated",
            resource_type="crm_setting",
            resource_id=updated.pk,
            actor=request.user,
            metadata={"changed_fields": sorted(serializer.validated_data.keys())},
            request=request,
        )
        return Response(CRMSettingSerializer(updated).data)


class CompanyViewSet(viewsets.ModelViewSet):
    """Tenant-scoped Company CRUD with contact rollup and duplicate checks."""

    serializer_class = CompanySerializer
    permission_classes = [CRMResourcePermission]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = CompanyFilter
    search_fields = ["name", "domain", "industry", "email", "city", "country"]
    ordering_fields = ["name", "annual_revenue", "created_at", "updated_at"]
    ordering = ["name", "-created_at"]

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if not tenant:
            return Company.objects.none()
        return (
            Company.objects.using(tenant.database_alias)
            .annotate(
                annotated_contacts_count=Count(
                    "contacts",
                    filter=Q(contacts__is_archived=False),
                )
            )
            .all()
        )

    def perform_create(self, serializer):
        tenant = self.request.tenant
        enforce_crm_quota(tenant, "companies")
        owner_id = serializer.validated_data.get("owner_id") or self.request.user.pk
        company = serializer.save(owner_id=owner_id)
        log_audit_event(
            tenant=tenant,
            action="crm.company.created",
            resource_type="company",
            resource_id=company.pk,
            actor=self.request.user,
            metadata={"name": company.name, "domain": company.domain},
            request=self.request,
        )

    def perform_update(self, serializer):
        company = serializer.save()
        log_audit_event(
            tenant=self.request.tenant,
            action="crm.company.updated",
            resource_type="company",
            resource_id=company.pk,
            actor=self.request.user,
            metadata={"name": company.name},
            request=self.request,
        )

    def perform_destroy(self, instance):
        company_id = instance.pk
        company_name = instance.name
        instance.delete()
        log_audit_event(
            tenant=self.request.tenant,
            action="crm.company.deleted",
            resource_type="company",
            resource_id=company_id,
            actor=self.request.user,
            metadata={"name": company_name},
            request=self.request,
        )

    @action(detail=True, methods=["get"])
    def contacts(self, request, pk=None):
        company = self.get_object()
        qs = (
            Contact.objects.using(request.tenant.database_alias)
            .filter(company_profile=company, is_archived=False)
            .select_related("company_profile")
            .order_by("-created_at")
        )
        page = self.paginate_queryset(qs)
        if page is not None:
            ser = CRMContactSerializer(page, many=True, context={"request": request})
            return self.get_paginated_response(ser.data)
        ser = CRMContactSerializer(qs, many=True, context={"request": request})
        return Response(ser.data)


class CRMContactViewSet(viewsets.ModelViewSet):
    """Full CRM Contact API linked to Companies, lifecycle stages, and custom fields."""

    serializer_class = CRMContactSerializer
    permission_classes = [CRMResourcePermission]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = CRMContactFilter
    search_fields = ["first_name", "last_name", "email", "company", "phone", "job_title"]
    ordering_fields = ["first_name", "last_name", "created_at", "updated_at", "last_contacted_at"]
    ordering = ["-created_at"]

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if not tenant:
            return Contact.objects.none()
        return (
            Contact.objects.using(tenant.database_alias)
            .select_related("company_profile")
            .all()
        )

    def perform_create(self, serializer):
        tenant = self.request.tenant
        enforce_crm_quota(tenant, "contacts")
        owner_id = serializer.validated_data.get("owner_id") or self.request.user.pk
        contact = serializer.save(owner_id=owner_id)
        log_audit_event(
            tenant=tenant,
            action="contact.created",
            resource_type="contact",
            resource_id=contact.pk,
            actor=self.request.user,
            metadata={"contact_email": contact.email, "name": str(contact)},
            request=self.request,
        )

    def perform_update(self, serializer):
        contact = serializer.save()
        log_audit_event(
            tenant=self.request.tenant,
            action="contact.updated",
            resource_type="contact",
            resource_id=contact.pk,
            actor=self.request.user,
            metadata={"contact_email": contact.email, "name": str(contact)},
            request=self.request,
        )

    def perform_destroy(self, instance):
        contact_id = instance.pk
        contact_name = str(instance)
        instance.delete()
        log_audit_event(
            tenant=self.request.tenant,
            action="contact.deleted",
            resource_type="contact",
            resource_id=contact_id,
            actor=self.request.user,
            metadata={"name": contact_name},
            request=self.request,
        )


class LeadViewSet(viewsets.ModelViewSet):
    """Lead qualification, scoring, and atomic conversion into Contact/Company/Deal."""

    serializer_class = LeadSerializer
    permission_classes = [CRMResourcePermission]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = LeadFilter
    search_fields = ["first_name", "last_name", "email", "company_name", "phone", "job_title"]
    ordering_fields = ["score", "estimated_value", "next_follow_up_at", "created_at"]
    ordering = ["-created_at"]

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if not tenant:
            return Lead.objects.none()
        return (
            Lead.objects.using(tenant.database_alias)
            .select_related("converted_contact", "converted_company", "converted_deal")
            .all()
        )

    def perform_create(self, serializer):
        tenant = self.request.tenant
        enforce_crm_quota(tenant, "leads")
        owner_id = serializer.validated_data.get("owner_id") or self.request.user.pk
        lead = serializer.save(owner_id=owner_id)
        log_audit_event(
            tenant=tenant,
            action="crm.lead.created",
            resource_type="lead",
            resource_id=lead.pk,
            actor=self.request.user,
            metadata={"name": str(lead), "source": lead.source, "score": lead.score},
            request=self.request,
        )
        dispatch_ai_workflow_event(
            tenant,
            "lead.created",
            {
                "entity_type": "lead",
                "entity_id": lead.pk,
                "score": lead.score,
                "status": lead.status,
                "source": lead.source,
                "amount": float(lead.estimated_value or 0),
                "assigned_to_id": lead.assigned_to_id or lead.owner_id,
            },
            actor=self.request.user,
        )

    def perform_update(self, serializer):
        lead = serializer.save()
        log_audit_event(
            tenant=self.request.tenant,
            action="crm.lead.updated",
            resource_type="lead",
            resource_id=lead.pk,
            actor=self.request.user,
            metadata={"name": str(lead), "status": lead.status, "score": lead.score},
            request=self.request,
        )
        dispatch_ai_workflow_event(
            self.request.tenant,
            "lead.updated",
            {
                "entity_type": "lead",
                "entity_id": lead.pk,
                "score": lead.score,
                "status": lead.status,
                "amount": float(lead.estimated_value or 0),
                "assigned_to_id": lead.assigned_to_id or lead.owner_id,
            },
            actor=self.request.user,
        )

    def perform_destroy(self, instance):
        lead_id = instance.pk
        lead_name = str(instance)
        instance.delete()
        log_audit_event(
            tenant=self.request.tenant,
            action="crm.lead.deleted",
            resource_type="lead",
            resource_id=lead_id,
            actor=self.request.user,
            metadata={"name": lead_name},
            request=self.request,
        )

    @extend_schema(request=LeadConvertSerializer, responses=LeadSerializer)
    @action(detail=True, methods=["post"], url_path="convert")
    def convert(self, request, pk=None):
        lead = self.get_object()
        ser = LeadConvertSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        result = convert_lead_atomic(
            lead_id=lead.pk,
            tenant=request.tenant,
            actor=request.user,
            options=ser.validated_data,
            request=request,
        )
        lead_data = LeadSerializer(result["lead"], context={"request": request}).data
        return Response(
            {
                "lead": lead_data,
                "contact_id": result["contact"].pk if result["contact"] else None,
                "company_id": result["company"].pk if result["company"] else None,
                "deal_id": result["deal"].pk if result["deal"] else None,
            },
            status=status.HTTP_200_OK,
        )


class PipelineStageViewSet(viewsets.ModelViewSet):
    """Configurable tenant sales pipeline stages with auto-seeding and safe deletion."""

    serializer_class = PipelineStageSerializer
    permission_classes = [CRMAdminPermission]
    pagination_class = None

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if not tenant:
            return PipelineStage.objects.none()
        ensure_default_pipeline_stages(tenant.database_alias)
        return PipelineStage.objects.using(tenant.database_alias).all()

    def perform_create(self, serializer):
        stage = serializer.save()
        log_audit_event(
            tenant=self.request.tenant,
            action="crm.stage.created",
            resource_type="pipeline_stage",
            resource_id=stage.pk,
            actor=self.request.user,
            metadata={"name": stage.name, "stage_type": stage.stage_type},
            request=self.request,
        )

    def perform_update(self, serializer):
        stage = serializer.save()
        log_audit_event(
            tenant=self.request.tenant,
            action="crm.stage.updated",
            resource_type="pipeline_stage",
            resource_id=stage.pk,
            actor=self.request.user,
            metadata={"name": stage.name, "probability": stage.probability},
            request=self.request,
        )

    def perform_destroy(self, instance):
        tenant_db = self.request.tenant.database_alias
        if Deal.objects.using(tenant_db).filter(stage=instance).exists():
            raise ValidationError(
                {"detail": "Cannot delete a stage with existing deals. Reassign deals first."}
            )
        stage_id = instance.pk
        stage_name = instance.name
        instance.delete()
        log_audit_event(
            tenant=self.request.tenant,
            action="crm.stage.deleted",
            resource_type="pipeline_stage",
            resource_id=stage_id,
            actor=self.request.user,
            metadata={"name": stage_name},
            request=self.request,
        )

    @action(detail=False, methods=["post"])
    def reorder(self, request):
        serializer = StageReorderItemSerializer(data=request.data, many=True)
        serializer.is_valid(raise_exception=True)
        tenant_db = request.tenant.database_alias
        with transaction.atomic(using=tenant_db):
            for item in serializer.validated_data:
                PipelineStage.objects.using(tenant_db).filter(pk=item["id"]).update(
                    order=item["order"]
                )
        stages = PipelineStage.objects.using(tenant_db).order_by("order", "id")
        return Response(PipelineStageSerializer(stages, many=True).data)


class DealViewSet(viewsets.ModelViewSet):
    """Sales pipeline Deal CRUD, Kanban aggregation, and drag-and-drop stage movement."""

    serializer_class = DealSerializer
    permission_classes = [CRMResourcePermission]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = DealFilter
    search_fields = [
        "title",
        "company__name",
        "primary_contact__first_name",
        "primary_contact__last_name",
    ]
    ordering_fields = ["amount", "expected_close_date", "created_at", "position", "probability"]
    ordering = ["position", "-created_at"]

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if not tenant:
            return Deal.objects.none()
        return (
            Deal.objects.using(tenant.database_alias)
            .select_related("stage", "company", "primary_contact")
            .all()
        )

    def perform_create(self, serializer):
        tenant = self.request.tenant
        tenant_db = tenant.database_alias
        enforce_crm_quota(tenant, "deals")
        crm_settings = ensure_crm_settings(tenant_db)
        stage = serializer.validated_data["stage"]
        probability = serializer.validated_data.get("probability")
        if probability is None:
            probability = stage.probability
        currency = serializer.validated_data.get("currency") or crm_settings.default_currency
        owner_id = serializer.validated_data.get("owner_id") or self.request.user.pk
        actual_close_date = serializer.validated_data.get("actual_close_date")
        if (
            actual_close_date is None
            and stage.stage_type in {PipelineStage.StageType.WON, PipelineStage.StageType.LOST}
        ):
            actual_close_date = timezone.localdate()

        deal = serializer.save(
            owner_id=owner_id,
            probability=probability,
            currency=currency,
            actual_close_date=actual_close_date,
        )
        log_audit_event(
            tenant=tenant,
            action="crm.deal.created",
            resource_type="deal",
            resource_id=deal.pk,
            actor=self.request.user,
            metadata={"title": deal.title, "amount": str(deal.amount), "stage": stage.name},
            request=self.request,
        )

    def perform_update(self, serializer):
        deal = serializer.save()
        log_audit_event(
            tenant=self.request.tenant,
            action="crm.deal.updated",
            resource_type="deal",
            resource_id=deal.pk,
            actor=self.request.user,
            metadata={"title": deal.title, "amount": str(deal.amount), "stage": deal.stage.name},
            request=self.request,
        )

    def perform_destroy(self, instance):
        deal_id = instance.pk
        deal_title = instance.title
        instance.delete()
        log_audit_event(
            tenant=self.request.tenant,
            action="crm.deal.deleted",
            resource_type="deal",
            resource_id=deal_id,
            actor=self.request.user,
            metadata={"title": deal_title},
            request=self.request,
        )

    @action(detail=False, methods=["get"])
    def kanban(self, request):
        tenant_db = request.tenant.database_alias
        stages = [s for s in ensure_default_pipeline_stages(tenant_db) if s.is_active]
        deals = list(
            Deal.objects.using(tenant_db)
            .filter(is_archived=False, stage__is_active=True)
            .select_related("stage", "company", "primary_contact")
            .order_by("position", "-created_at")
        )
        deals_by_stage: dict[int, list[Deal]] = {s.pk: [] for s in stages}
        for d in deals:
            if d.stage_id in deals_by_stage:
                deals_by_stage[d.stage_id].append(d)

        serialized_deals = DealSerializer(deals, many=True, context={"request": request}).data
        deals_map = {item["id"]: item for item in serialized_deals}

        stage_columns = []
        open_value = Decimal("0.00")
        weighted_value = Decimal("0.00")
        won_value = Decimal("0.00")

        for stage in stages:
            stage_deals = deals_by_stage[stage.pk]
            col_total = sum((d.amount for d in stage_deals), Decimal("0.00"))
            col_weighted = sum((d.weighted_value for d in stage_deals), Decimal("0.00"))
            if stage.stage_type == PipelineStage.StageType.OPEN:
                open_value += col_total
                weighted_value += col_weighted
            elif stage.stage_type == PipelineStage.StageType.WON:
                won_value += col_total

            stage_columns.append(
                {
                    "id": stage.pk,
                    "name": stage.name,
                    "slug": stage.slug,
                    "order": stage.order,
                    "probability": stage.probability,
                    "stage_type": stage.stage_type,
                    "color": stage.color,
                    "deal_count": len(stage_deals),
                    "total_value": f"{col_total:.2f}",
                    "weighted_value": f"{col_weighted:.2f}",
                    "deals": [deals_map[d.pk] for d in stage_deals],
                }
            )

        return Response(
            {
                "stages": stage_columns,
                "totals": {
                    "total_deals": len(deals),
                    "open_pipeline_value": f"{open_value:.2f}",
                    "weighted_pipeline_value": f"{weighted_value:.2f}",
                    "won_value": f"{won_value:.2f}",
                },
            }
        )

    @extend_schema(request=DealMoveStageSerializer, responses=DealSerializer)
    @action(detail=True, methods=["post"], url_path="move-stage")
    def move_stage(self, request, pk=None):
        deal = self.get_object()
        ser = DealMoveStageSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        updated = move_deal_stage_atomic(
            deal_id=deal.pk,
            stage_id=ser.validated_data["stage_id"],
            tenant=request.tenant,
            actor=request.user,
            position=ser.validated_data.get("position"),
            lost_reason=ser.validated_data.get("lost_reason", ""),
            request=request,
        )
        return Response(DealSerializer(updated, context={"request": request}).data)


class ActivityViewSet(viewsets.ModelViewSet):
    """Customer communications log (calls, meetings, emails, follow-ups, demos)."""

    serializer_class = ActivitySerializer
    permission_classes = [CRMResourcePermission]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = ActivityFilter
    search_fields = ["subject", "description", "outcome"]
    ordering_fields = ["scheduled_at", "completed_at", "created_at"]
    ordering = ["-scheduled_at", "-created_at"]

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if not tenant:
            return Activity.objects.none()
        return Activity.objects.using(tenant.database_alias).all()

    def _sync_contact_last_contacted(self, activity: Activity, tenant_db: str) -> None:
        if activity.status == Activity.Status.COMPLETED and activity.contact_id:
            Contact.objects.using(tenant_db).filter(pk=activity.contact_id).update(
                last_contacted_at=activity.completed_at or timezone.now()
            )

    def perform_create(self, serializer):
        tenant = self.request.tenant
        tenant_db = tenant.database_alias
        owner_id = serializer.validated_data.get("owner_id") or self.request.user.pk
        status_val = serializer.validated_data.get("status", Activity.Status.COMPLETED)
        completed_at = serializer.validated_data.get("completed_at")
        if status_val == Activity.Status.COMPLETED and completed_at is None:
            completed_at = timezone.now()
        activity = serializer.save(owner_id=owner_id, completed_at=completed_at)
        self._sync_contact_last_contacted(activity, tenant_db)
        log_audit_event(
            tenant=tenant,
            action="crm.activity.created",
            resource_type="activity",
            resource_id=activity.pk,
            actor=self.request.user,
            metadata={"type": activity.activity_type, "subject": activity.subject},
            request=self.request,
        )
        if activity.status == Activity.Status.COMPLETED:
            dispatch_ai_workflow_event(
                tenant,
                "activity.completed",
                {
                    "entity_type": "deal" if activity.deal_id else (
                        "company" if activity.company_id else (
                            "contact" if activity.contact_id else "lead"
                        )
                    ),
                    "entity_id": (
                        activity.deal_id
                        or activity.company_id
                        or activity.contact_id
                        or activity.lead_id
                    ),
                    "activity_type": activity.activity_type,
                },
                actor=self.request.user,
            )

    def perform_update(self, serializer):
        status_val = serializer.validated_data.get("status", serializer.instance.status)
        completed_at = serializer.validated_data.get(
            "completed_at",
            serializer.instance.completed_at,
        )
        if status_val == Activity.Status.COMPLETED and completed_at is None:
            completed_at = timezone.now()
        activity = serializer.save(completed_at=completed_at)
        self._sync_contact_last_contacted(activity, self.request.tenant.database_alias)

    @action(detail=True, methods=["post"])
    def complete(self, request, pk=None):
        activity = self.get_object()
        tenant_db = request.tenant.database_alias
        activity.status = Activity.Status.COMPLETED
        activity.completed_at = timezone.now()
        outcome = request.data.get("outcome")
        if isinstance(outcome, str) and outcome.strip():
            activity.outcome = outcome.strip()[:200]
        activity.save(using=tenant_db)
        self._sync_contact_last_contacted(activity, tenant_db)
        dispatch_ai_workflow_event(
            request.tenant,
            "activity.completed",
            {
                "entity_type": "deal" if activity.deal_id else (
                    "company" if activity.company_id else (
                        "contact" if activity.contact_id else "lead"
                    )
                ),
                "entity_id": (
                    activity.deal_id
                    or activity.company_id
                    or activity.contact_id
                    or activity.lead_id
                ),
                "activity_type": activity.activity_type,
            },
            actor=request.user,
        )
        return Response(ActivitySerializer(activity, context={"request": request}).data)


class CRMTaskViewSet(viewsets.ModelViewSet):
    """CRM follow-up tasks with due dates, priorities, reminders, and completion tracking."""

    serializer_class = CRMTaskSerializer
    permission_classes = [CRMResourcePermission]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = CRMTaskFilter
    search_fields = ["title", "description"]
    ordering_fields = ["due_at", "priority", "status", "created_at"]
    ordering = ["status", "due_at", "-created_at"]

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if not tenant:
            return CRMTask.objects.none()
        return CRMTask.objects.using(tenant.database_alias).all()

    def perform_create(self, serializer):
        tenant = self.request.tenant
        owner_id = serializer.validated_data.get("owner_id") or self.request.user.pk
        status_val = serializer.validated_data.get("status", CRMTask.Status.TODO)
        completed_at = timezone.now() if status_val == CRMTask.Status.COMPLETED else None
        task = serializer.save(owner_id=owner_id, completed_at=completed_at)
        log_audit_event(
            tenant=tenant,
            action="crm.task.created",
            resource_type="crm_task",
            resource_id=task.pk,
            actor=self.request.user,
            metadata={"title": task.title, "priority": task.priority},
            request=self.request,
        )

    def perform_update(self, serializer):
        status_val = serializer.validated_data.get("status", serializer.instance.status)
        if status_val == CRMTask.Status.COMPLETED:
            completed_at = serializer.instance.completed_at or timezone.now()
        else:
            completed_at = None
        serializer.save(completed_at=completed_at)

    @action(detail=True, methods=["post"])
    def complete(self, request, pk=None):
        task = self.get_object()
        task.status = CRMTask.Status.COMPLETED
        task.completed_at = timezone.now()
        task.save(using=request.tenant.database_alias)
        log_audit_event(
            tenant=request.tenant,
            action="crm.task.completed",
            resource_type="crm_task",
            resource_id=task.pk,
            actor=request.user,
            metadata={"title": task.title},
            request=request,
        )
        return Response(CRMTaskSerializer(task, context={"request": request}).data)


class CRMNoteViewSet(viewsets.ModelViewSet):
    """Notes pinned or attached to Contacts, Companies, Leads, or Deals."""

    serializer_class = CRMNoteSerializer
    permission_classes = [CRMResourcePermission]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = CRMNoteFilter
    search_fields = ["content"]
    ordering_fields = ["is_pinned", "created_at"]
    ordering = ["-is_pinned", "-created_at"]

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if not tenant:
            return CRMNote.objects.none()
        return CRMNote.objects.using(tenant.database_alias).all()

    def perform_create(self, serializer):
        note = serializer.save(author_id=self.request.user.pk)
        log_audit_event(
            tenant=self.request.tenant,
            action="crm.note.created",
            resource_type="crm_note",
            resource_id=note.pk,
            actor=self.request.user,
            metadata={"is_pinned": note.is_pinned},
            request=self.request,
        )


class CRMTimelineView(APIView):
    """Aggregates Activities, Notes, Tasks, and Audit events for a single CRM record."""

    permission_classes = [CRMResourcePermission]

    def get(self, request):
        entity_type = (request.query_params.get("entity_type") or "").strip().lower()
        entity_id = request.query_params.get("entity_id")
        valid_fields = {
            "contact": (Contact, "contact"),
            "company": (Company, "company"),
            "lead": (Lead, "lead"),
            "deal": (Deal, "deal"),
        }
        if entity_type not in valid_fields or not entity_id:
            raise ValidationError(
                {"detail": "Provide entity_type (contact|company|lead|deal) and entity_id."}
            )
        try:
            entity_pk = int(entity_id)
        except ValueError as exc:
            raise ValidationError({"entity_id": "Invalid entity ID."}) from exc

        tenant_db = request.tenant.database_alias
        model_cls, field_name = valid_fields[entity_type]
        if not model_cls.objects.using(tenant_db).filter(pk=entity_pk).exists():
            raise ValidationError({"entity_id": f"{entity_type.title()} not found."})

        flt = {field_name: entity_pk}
        activities = list(Activity.objects.using(tenant_db).filter(**flt))
        notes = list(CRMNote.objects.using(tenant_db).filter(**flt))
        tasks = list(CRMTask.objects.using(tenant_db).filter(**flt))
        audits = list(
            AuditLog.objects.using("default")
            .filter(tenant=request.tenant, resource_type=entity_type, resource_id=str(entity_pk))
            .select_related("actor")
            .order_by("-created_at")[:20]
        )

        act_data = ActivitySerializer(activities, many=True, context={"request": request}).data
        note_data = CRMNoteSerializer(notes, many=True, context={"request": request}).data
        task_data = CRMTaskSerializer(tasks, many=True, context={"request": request}).data

        timeline = []
        for item in act_data:
            timeline.append(
                {
                    "item_type": "activity",
                    "timestamp": item.get("scheduled_at") or item.get("created_at"),
                    "data": item,
                }
            )
        for item in note_data:
            timeline.append(
                {
                    "item_type": "note",
                    "timestamp": item.get("created_at"),
                    "data": item,
                }
            )
        for item in task_data:
            timeline.append(
                {
                    "item_type": "task",
                    "timestamp": item.get("due_at") or item.get("created_at"),
                    "data": item,
                }
            )
        for log in audits:
            timeline.append(
                {
                    "item_type": "audit",
                    "timestamp": log.created_at.isoformat(),
                    "data": {
                        "id": log.pk,
                        "action": log.action,
                        "actor": log.actor.username if log.actor else "System",
                        "metadata": log.metadata,
                    },
                }
            )

        timeline.sort(key=lambda row: row["timestamp"] or "", reverse=True)
        return Response({"results": timeline})


class CustomFieldDefinitionViewSet(viewsets.ModelViewSet):
    """Manage tenant-defined custom fields for Contacts, Companies, Leads, and Deals."""

    serializer_class = CustomFieldDefinitionSerializer
    permission_classes = [CRMAdminPermission]
    filter_backends = [DjangoFilterBackend]
    filterset_class = CustomFieldDefinitionFilter
    pagination_class = None

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if not tenant:
            return CustomFieldDefinition.objects.none()
        return CustomFieldDefinition.objects.using(tenant.database_alias).all()

    def perform_create(self, serializer):
        defn = serializer.save()
        log_audit_event(
            tenant=self.request.tenant,
            action="crm.custom_field.created",
            resource_type="custom_field",
            resource_id=defn.pk,
            actor=self.request.user,
            metadata={"entity_type": defn.entity_type, "key": defn.key},
            request=self.request,
        )

    def perform_update(self, serializer):
        defn = serializer.save()
        log_audit_event(
            tenant=self.request.tenant,
            action="crm.custom_field.updated",
            resource_type="custom_field",
            resource_id=defn.pk,
            actor=self.request.user,
            metadata={"entity_type": defn.entity_type, "key": defn.key},
            request=self.request,
        )


class CRMExportView(APIView):
    """Sanitized CSV export for Contacts, Companies, Leads, and Deals."""

    permission_classes = [CRMResourcePermission]

    def get(self, request, entity: str):
        tenant_db = request.tenant.database_alias
        q = (request.query_params.get("search") or "").strip()

        if entity == "contacts":
            qs = Contact.objects.using(tenant_db).select_related("company_profile").filter(
                is_archived=False
            )
            if q:
                qs = qs.filter(
                    Q(first_name__icontains=q)
                    | Q(last_name__icontains=q)
                    | Q(email__icontains=q)
                    | Q(company__icontains=q)
                )
            headers = [
                "id",
                "first_name",
                "last_name",
                "email",
                "phone",
                "company",
                "job_title",
                "lifecycle_stage",
                "lead_source",
                "created_at",
            ]
            rows = [
                [
                    c.pk,
                    c.first_name,
                    c.last_name,
                    c.email,
                    c.phone,
                    c.company_profile.name if c.company_profile else c.company,
                    c.job_title,
                    c.lifecycle_stage,
                    c.lead_source,
                    c.created_at.isoformat(),
                ]
                for c in qs.order_by("-created_at")
            ]
        elif entity == "companies":
            qs = Company.objects.using(tenant_db).filter(is_archived=False)
            if q:
                qs = qs.filter(
                    Q(name__icontains=q) | Q(domain__icontains=q) | Q(industry__icontains=q)
                )
            headers = [
                "id",
                "name",
                "domain",
                "industry",
                "company_size",
                "phone",
                "email",
                "annual_revenue",
                "city",
                "country",
            ]
            rows = [
                [
                    c.pk,
                    c.name,
                    c.domain,
                    c.industry,
                    c.company_size,
                    c.phone,
                    c.email,
                    str(c.annual_revenue) if c.annual_revenue is not None else "",
                    c.city,
                    c.country,
                ]
                for c in qs.order_by("name")
            ]
        elif entity == "leads":
            qs = Lead.objects.using(tenant_db).all()
            if q:
                qs = qs.filter(
                    Q(first_name__icontains=q)
                    | Q(last_name__icontains=q)
                    | Q(email__icontains=q)
                    | Q(company_name__icontains=q)
                )
            headers = [
                "id",
                "first_name",
                "last_name",
                "email",
                "phone",
                "company_name",
                "status",
                "source",
                "score",
                "estimated_value",
            ]
            rows = [
                [
                    item.pk,
                    item.first_name,
                    item.last_name,
                    item.email,
                    item.phone,
                    item.company_name,
                    item.status,
                    item.source,
                    item.score,
                    str(item.estimated_value) if item.estimated_value is not None else "",
                ]
                for item in qs.order_by("-created_at")
            ]
        elif entity == "deals":
            qs = Deal.objects.using(tenant_db).select_related("stage", "company").filter(
                is_archived=False
            )
            if q:
                qs = qs.filter(Q(title__icontains=q) | Q(company__name__icontains=q))
            headers = [
                "id",
                "title",
                "company",
                "stage",
                "amount",
                "currency",
                "probability",
                "expected_close_date",
                "actual_close_date",
            ]
            rows = [
                [
                    d.pk,
                    d.title,
                    d.company.name if d.company else "",
                    d.stage.name,
                    str(d.amount),
                    d.currency,
                    d.probability,
                    d.expected_close_date.isoformat() if d.expected_close_date else "",
                    d.actual_close_date.isoformat() if d.actual_close_date else "",
                ]
                for d in qs.order_by("-created_at")
            ]
        else:
            raise ValidationError({"entity": "Export supports contacts, companies, leads, deals."})

        log_audit_event(
            tenant=request.tenant,
            action="crm.export.downloaded",
            resource_type=entity,
            resource_id="",
            actor=request.user,
            metadata={"row_count": len(rows)},
            request=request,
        )
        return stream_csv_response(f"saasforge-{entity}.csv", headers, rows)


class CRMImportView(APIView):
    """Transactional CSV import with dry-run validation preview for Contacts and Leads."""

    permission_classes = [CRMResourcePermission]

    def post(self, request, entity: str):
        if entity not in {"contacts", "leads"}:
            raise ValidationError({"entity": "Import supports contacts or leads."})
        raw_dry_run = request.query_params.get("dry_run") or request.data.get("dry_run", False)
        dry_run = str(raw_dry_run).lower() in {"1", "true", "yes"}
        rows = parse_csv_input(request)
        if entity == "contacts":
            result = import_contacts_csv(
                rows,
                request.tenant,
                request.user,
                dry_run=dry_run,
                request=request,
            )
        else:
            result = import_leads_csv(
                rows,
                request.tenant,
                request.user,
                dry_run=dry_run,
                request=request,
            )
        return Response(result, status=status.HTTP_200_OK)


class CRMDashboardView(APIView):
    """Real-time CRM overview metrics, pipeline breakdown, upcoming work, and recent logs."""

    permission_classes = [CRMResourcePermission]

    def get(self, request):
        tenant = request.tenant
        tenant_db = tenant.database_alias
        crm_settings = ensure_crm_settings(tenant_db)
        stages = [s for s in ensure_default_pipeline_stages(tenant_db) if s.is_active]

        contacts_count = Contact.objects.using(tenant_db).filter(is_archived=False).count()
        companies_count = Company.objects.using(tenant_db).filter(is_archived=False).count()
        leads_qs = Lead.objects.using(tenant_db).all()
        total_leads = leads_qs.count()
        converted_leads = leads_qs.filter(status=Lead.Status.CONVERTED).count()

        deals = list(
            Deal.objects.using(tenant_db)
            .filter(is_archived=False)
            .select_related("stage")
        )
        open_deals = [d for d in deals if d.stage.stage_type == PipelineStage.StageType.OPEN]
        won_deals = [d for d in deals if d.stage.stage_type == PipelineStage.StageType.WON]
        lost_deals = [d for d in deals if d.stage.stage_type == PipelineStage.StageType.LOST]

        won_revenue = sum((d.amount for d in won_deals), Decimal("0.00"))
        open_pipeline_value = sum((d.amount for d in open_deals), Decimal("0.00"))
        weighted_forecast = sum((d.weighted_value for d in open_deals), Decimal("0.00"))
        closed_count = len(won_deals) + len(lost_deals)
        deal_win_rate = round((len(won_deals) / closed_count) * 100, 1) if closed_count else 0.0
        lead_conv_rate = round((converted_leads / total_leads) * 100, 1) if total_leads else 0.0
        avg_deal_size = (
            (sum((d.amount for d in deals), Decimal("0.00")) / len(deals)).quantize(Decimal("0.01"))
            if deals
            else Decimal("0.00")
        )

        deals_by_stage: dict[int, list[Deal]] = defaultdict(list)
        for d in deals:
            deals_by_stage[d.stage_id].append(d)

        pipeline_stages = []
        for s in stages:
            s_deals = deals_by_stage.get(s.pk, [])
            s_total = sum((d.amount for d in s_deals), Decimal("0.00"))
            s_weighted = sum((d.weighted_value for d in s_deals), Decimal("0.00"))
            pipeline_stages.append(
                {
                    "id": s.pk,
                    "name": s.name,
                    "slug": s.slug,
                    "stage_type": s.stage_type,
                    "color": s.color,
                    "count": len(s_deals),
                    "total_value": f"{s_total:.2f}",
                    "weighted_value": f"{s_weighted:.2f}",
                }
            )

        now = timezone.now()
        upcoming_acts = list(
            Activity.objects.using(tenant_db)
            .filter(status=Activity.Status.SCHEDULED, scheduled_at__gte=now)
            .order_by("scheduled_at")[:8]
        )
        overdue_tasks_count = (
            CRMTask.objects.using(tenant_db)
            .filter(due_at__lt=now)
            .exclude(status__in=[CRMTask.Status.COMPLETED, CRMTask.Status.CANCELED])
            .count()
        )
        upcoming_tasks = list(
            CRMTask.objects.using(tenant_db)
            .exclude(status__in=[CRMTask.Status.COMPLETED, CRMTask.Status.CANCELED])
            .order_by("due_at", "-created_at")[:8]
        )
        recent_logs = list(
            AuditLog.objects.using("default")
            .filter(tenant=tenant)
            .select_related("actor")
            .order_by("-created_at")[:8]
        )

        usage = {}
        try:
            sub = get_current_subscription(tenant)
            usage = get_usage(sub, tenant_db)
        except Exception:
            usage = {}

        return Response(
            {
                "counts": {
                    "contacts": contacts_count,
                    "companies": companies_count,
                    "leads": total_leads,
                    "open_deals": len(open_deals),
                    "won_deals": len(won_deals),
                    "lost_deals": len(lost_deals),
                    "overdue_tasks": overdue_tasks_count,
                },
                "revenue": {
                    "won_revenue": f"{won_revenue:.2f}",
                    "open_pipeline_value": f"{open_pipeline_value:.2f}",
                    "weighted_forecast": f"{weighted_forecast:.2f}",
                    "average_deal_size": f"{avg_deal_size:.2f}",
                    "currency": crm_settings.default_currency,
                },
                "conversion": {
                    "total_leads": total_leads,
                    "converted_leads": converted_leads,
                    "lead_conversion_rate": lead_conv_rate,
                    "deal_win_rate": deal_win_rate,
                },
                "pipeline_stages": pipeline_stages,
                "upcoming_activities": ActivitySerializer(
                    upcoming_acts, many=True, context={"request": request}
                ).data,
                "upcoming_tasks": CRMTaskSerializer(
                    upcoming_tasks, many=True, context={"request": request}
                ).data,
                "recent_updates": [
                    {
                        "id": log.pk,
                        "action": log.action,
                        "actor": log.actor.username if log.actor else "System",
                        "resource_type": log.resource_type,
                        "resource_id": log.resource_id,
                        "metadata": log.metadata,
                        "created_at": log.created_at.isoformat(),
                    }
                    for log in recent_logs
                ],
                "usage": usage,
            }
        )


class CRMReportsView(APIView):
    """Sales velocity, revenue trend, lead attribution, and team leaderboard analytics."""

    permission_classes = [CRMResourcePermission]

    def _parse_date(self, raw: str | None, field: str) -> date | None:
        if not raw:
            return None
        try:
            return date.fromisoformat(raw.strip())
        except ValueError as exc:
            raise ValidationError({field: "Use YYYY-MM-DD format."}) from exc

    def get(self, request):
        tenant_db = request.tenant.database_alias
        date_from = self._parse_date(request.query_params.get("date_from"), "date_from")
        date_to = self._parse_date(request.query_params.get("date_to"), "date_to")
        owner_param = request.query_params.get("owner_id")

        deals_qs = Deal.objects.using(tenant_db).filter(is_archived=False).select_related("stage")
        leads_qs = Lead.objects.using(tenant_db).all()
        acts_qs = Activity.objects.using(tenant_db).filter(status=Activity.Status.COMPLETED)

        if date_from:
            deals_qs = deals_qs.filter(created_at__date__gte=date_from)
            leads_qs = leads_qs.filter(created_at__date__gte=date_from)
            acts_qs = acts_qs.filter(created_at__date__gte=date_from)
        if date_to:
            deals_qs = deals_qs.filter(created_at__date__lte=date_to)
            leads_qs = leads_qs.filter(created_at__date__lte=date_to)
            acts_qs = acts_qs.filter(created_at__date__lte=date_to)
        if owner_param:
            try:
                owner_id = int(owner_param)
            except ValueError as exc:
                raise ValidationError({"owner_id": "owner_id must be an integer."}) from exc
            deals_qs = deals_qs.filter(owner_id=owner_id)
            leads_qs = leads_qs.filter(owner_id=owner_id)
            acts_qs = acts_qs.filter(owner_id=owner_id)

        deals = list(deals_qs)
        leads = list(leads_qs)
        acts = list(acts_qs)

        # Revenue by month (Won deals)
        monthly_map: dict[str, dict[str, Any]] = {}
        for d in deals:
            if d.stage.stage_type == PipelineStage.StageType.WON:
                dt = d.actual_close_date or d.created_at.date()
                key = dt.strftime("%Y-%m")
                entry = monthly_map.setdefault(
                    key, {"month": key, "won_revenue": Decimal("0.00"), "deal_count": 0}
                )
                entry["won_revenue"] += d.amount
                entry["deal_count"] += 1
        revenue_by_month = [
            {
                "month": row["month"],
                "won_revenue": f"{row['won_revenue']:.2f}",
                "deal_count": row["deal_count"],
            }
            for row in sorted(monthly_map.values(), key=lambda x: x["month"])
        ]

        # Leads by source & status
        source_map: dict[str, dict[str, Any]] = {}
        status_counts: dict[str, int] = defaultdict(int)
        for lead in leads:
            status_counts[lead.status] += 1
            src = source_map.setdefault(
                lead.source,
                {"source": lead.source, "total": 0, "converted": 0, "avg_score_sum": 0},
            )
            src["total"] += 1
            src["avg_score_sum"] += lead.score
            if lead.status == Lead.Status.CONVERTED:
                src["converted"] += 1

        leads_by_source = [
            {
                "source": row["source"],
                "total": row["total"],
                "converted": row["converted"],
                "conversion_rate": round((row["converted"] / row["total"]) * 100, 1)
                if row["total"]
                else 0.0,
                "avg_score": round(row["avg_score_sum"] / row["total"], 1)
                if row["total"]
                else 0.0,
            }
            for row in sorted(source_map.values(), key=lambda x: -x["total"])
        ]

        # Deals by stage
        stage_map: dict[int, dict[str, Any]] = {}
        for s in ensure_default_pipeline_stages(tenant_db):
            if s.is_active:
                stage_map[s.pk] = {
                    "stage": s.name,
                    "stage_type": s.stage_type,
                    "color": s.color,
                    "count": 0,
                    "total_value": Decimal("0.00"),
                }
        for d in deals:
            if d.stage_id in stage_map:
                stage_map[d.stage_id]["count"] += 1
                stage_map[d.stage_id]["total_value"] += d.amount
        deals_by_stage = [
            {
                **row,
                "total_value": f"{row['total_value']:.2f}",
            }
            for row in stage_map.values()
        ]

        # Team performance leaderboard
        user_ids = {d.owner_id for d in deals} | {a.owner_id for a in acts}
        users_map = resolve_central_users_map(user_ids)
        perf_map: dict[int, dict[str, Any]] = {}
        for uid in user_ids:
            default_user = {"id": uid, "username": f"User #{uid}", "full_name": f"User #{uid}"}
            u = users_map.get(uid, default_user)
            perf_map[uid] = {
                "user": u,
                "won_deals": 0,
                "won_value": Decimal("0.00"),
                "open_value": Decimal("0.00"),
                "completed_activities": 0,
            }
        for d in deals:
            p = perf_map[d.owner_id]
            if d.stage.stage_type == PipelineStage.StageType.WON:
                p["won_deals"] += 1
                p["won_value"] += d.amount
            elif d.stage.stage_type == PipelineStage.StageType.OPEN:
                p["open_value"] += d.amount
        for a in acts:
            perf_map[a.owner_id]["completed_activities"] += 1

        team_performance = [
            {
                "user": row["user"],
                "won_deals": row["won_deals"],
                "won_value": f"{row['won_value']:.2f}",
                "open_value": f"{row['open_value']:.2f}",
                "completed_activities": row["completed_activities"],
            }
            for row in sorted(perf_map.values(), key=lambda r: r["won_value"], reverse=True)
        ]

        return Response(
            {
                "revenue_by_month": revenue_by_month,
                "leads_by_source": leads_by_source,
                "leads_by_status": dict(status_counts),
                "deals_by_stage": deals_by_stage,
                "team_performance": team_performance,
            }
        )


class CRMSearchView(APIView):
    """Unified global search across Contacts, Companies, Leads, Deals, and Tasks."""

    permission_classes = [CRMResourcePermission]

    def get(self, request):
        q = (request.query_params.get("q") or "").strip()
        if len(q) < 1:
            return Response(
                {"contacts": [], "companies": [], "leads": [], "deals": [], "tasks": []}
            )

        tenant_db = request.tenant.database_alias
        contacts = list(
            Contact.objects.using(tenant_db)
            .filter(is_archived=False)
            .filter(
                Q(first_name__icontains=q)
                | Q(last_name__icontains=q)
                | Q(email__icontains=q)
                | Q(company__icontains=q)
            )[:6]
        )
        companies = list(
            Company.objects.using(tenant_db)
            .filter(is_archived=False)
            .filter(Q(name__icontains=q) | Q(domain__icontains=q) | Q(industry__icontains=q))[:6]
        )
        leads = list(
            Lead.objects.using(tenant_db)
            .filter(
                Q(first_name__icontains=q)
                | Q(last_name__icontains=q)
                | Q(email__icontains=q)
                | Q(company_name__icontains=q)
            )[:6]
        )
        deals = list(
            Deal.objects.using(tenant_db)
            .filter(is_archived=False, title__icontains=q)
            .select_related("stage")[:6]
        )
        tasks = list(CRMTask.objects.using(tenant_db).filter(title__icontains=q)[:6])

        return Response(
            {
                "contacts": [
                    {
                        "id": c.pk,
                        "title": f"{c.first_name} {c.last_name}".strip(),
                        "subtitle": c.email or c.company,
                    }
                    for c in contacts
                ],
                "companies": [
                    {"id": c.pk, "title": c.name, "subtitle": c.domain or c.industry}
                    for c in companies
                ],
                "leads": [
                    {
                        "id": item.pk,
                        "title": f"{item.first_name} {item.last_name}".strip(),
                        "subtitle": item.company_name or item.email,
                    }
                    for item in leads
                ],
                "deals": [
                    {
                        "id": d.pk,
                        "title": d.title,
                        "subtitle": f"{d.stage.name} · {d.currency} {d.amount}",
                    }
                    for d in deals
                ],
                "tasks": [
                    {"id": t.pk, "title": t.title, "subtitle": f"{t.priority} · {t.status}"}
                    for t in tasks
                ],
            }
        )


class CRMChatView(APIView):
    """Tenant-isolated conversational CRM assistant handling queries and actions."""

    permission_classes = [CRMChatPermission]

    @extend_schema(request=CRMChatInputSerializer, responses=CRMChatMessageSerializer)
    def post(self, request):
        ser = CRMChatInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        message_text = ser.validated_data["message"]
        tenant_db = request.tenant.database_alias

        user_msg = CRMChatMessage.objects.using(tenant_db).create(
            user_id=request.user.pk,
            role=CRMChatMessage.Role.USER,
            content=message_text,
        )
        assistant = CRMChatbotService(
            tenant=request.tenant,
            user=request.user,
            membership=request.membership,
            request=request,
        )
        result = assistant.process(message_text)
        bot_msg = CRMChatMessage.objects.using(tenant_db).create(
            user_id=request.user.pk,
            role=CRMChatMessage.Role.ASSISTANT,
            content=result["reply"],
            intent=result["intent"],
            cards=result.get("cards", []),
            mutated=bool(result.get("mutated", False)),
        )
        return Response(
            {
                "user_message": CRMChatMessageSerializer(user_msg).data,
                "assistant_message": CRMChatMessageSerializer(bot_msg).data,
                "reply": result["reply"],
                "intent": result["intent"],
                "mutated": result.get("mutated", False),
                "cards": result.get("cards", []),
                "suggestions": result.get("suggestions", []),
            },
            status=status.HTTP_200_OK,
        )


class CRMChatHistoryView(APIView):
    """Retrieve or clear the current user's CRM chatbot thread in this organization."""

    permission_classes = [CRMResourcePermission]

    def get(self, request):
        tenant_db = request.tenant.database_alias
        msgs = list(
            CRMChatMessage.objects.using(tenant_db)
            .filter(user_id=request.user.pk)
            .order_by("created_at", "id")[:80]
        )
        return Response(
            {
                "messages": CRMChatMessageSerializer(msgs, many=True).data,
                "suggestions": CRMChatbotService.DEFAULT_SUGGESTIONS,
            }
        )

    def delete(self, request):
        tenant_db = request.tenant.database_alias
        deleted, _ = (
            CRMChatMessage.objects.using(tenant_db).filter(user_id=request.user.pk).delete()
        )
        return Response({"cleared": deleted}, status=status.HTTP_200_OK)
