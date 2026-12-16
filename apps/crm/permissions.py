from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import SAFE_METHODS, BasePermission

from apps.subscriptions.quota import quota_registry
from apps.subscriptions.services import get_current_subscription
from apps.tenants.models import Membership, Tenant


class _BaseCRMPermission(BasePermission):
    message = "Select an active, fully provisioned organization."
    admin_only_write = False

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False

        tenant = getattr(request, "tenant", None)
        if not (
            tenant
            and tenant.is_active
            and tenant.provisioning_status == Tenant.ProvisioningStatus.READY
        ):
            return False

        membership = (
            Membership.objects.using("default")
            .filter(user_id=request.user.pk, tenant_id=tenant.pk)
            .first()
        )
        if not membership:
            raise PermissionDenied("You are not a member of the selected organization.")

        request.membership = membership
        request.tenant_db = tenant.database_alias

        if request.method not in SAFE_METHODS:
            if membership.role == Membership.Role.VIEWER:
                raise PermissionDenied("Viewers have read-only access.")
            if self.admin_only_write and membership.role not in {
                Membership.Role.OWNER,
                Membership.Role.ADMIN,
            }:
                raise PermissionDenied(
                    "Only organization admins or owners can modify CRM configuration."
                )

        return True


class CRMResourcePermission(_BaseCRMPermission):
    """Allow all org members to read CRM data and non-viewers to mutate records."""

    admin_only_write = False


class CRMAdminPermission(_BaseCRMPermission):
    """Allow all org members to read config, restricting writes to OWNER and ADMIN."""

    admin_only_write = True


class CRMChatPermission(_BaseCRMPermission):
    """Allow any authenticated org member (including Viewer) to query the CRM assistant."""

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        tenant = getattr(request, "tenant", None)
        if not (
            tenant
            and tenant.is_active
            and tenant.provisioning_status == Tenant.ProvisioningStatus.READY
        ):
            return False
        membership = (
            Membership.objects.using("default")
            .filter(user_id=request.user.pk, tenant_id=tenant.pk)
            .first()
        )
        if not membership:
            raise PermissionDenied("You are not a member of the selected organization.")
        request.membership = membership
        request.tenant_db = tenant.database_alias
        return True


def validate_org_member_id(tenant, user_id, field_name: str = "owner_id") -> int | None:
    """Ensure a user ID referenced on a tenant record is a member of the current organization."""
    if user_id is None:
        return None
    exists = (
        Membership.objects.using("default")
        .filter(tenant_id=tenant.pk, user_id=user_id)
        .exists()
    )
    if not exists:
        raise ValidationError(
            {field_name: "Selected user is not an active member of this organization."}
        )
    return int(user_id)


def enforce_crm_quota(tenant, resource_name: str, increment: int = 1) -> None:
    """Enforce subscription quota for a CRM resource inside the tenant database."""
    subscription = get_current_subscription(tenant)
    quota_registry.enforce(
        subscription,
        resource_name,
        increment=increment,
        tenant_database=tenant.database_alias,
    )
