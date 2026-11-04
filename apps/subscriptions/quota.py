from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from rest_framework.exceptions import PermissionDenied


@dataclass(frozen=True)
class QuotaResource:
    name: str
    counter: Callable[[Any, str], int]
    limit_key: str
    display_name: str


class QuotaRegistry:
    def __init__(self) -> None:
        self._resources: dict[str, QuotaResource] = {}

    def register(
        self,
        name: str,
        counter: Callable[[Any, str], int],
        limit_key: str | None = None,
        display_name: str | None = None,
    ) -> None:
        """Register a quota-tracked resource with its usage counter."""
        self._resources[name] = QuotaResource(
            name=name,
            counter=counter,
            limit_key=limit_key or name,
            display_name=display_name or name.replace("_", " ").title(),
        )

    def unregister(self, name: str) -> None:
        """Unregister a quota-tracked resource."""
        self._resources.pop(name, None)

    def is_registered(self, name: str) -> bool:
        return name in self._resources

    def get_limit(self, subscription: Any, name: str) -> int | None:
        """Extract the numeric limit for this resource from the subscription plan."""
        resource = self._resources.get(name)
        if not resource:
            return None
        if name == "users":
            return getattr(subscription.plan, "user_limit", None)
        usage_limits = getattr(subscription.plan, "usage_limits", {}) or {}
        return usage_limits.get(resource.limit_key)

    def get_usage(
        self,
        subscription: Any,
        name: str,
        tenant_database: str = "default",
    ) -> dict[str, Any]:
        """Compute used, limit, and remaining capacity for a single resource."""
        resource = self._resources.get(name)
        if not resource:
            raise ValueError(f"Unknown quota resource: {name!r}")
        used = resource.counter(subscription, tenant_database)
        limit = self.get_limit(subscription, name)
        remaining = None if limit is None else max(limit - used, 0)
        return {
            "used": used,
            "limit": limit,
            "remaining": remaining,
        }

    def get_all_usage(
        self,
        subscription: Any,
        tenant_database: str = "default",
    ) -> dict[str, dict[str, Any]]:
        """Compute usage dictionary across all registered resources."""
        usage: dict[str, dict[str, Any]] = {}
        for name in self._resources:
            try:
                usage[name] = self.get_usage(subscription, name, tenant_database=tenant_database)
            except Exception:
                usage[name] = {
                    "used": 0,
                    "limit": self.get_limit(subscription, name),
                    "remaining": None,
                }
        return usage

    def check_quota(
        self,
        subscription: Any,
        name: str,
        increment: int = 1,
        tenant_database: str = "default",
    ) -> bool:
        """Return True if incrementing would not exceed the plan limit."""
        limit = self.get_limit(subscription, name)
        if limit is None:
            return True
        resource = self._resources.get(name)
        if not resource:
            return True
        current_used = resource.counter(subscription, tenant_database)
        return (current_used + increment) <= limit

    def enforce(
        self,
        subscription: Any,
        name: str,
        increment: int = 1,
        tenant_database: str = "default",
    ) -> None:
        """Raise PermissionDenied if the requested allocation exceeds quota."""
        limit = self.get_limit(subscription, name)
        if limit is not None:
            resource = self._resources.get(name)
            if resource:
                current_used = resource.counter(subscription, tenant_database)
                if (current_used + increment - 1) >= limit:
                    singular = name.rstrip("s") if name.endswith("s") else name
                    raise PermissionDenied(f"The organization's {singular} limit has been reached.")


quota_registry = QuotaRegistry()


def _count_members(subscription: Any, tenant_database: str) -> int:
    from apps.tenants.models import Membership

    return Membership.objects.using("default").filter(tenant_id=subscription.tenant_id).count()


quota_registry.register(
    "users",
    counter=_count_members,
    limit_key="users",
    display_name="Team Members",
)
