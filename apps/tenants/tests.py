import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.db import OperationalError, connections
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from apps.tenants.db_router import TenantDatabaseRouter


class TenantDatabaseRouterTests(SimpleTestCase):
    @override_settings(TENANT_DATABASE_APPS={"projects"}, DEFAULT_TENANT_ALIAS="default")
    def test_routes_tenant_models_to_context_alias(self):
        from apps.tenants.context import clear_tenant_alias, set_tenant_alias

        token = set_tenant_alias("tenant_a")
        try:
            router = TenantDatabaseRouter()
            project_model = SimpleNamespace(_meta=SimpleNamespace(app_label="projects"))
            self.assertEqual(router.db_for_read(project_model), "tenant_a")
        finally:
            clear_tenant_alias(token)

    @override_settings(TENANT_DATABASE_APPS={"projects"})
    def test_central_models_use_default_router_behavior(self):
        router = TenantDatabaseRouter()
        model = SimpleNamespace(_meta=SimpleNamespace(app_label="tenants"))
        self.assertIsNone(router.db_for_read(model))


class SecuritySettingsTests(SimpleTestCase):
    VALID_PRODUCTION_SECRET = (
        "3a8b7d2c9f4e1a6b0d5c8f2e7a3b9d1c"
        "6e0f4a8c2b7d5e9f1a3c6b0d8e2f4a7c"
    )

    def run_settings_import(
        self,
        *,
        secret_key=None,
        debug=None,
        allowed_hosts="api.example.com",
        additional_env=None,
        unset_env=(),
        code="import config.settings",
    ):
        env = os.environ.copy()
        for name in (
            "DJANGO_ENV",
            "DJANGO_SECRET_KEY",
            "DJANGO_DEBUG",
            "DJANGO_ALLOWED_HOSTS",
            "DJANGO_LOAD_DOTENV",
            "DATABASE_URL",
            "REDIS_URL",
            "DJANGO_CACHE_URL",
            "DJANGO_SECURE_SSL_REDIRECT",
            "DJANGO_SECURE_HSTS_SECONDS",
            "DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS",
            "DJANGO_SECURE_HSTS_PRELOAD",
            "DJANGO_TRUST_X_FORWARDED_PROTO",
            "DJANGO_ALLOW_DEFAULT_TENANT",
            "DJANGO_TENANT_DATABASES",
        ):
            env.pop(name, None)
        env.update(
            {
                "DJANGO_ENV": "production",
                "DJANGO_DEBUG": "false",
                "DJANGO_ALLOWED_HOSTS": "api.example.com",
                "DATABASE_URL": "postgresql://app:ci-only@db.example.com/app",
                "REDIS_URL": "redis://redis.example.com:6379/0",
                "DJANGO_CACHE_URL": "redis://redis.example.com:6379/1",
                "DJANGO_SECURE_SSL_REDIRECT": "true",
                "DJANGO_SECURE_HSTS_SECONDS": "31536000",
                "DJANGO_TRUST_X_FORWARDED_PROTO": "false",
                "DJANGO_LOAD_DOTENV": "false",
            }
        )
        if secret_key is not None:
            env["DJANGO_SECRET_KEY"] = secret_key
        if debug is not None:
            env["DJANGO_DEBUG"] = debug
        if allowed_hosts is None:
            env.pop("DJANGO_ALLOWED_HOSTS", None)
        else:
            env["DJANGO_ALLOWED_HOSTS"] = allowed_hosts
        if additional_env:
            env.update(additional_env)
        for name in unset_env:
            env.pop(name, None)
        return subprocess.run(
            [sys.executable, "-c", code],
            cwd=Path(__file__).resolve().parents[2],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_missing_secret_key_fails_closed(self):
        result = self.run_settings_import()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DJANGO_SECRET_KEY must be set", result.stderr)

    def test_environment_must_be_explicit_and_supported(self):
        missing = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            unset_env=("DJANGO_ENV",),
        )
        unsupported = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            additional_env={"DJANGO_ENV": "prod"},
        )

        self.assertIn("DJANGO_ENV must be set", missing.stderr)
        self.assertIn("DJANGO_ENV must be set", unsupported.stderr)

    def test_debug_defaults_to_disabled(self):
        result = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            code="import config.settings; print(config.settings.DEBUG)",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "False")

    def test_debug_true_and_invalid_values_are_rejected_in_production(self):
        enabled = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            debug="true",
        )
        invalid = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            debug="sometimes",
        )

        self.assertIn("DJANGO_DEBUG must be false", enabled.stderr)
        self.assertIn("DJANGO_DEBUG must be set to true or false", invalid.stderr)

    def test_short_secret_key_is_rejected_outside_debug_mode(self):
        result = self.run_settings_import(
            secret_key="short-secret",
            debug="false",
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("at least 50 characters", result.stderr)

    def test_low_entropy_production_secret_is_rejected(self):
        result = self.run_settings_import(secret_key="x" * 64)

        self.assertIn("low-entropy", result.stderr)

    def test_wildcard_hosts_are_rejected_outside_debug_mode(self):
        result = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            debug="false",
            allowed_hosts="*",
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("explicit valid hostnames or IPs", result.stderr)

    def test_subdomain_wildcard_hosts_are_rejected_outside_debug_mode(self):
        result = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            debug="false",
            allowed_hosts=".example.test",
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("explicit valid hostnames or IPs", result.stderr)

    def test_hosts_must_be_explicit_outside_debug_mode(self):
        result = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            debug="false",
            allowed_hosts=None,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("explicitly configured", result.stderr)

    def test_empty_and_malformed_allowed_hosts_are_rejected(self):
        empty = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            allowed_hosts="",
        )
        malformed = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            allowed_hosts="https://api.example.com",
        )
        blank_entry = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            allowed_hosts="api.example.com,",
        )

        self.assertIn("explicitly configured", empty.stderr)
        self.assertIn("explicit valid hostnames or IPs", malformed.stderr)
        self.assertIn("explicit valid hostnames or IPs", blank_entry.stderr)

    def test_example_secret_key_is_rejected_even_in_debug_mode(self):
        result = self.run_settings_import(
            secret_key="replace-with-a-long-random-secret",
            debug="true",
            additional_env={"DJANGO_ENV": "development"},
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Replace the example or development", result.stderr)

    def test_production_requires_postgresql_database_url(self):
        missing = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            unset_env=("DATABASE_URL",),
        )
        sqlite = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            additional_env={"DATABASE_URL": "sqlite:///local.sqlite3"},
        )
        malformed = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            additional_env={"DATABASE_URL": "not-a-database-url"},
        )

        self.assertIn("DATABASE_URL must be explicitly configured", missing.stderr)
        self.assertIn("must identify an explicitly configured PostgreSQL database", sqlite.stderr)
        self.assertIn("DATABASE_URL", malformed.stderr)

    def test_production_rejects_non_postgresql_tenant_database(self):
        result = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            additional_env={
                "DJANGO_TENANT_DATABASES": '{"tenant_a":"sqlite:///tenant.sqlite3"}'
            },
        )

        self.assertIn("must use PostgreSQL", result.stderr)

    def test_production_requires_valid_redis_urls_for_broker_and_cache(self):
        missing_broker = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            unset_env=("REDIS_URL",),
        )
        missing_cache = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            unset_env=("DJANGO_CACHE_URL",),
        )
        invalid_broker = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            additional_env={"REDIS_URL": "http://redis.example.com"},
        )
        invalid_cache = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            additional_env={"DJANGO_CACHE_URL": "redis://"},
        )

        self.assertIn("REDIS_URL must be explicitly configured", missing_broker.stderr)
        self.assertIn("DJANGO_CACHE_URL must be explicitly configured", missing_cache.stderr)
        self.assertIn("REDIS_URL must be a valid redis:// or rediss:// URL", invalid_broker.stderr)
        self.assertIn(
            "DJANGO_CACHE_URL must be a valid redis:// or rediss:// URL",
            invalid_cache.stderr,
        )

    def test_https_settings_are_disabled_in_debug_mode(self):
        result = self.run_settings_import(
            secret_key="local-test-secret",
            debug="true",
            additional_env={
                "DJANGO_ENV": "development",
                "DJANGO_SECURE_SSL_REDIRECT": "true",
                "DJANGO_SECURE_HSTS_SECONDS": "31536000",
                "DJANGO_TRUST_X_FORWARDED_PROTO": "true",
            },
            code=(
                "import config.settings as s; "
                "print((s.SECURE_SSL_REDIRECT, s.SECURE_HSTS_SECONDS, "
                "getattr(s, 'SECURE_PROXY_SSL_HEADER', None)))"
            ),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "(False, 0, None)")

    def test_production_https_settings_are_explicitly_configurable(self):
        result = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            debug="false",
            additional_env={
                "DJANGO_SECURE_SSL_REDIRECT": "true",
                "DJANGO_SECURE_HSTS_SECONDS": "31536000",
                "DJANGO_TRUST_X_FORWARDED_PROTO": "true",
            },
            code=(
                "import config.settings as s; "
                "print((s.SECURE_SSL_REDIRECT, s.SECURE_HSTS_SECONDS, "
                "s.SECURE_HSTS_INCLUDE_SUBDOMAINS, s.SECURE_HSTS_PRELOAD, "
                "s.SECURE_PROXY_SSL_HEADER))"
            ),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(),
            "(True, 31536000, False, False, ('HTTP_X_FORWARDED_PROTO', 'https'))",
        )

    def test_production_requires_explicit_https_and_proxy_settings(self):
        for setting in (
            "DJANGO_SECURE_SSL_REDIRECT",
            "DJANGO_SECURE_HSTS_SECONDS",
            "DJANGO_TRUST_X_FORWARDED_PROTO",
        ):
            with self.subTest(setting=setting):
                result = self.run_settings_import(
                    secret_key=self.VALID_PRODUCTION_SECRET,
                    unset_env=(setting,),
                )
                self.assertIn(f"{setting} must be explicitly configured", result.stderr)

    def test_production_requires_https_redirect_and_positive_hsts(self):
        redirect_disabled = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            additional_env={"DJANGO_SECURE_SSL_REDIRECT": "false"},
        )
        zero_hsts = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            additional_env={"DJANGO_SECURE_HSTS_SECONDS": "0"},
        )
        invalid_hsts = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            additional_env={"DJANGO_SECURE_HSTS_SECONDS": "not-a-number"},
        )

        self.assertIn("DJANGO_SECURE_SSL_REDIRECT must be true", redirect_disabled.stderr)
        self.assertIn("DJANGO_SECURE_HSTS_SECONDS must be positive", zero_hsts.stderr)
        self.assertIn(
            "DJANGO_SECURE_HSTS_SECONDS must be a non-negative integer",
            invalid_hsts.stderr,
        )

    def test_allow_default_tenant_is_rejected_outside_debug_mode(self):
        result = self.run_settings_import(
            secret_key=self.VALID_PRODUCTION_SECRET,
            debug="false",
            additional_env={"DJANGO_ALLOW_DEFAULT_TENANT": "true"},
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "DJANGO_ALLOW_DEFAULT_TENANT must be disabled outside debug mode",
            result.stderr,
        )

    def test_development_keeps_sqlite_locmem_and_local_redis_defaults(self):
        result = self.run_settings_import(
            secret_key="local-test-secret-not-production",
            debug="true",
            additional_env={"DJANGO_ENV": "development"},
            unset_env=("DATABASE_URL", "REDIS_URL", "DJANGO_CACHE_URL"),
            code=(
                "import config.settings as s; "
                "print((s.DEBUG, s.DATABASES['default']['ENGINE'], s.CELERY_BROKER_URL, "
                "s.CACHES['default']['BACKEND']))"
            ),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(),
            "(True, 'django.db.backends.sqlite3', 'redis://localhost:6379/0', "
            "'django.core.cache.backends.locmem.LocMemCache')",
        )


class HealthCheckTests(TestCase):
    def test_health_check_returns_ok_when_database_is_healthy(self):
        client = APIClient()
        response = client.get("/api/health/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_health_check_returns_503_when_database_fails(self):
        client = APIClient()
        with patch.object(
            connections["default"],
            "cursor",
            side_effect=OperationalError("DB down"),
        ):
            response = client.get("/api/health/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unhealthy", "database": "unavailable"})
