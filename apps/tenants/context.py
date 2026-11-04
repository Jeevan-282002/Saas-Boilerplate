from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from functools import wraps
from typing import Any

_current_tenant_alias: ContextVar[str | None] = ContextVar("current_tenant_alias", default=None)


def get_tenant_alias() -> str | None:
    return _current_tenant_alias.get()


def set_tenant_alias(alias: str) -> Token:
    return _current_tenant_alias.set(alias)


def clear_tenant_alias(token: Token) -> None:
    _current_tenant_alias.reset(token)


@contextmanager
def tenant_context(tenant_or_alias: Any) -> Generator[str]:
    """Context manager to execute code within the context of a specific tenant database."""
    if hasattr(tenant_or_alias, "database_alias"):
        alias = tenant_or_alias.database_alias
    elif isinstance(tenant_or_alias, str):
        alias = tenant_or_alias
    else:
        type_name = type(tenant_or_alias).__name__
        raise TypeError(f"Expected Tenant or alias string, got {type_name}")

    token = set_tenant_alias(alias)
    try:
        yield alias
    finally:
        clear_tenant_alias(token)


def with_tenant(tenant_or_alias: Any) -> Callable:
    """Decorator or context manager to execute a function within a tenant's database context."""
    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            with tenant_context(tenant_or_alias):
                return fn(*args, **kwargs)
        return wrapper

    return decorator
