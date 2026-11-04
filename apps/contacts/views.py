from rest_framework import viewsets
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated

from apps.contacts.models import Contact
from apps.contacts.serializers import ContactSerializer
from apps.subscriptions.quota import quota_registry
from apps.subscriptions.services import get_current_subscription
from apps.tenants.audit import log_audit_event
from apps.tenants.models import Membership


class ContactViewSet(viewsets.ModelViewSet):
    serializer_class = ContactSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if not tenant:
            return Contact.objects.none()
        alias = tenant.database_alias
        return Contact.objects.using(alias).all()

    def _get_user_membership(self):
        tenant = getattr(self.request, "tenant", None)
        if not tenant:
            raise PermissionDenied("Organization context required.")
        membership = Membership.objects.using("default").filter(
            tenant=tenant,
            user=self.request.user,
        ).first()
        if not membership:
            raise PermissionDenied("You are not a member of this organization.")
        return membership

    def check_permissions(self, request):
        super().check_permissions(request)
        membership = self._get_user_membership()
        if request.method not in ["GET", "HEAD", "OPTIONS"]:
            if membership.role == Membership.Role.VIEWER:
                raise PermissionDenied("Viewers cannot modify contacts.")

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if not tenant:
            raise PermissionDenied("Organization context required.")
        alias = tenant.database_alias

        # Enforce quota via the decoupled Quota Engine
        subscription = get_current_subscription(tenant)
        quota_registry.enforce(subscription, "contacts", tenant_database=alias)

        contact = serializer.save(owner_id=self.request.user.pk)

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
        tenant = getattr(self.request, "tenant", None)
        contact = serializer.save()
        if tenant:
            log_audit_event(
                tenant=tenant,
                action="contact.updated",
                resource_type="contact",
                resource_id=contact.pk,
                actor=self.request.user,
                metadata={"contact_email": contact.email, "name": str(contact)},
                request=self.request,
            )

    def perform_destroy(self, instance):
        tenant = getattr(self.request, "tenant", None)
        contact_id = instance.pk
        contact_name = str(instance)
        instance.delete()
        if tenant:
            log_audit_event(
                tenant=tenant,
                action="contact.deleted",
                resource_type="contact",
                resource_id=contact_id,
                actor=self.request.user,
                metadata={"name": contact_name},
                request=self.request,
            )
