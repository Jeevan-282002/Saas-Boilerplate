from django.db import connections, transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import PermissionDenied
from rest_framework.generics import ListAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.subscriptions.models import Plan, Subscription
from apps.subscriptions.permissions import CurrentOrganizationAdmin, CurrentOrganizationMember
from apps.subscriptions.serializers import (
    CancelSubscriptionSerializer,
    ChangePlanSerializer,
    PlanSerializer,
    SubscriptionSerializer,
    SubscriptionUsageSerializer,
)
from apps.subscriptions.services import (
    cancel_subscription,
    get_current_subscription,
    get_subscription_for_tenant,
    get_usage,
)
from apps.tenants.audit import log_audit_event


class PlanListView(ListAPIView):
    queryset = Plan.objects.filter(is_active=True)
    serializer_class = PlanSerializer
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "subscription_read"


class CurrentSubscriptionView(APIView):
    permission_classes = [IsAuthenticated, CurrentOrganizationMember]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "subscription_read"

    @extend_schema(responses=SubscriptionSerializer)
    def get(self, request):
        subscription = get_subscription_for_tenant(request.tenant)
        return Response(SubscriptionSerializer(subscription).data)


class SubscriptionUsageView(APIView):
    permission_classes = [IsAuthenticated, CurrentOrganizationMember]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "subscription_read"

    @extend_schema(responses=SubscriptionUsageSerializer)
    def get(self, request):
        subscription = get_current_subscription(request.tenant)
        if subscription.tenant.database_alias not in connections.databases:
            raise PermissionDenied("The selected tenant database is not configured.")
        return Response(get_usage(subscription, subscription.tenant.database_alias))


class CancelSubscriptionView(APIView):
    permission_classes = [IsAuthenticated, CurrentOrganizationAdmin]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "subscription_read"

    @extend_schema(
        request=CancelSubscriptionSerializer,
        responses=SubscriptionSerializer,
    )
    def post(self, request):
        serializer = CancelSubscriptionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        subscription = get_subscription_for_tenant(request.tenant)
        subscription = cancel_subscription(
            subscription,
            immediately=serializer.validated_data["immediately"],
        )
        return Response(
            SubscriptionSerializer(subscription).data,
            status=status.HTTP_200_OK,
        )


class ChangePlanView(APIView):
    permission_classes = [IsAuthenticated, CurrentOrganizationAdmin]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "subscription_read"

    @extend_schema(
        request=ChangePlanSerializer,
        responses=SubscriptionSerializer,
    )
    def post(self, request):
        serializer = ChangePlanSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        plan_code = serializer.validated_data["plan_code"]

        try:
            new_plan = Plan.objects.using("default").get(code=plan_code, is_active=True)
        except Plan.DoesNotExist:
            return Response(
                {"detail": f"Plan with code '{plan_code}' not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        subscription = get_subscription_for_tenant(request.tenant)
        old_plan = subscription.plan

        with transaction.atomic(using="default"):
            subscription.plan = new_plan
            subscription.status = Subscription.Status.ACTIVE
            subscription.starts_at = timezone.now()
            subscription.save(using="default", update_fields=["plan", "status", "starts_at"])

            log_audit_event(
                tenant=request.tenant,
                action="subscription.plan_changed",
                resource_type="subscription",
                resource_id=subscription.pk,
                actor=request.user,
                metadata={"from_plan": old_plan.code, "to_plan": new_plan.code},
                request=request,
            )

        return Response(SubscriptionSerializer(subscription).data, status=status.HTTP_200_OK)
