from datetime import timedelta

import django_filters
from django.utils import timezone

from apps.contacts.models import Contact
from apps.crm.models import (
    Activity,
    Company,
    CRMNote,
    CRMTask,
    CustomFieldDefinition,
    Deal,
    Lead,
)


class CompanyFilter(django_filters.FilterSet):
    class Meta:
        model = Company
        fields = ["industry", "company_size", "owner_id", "is_archived"]


class CRMContactFilter(django_filters.FilterSet):
    class Meta:
        model = Contact
        fields = ["company_profile", "lifecycle_stage", "lead_source", "owner_id", "is_archived"]


class LeadFilter(django_filters.FilterSet):
    score__gte = django_filters.NumberFilter(field_name="score", lookup_expr="gte")
    score__lte = django_filters.NumberFilter(field_name="score", lookup_expr="lte")

    class Meta:
        model = Lead
        fields = ["status", "source", "owner_id", "assigned_to_id"]


class DealFilter(django_filters.FilterSet):
    stage_type = django_filters.CharFilter(field_name="stage__stage_type")
    expected_close_date__gte = django_filters.DateFilter(
        field_name="expected_close_date",
        lookup_expr="gte",
    )
    expected_close_date__lte = django_filters.DateFilter(
        field_name="expected_close_date",
        lookup_expr="lte",
    )

    class Meta:
        model = Deal
        fields = [
            "stage",
            "company",
            "primary_contact",
            "owner_id",
            "assigned_to_id",
            "is_archived",
        ]


class ActivityFilter(django_filters.FilterSet):
    upcoming = django_filters.BooleanFilter(method="filter_upcoming")

    class Meta:
        model = Activity
        fields = [
            "activity_type",
            "status",
            "contact",
            "company",
            "lead",
            "deal",
            "owner_id",
            "assigned_to_id",
        ]

    def filter_upcoming(self, queryset, name, value):
        if value:
            return queryset.filter(
                status=Activity.Status.SCHEDULED,
                scheduled_at__gte=timezone.now(),
            )
        return queryset


class CRMTaskFilter(django_filters.FilterSet):
    overdue = django_filters.BooleanFilter(method="filter_overdue")
    due_today = django_filters.BooleanFilter(method="filter_due_today")

    class Meta:
        model = CRMTask
        fields = [
            "status",
            "priority",
            "assigned_to_id",
            "owner_id",
            "contact",
            "company",
            "lead",
            "deal",
        ]

    def filter_overdue(self, queryset, name, value):
        if value:
            return queryset.filter(
                due_at__lt=timezone.now(),
            ).exclude(status__in=[CRMTask.Status.COMPLETED, CRMTask.Status.CANCELED])
        return queryset

    def filter_due_today(self, queryset, name, value):
        if value:
            start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
            end = start + timedelta(days=1)
            return queryset.filter(due_at__gte=start, due_at__lt=end)
        return queryset


class CRMNoteFilter(django_filters.FilterSet):
    class Meta:
        model = CRMNote
        fields = ["contact", "company", "lead", "deal", "is_pinned", "author_id"]


class CustomFieldDefinitionFilter(django_filters.FilterSet):
    class Meta:
        model = CustomFieldDefinition
        fields = ["entity_type", "field_type", "is_active", "is_required"]
