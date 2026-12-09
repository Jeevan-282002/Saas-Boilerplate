import io
import json
import os
import subprocess
import tempfile
import uuid
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.db import connections
from django.test import SimpleTestCase, TestCase

from apps.common.tasks import health_check
from apps.tenants.context import get_tenant_alias
from apps.tenants.provisioning import deregister_tenant_database
from scripts import saasforge_cli

User = get_user_model()


class BootstrapAdminCommandTests(TestCase):
    def test_check_only_fails_when_no_superuser_exists(self):
        with self.assertRaises(CommandError):
            call_command("bootstrap_admin", check_only=True)

    def test_bootstraps_from_env_and_is_idempotent(self):
        env_patch = {
            "SAASFORGE_ADMIN_USERNAME": "sf_admin",
            "SAASFORGE_ADMIN_EMAIL": "admin@saasforge.local",
            "SAASFORGE_ADMIN_PASSWORD": "StrongPassword!9876",
        }
        with patch.dict(os.environ, env_patch, clear=False):
            call_command("bootstrap_admin", non_interactive=True, stdout=io.StringIO())
            call_command("bootstrap_admin", check_only=True, stdout=io.StringIO())

        self.assertEqual(User.objects.filter(is_superuser=True).count(), 1)
        admin = User.objects.get(username="sf_admin")
        self.assertTrue(admin.check_password("StrongPassword!9876"))

        # Second execution with different env credentials must not create duplicate or alter admin
        second_env = {
            "SAASFORGE_ADMIN_USERNAME": "second_admin",
            "SAASFORGE_ADMIN_EMAIL": "second@saasforge.local",
            "SAASFORGE_ADMIN_PASSWORD": "AnotherStrongPassword!123",
        }
        with patch.dict(os.environ, second_env, clear=False):
            out = io.StringIO()
            call_command("bootstrap_admin", non_interactive=True, stdout=out)
        self.assertIn("already exists", out.getvalue())
        self.assertEqual(User.objects.filter(is_superuser=True).count(), 1)
        self.assertFalse(User.objects.filter(username="second_admin").exists())

    def test_non_interactive_without_credentials_fails_clearly(self):
        cleaned = {
            k: ""
            for k in (
                "SAASFORGE_ADMIN_USERNAME",
                "SAASFORGE_ADMIN_EMAIL",
                "SAASFORGE_ADMIN_PASSWORD",
                "DJANGO_SUPERUSER_USERNAME",
                "DJANGO_SUPERUSER_EMAIL",
                "DJANGO_SUPERUSER_PASSWORD",
            )
        }
        with patch.dict(os.environ, cleaned, clear=False):
            with self.assertRaisesMessage(CommandError, "No active administrator exists"):
                call_command("bootstrap_admin", non_interactive=True)

    def test_credentials_stdin_validates_password_strength(self):
        payload = json.dumps(
            {
                "username": "weak_admin",
                "email": "weak@saasforge.local",
                "password": "password",
            }
        )
        with patch("sys.stdin", io.StringIO(payload)):
            with self.assertRaises(CommandError):
                call_command("bootstrap_admin", credentials_stdin=True)
        self.assertFalse(User.objects.filter(username="weak_admin").exists())

    def test_credentials_stdin_creates_superuser(self):
        payload = json.dumps(
            {
                "username": "stdin_admin",
                "email": "stdin@saasforge.local",
                "password": "UniqueComplexPassword!2026",
            }
        )
        with patch("sys.stdin", io.StringIO(payload)):
            call_command("bootstrap_admin", credentials_stdin=True, stdout=io.StringIO())
        self.assertTrue(User.objects.filter(username="stdin_admin", is_superuser=True).exists())


class CeleryHealthCheckTaskTests(TestCase):
    databases = {"default"}

    def test_health_check_task_default_database(self):
        result = health_check(probe="unit-probe", _correlation_id="corr_unit_1")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["probe"], "unit-probe")
        self.assertIsNone(result["tenant_alias"])
        self.assertEqual(result["correlation_id"], "corr_unit_1")
        self.assertIsNone(get_tenant_alias())

    def test_health_check_task_restores_tenant_context_after_execution(self):
        alias = f"tenant_{uuid.uuid4().hex}"
        default_conn = connections["default"]
        try:
            with patch("django.db.connections", {"default": default_conn, alias: default_conn}):
                result = health_check(
                    probe="tenant-probe",
                    _tenant_alias=alias,
                    _correlation_id="corr_unit_2",
                )
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["tenant_alias"], alias)
            self.assertEqual(result["correlation_id"], "corr_unit_2")
            self.assertIsNone(get_tenant_alias())
        finally:
            deregister_tenant_database(alias)


class SaaSForgeCliUnitTests(SimpleTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_root = Path(self._tmp.name)
        self.env_file = self.tmp_root / ".env"
        self.example_file = self.tmp_root / ".env.example"
        self.compose_file = self.tmp_root / "compose.yaml"
        self.dockerfile = self.tmp_root / "Dockerfile"
        self.example_file.write_text(
            (saasforge_cli.ROOT / ".env.example").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        self.compose_file.write_text("services: {}\n", encoding="utf-8")
        self.dockerfile.write_text("FROM python:3.13-slim\n", encoding="utf-8")

        self.patches = [
            patch.object(saasforge_cli, "ROOT", self.tmp_root),
            patch.object(saasforge_cli, "ENV_FILE", self.env_file),
            patch.object(saasforge_cli, "ENV_EXAMPLE_FILE", self.example_file),
            patch.object(saasforge_cli, "COMPOSE_FILE", self.compose_file),
            patch.object(saasforge_cli, "DOCKERFILE", self.dockerfile),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self._tmp.cleanup()

    def test_missing_env_is_generated_with_secure_secret(self):
        values = saasforge_cli.step_initialize_environment(non_interactive=True)
        self.assertTrue(self.env_file.exists())
        secret = values["DJANGO_SECRET_KEY"]
        self.assertGreaterEqual(len(secret), 50)
        self.assertFalse(saasforge_cli._is_placeholder_secret(secret))
        self.assertTrue(values["DATABASE_URL"].startswith("postgresql://"))

    def test_existing_env_is_preserved_without_overwriting_secret(self):
        custom_secret = "custom-existing-secret-value-at-least-50-characters-long-99999"
        self.env_file.write_text(
            "\n".join(
                [
                    "DJANGO_ENV=development",
                    f"DJANGO_SECRET_KEY={custom_secret}",
                    "DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,api,.localhost",
                    "DATABASE_URL=postgresql://custom:pw@db:5432/customdb",
                    "TENANT_DATABASE_ADMIN_URL=postgresql://custom:pw@db:5432/postgres",
                    "REDIS_URL=redis://redis:6379/2",
                    "DJANGO_CACHE_URL=redis://redis:6379/3",
                    "CUSTOM_USER_VAR=keep-me",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        values = saasforge_cli.step_initialize_environment(non_interactive=True)
        self.assertEqual(values["DJANGO_SECRET_KEY"], custom_secret)
        self.assertEqual(values["CUSTOM_USER_VAR"], "keep-me")
        self.assertEqual(values["REDIS_URL"], "redis://redis:6379/2")

    def test_sqlite_database_url_is_rejected(self):
        self.env_file.write_text(
            "\n".join(
                [
                    "DJANGO_ENV=development",
                    "DJANGO_SECRET_KEY=valid-existing-secret-key-with-plenty-of-entropy-123456",
                    "DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1",
                    "DATABASE_URL=sqlite:///db.sqlite3",
                    "TENANT_DATABASE_ADMIN_URL=postgresql://app:app@db:5432/postgres",
                    "REDIS_URL=redis://redis:6379/0",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        with self.assertRaises(saasforge_cli.SetupError):
            saasforge_cli.step_initialize_environment(non_interactive=True)

    def test_localhost_urls_require_confirmation_and_preserve_secret(self):
        secret = "user-provided-secret-that-must-never-be-overwritten-123456"
        self.env_file.write_text(
            "\n".join(
                [
                    "DJANGO_ENV=development",
                    f"DJANGO_SECRET_KEY={secret}",
                    "DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,api",
                    "DATABASE_URL=postgresql://app:app@localhost:5432/app",
                    "TENANT_DATABASE_ADMIN_URL=postgresql://app:app@localhost:5432/postgres",
                    "REDIS_URL=redis://localhost:6379/0",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        # Non-interactive refuses to mutate .env silently
        with self.assertRaises(saasforge_cli.SetupError):
            saasforge_cli.step_initialize_environment(non_interactive=True)

        # Interactive confirmation updates only hostnames while keeping secret intact
        with (
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", return_value="y"),
        ):
            values = saasforge_cli.step_initialize_environment(non_interactive=False)
        self.assertEqual(values["DJANGO_SECRET_KEY"], secret)
        self.assertEqual(values["DATABASE_URL"], "postgresql://app:app@db:5432/app")
        self.assertEqual(values["REDIS_URL"], "redis://redis:6379/0")

    def test_missing_docker_daemon_reports_clear_error(self):
        with (
            patch.object(saasforge_cli, "_find_docker_executable", return_value="/usr/bin/docker"),
            patch.object(
                saasforge_cli,
                "_run",
                side_effect=[
                    subprocess.CompletedProcess(["docker", "compose", "version"], 0, "v2.30.0", ""),
                    subprocess.CompletedProcess(["docker", "info"], 1, "", "daemon not running"),
                ],
            ),
        ):
            with self.assertRaisesMessage(saasforge_cli.SetupError, "Docker daemon is not running"):
                saasforge_cli.step_check_requirements(non_interactive=True)

    def test_missing_docker_cli_offers_guided_install_on_windows(self):
        with (
            patch("platform.system", return_value="Windows"),
            patch(
                "shutil.which",
                side_effect=lambda name: "winget.exe" if name == "winget" else None,
            ),
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", return_value="y"),
            patch.object(
                saasforge_cli,
                "_find_docker_executable",
                side_effect=[None, r"C:\Program Files\Docker\Docker\resources\bin\docker.exe"],
            ),
            patch.object(
                saasforge_cli,
                "_run",
                side_effect=[
                    subprocess.CompletedProcess(["winget"], 0, "", ""),
                    subprocess.CompletedProcess(["docker", "compose", "version"], 0, "v2.30.0", ""),
                    subprocess.CompletedProcess(["docker", "info"], 0, "29.7.2", ""),
                ],
            ) as mock_run,
        ):
            saasforge_cli.step_check_requirements(non_interactive=False)

        winget_cmd = mock_run.call_args_list[0].args[0]
        self.assertEqual(winget_cmd[:4], ["winget", "install", "-e", "--id"])
        self.assertIn("Docker.DockerDesktop", winget_cmd)

    def test_stopped_docker_desktop_auto_launches_when_confirmed(self):
        with (
            patch("platform.system", return_value="Windows"),
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", return_value="y"),
            patch.object(
                saasforge_cli,
                "_find_docker_executable",
                return_value=r"C:\Program Files\Docker\Docker\resources\bin\docker.exe",
            ),
            patch.object(
                saasforge_cli.WINDOWS_DOCKER_DESKTOP.__class__,
                "exists",
                return_value=True,
            ),
            patch("subprocess.Popen") as mock_popen,
            patch.object(saasforge_cli, "_wait_for_docker_daemon", return_value=True) as mock_wait,
            patch.object(
                saasforge_cli,
                "_run",
                side_effect=[
                    subprocess.CompletedProcess(["docker", "compose", "version"], 0, "v2.30.0", ""),
                    subprocess.CompletedProcess(["docker", "info"], 1, "", "stopped"),
                ],
            ),
        ):
            saasforge_cli.step_check_requirements(non_interactive=False)

        mock_popen.assert_called_once()
        mock_wait.assert_called_once()

    def test_ensure_service_up_recreates_networkless_container(self):
        with patch.object(
            saasforge_cli,
            "_run",
            side_effect=[
                subprocess.CompletedProcess(["up"], 0, "", ""),
                subprocess.CompletedProcess(["ps"], 0, "abc123\n", ""),
                subprocess.CompletedProcess(["inspect"], 0, "0\n", ""),
                subprocess.CompletedProcess(["up", "--force-recreate"], 0, "", ""),
            ],
        ) as mock_run:
            proc = saasforge_cli._ensure_service_up("db", {})

        self.assertEqual(proc.returncode, 0)
        last_cmd = mock_run.call_args_list[-1].args[0]
        self.assertIn("--force-recreate", last_cmd)

    def test_setup_failure_preserves_env_and_never_runs_down_volumes(self):
        invoked_commands = []

        def fake_run(cmd, **kwargs):
            invoked_commands.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with (
            patch.object(saasforge_cli, "step_check_requirements"),
            patch.object(saasforge_cli, "step_build_images"),
            patch.object(saasforge_cli, "step_start_postgres"),
            patch.object(saasforge_cli, "step_start_redis"),
            patch.object(
                saasforge_cli,
                "step_run_migrations_and_checks",
                side_effect=saasforge_cli.SetupError("Migration boom", hint="Fix migration"),
            ),
            patch.object(saasforge_cli, "_run", side_effect=fake_run),
        ):
            exit_code = saasforge_cli.main(["setup", "--non-interactive"])

        self.assertEqual(exit_code, 1)
        self.assertTrue(self.env_file.exists())
        self.assertFalse(any("-v" in cmd for cmd in invoked_commands))

    def test_postgres_unavailable_reports_step_4_failure(self):
        with (
            patch.object(saasforge_cli, "step_check_requirements"),
            patch.object(saasforge_cli, "step_build_images"),
            patch.object(
                saasforge_cli,
                "step_start_postgres",
                side_effect=saasforge_cli.SetupError("PostgreSQL unreachable"),
            ),
            patch("sys.stdout", new_callable=io.StringIO) as stdout,
            patch("sys.stderr", new_callable=io.StringIO) as stderr,
        ):
            exit_code = saasforge_cli.main(["setup", "--non-interactive"])

        self.assertEqual(exit_code, 1)
        self.assertIn("[4/10] Starting PostgreSQL", stdout.getvalue())
        self.assertIn("PostgreSQL unreachable", stderr.getvalue())
        self.assertTrue(self.env_file.exists())

    def test_redis_unavailable_reports_step_5_failure(self):
        with (
            patch.object(saasforge_cli, "step_check_requirements"),
            patch.object(saasforge_cli, "step_build_images"),
            patch.object(saasforge_cli, "step_start_postgres"),
            patch.object(
                saasforge_cli,
                "step_start_redis",
                side_effect=saasforge_cli.SetupError("Redis unreachable"),
            ),
            patch("sys.stdout", new_callable=io.StringIO) as stdout,
            patch("sys.stderr", new_callable=io.StringIO) as stderr,
        ):
            exit_code = saasforge_cli.main(["setup", "--non-interactive"])

        self.assertEqual(exit_code, 1)
        self.assertIn("[5/10] Starting Redis", stdout.getvalue())
        self.assertIn("Redis unreachable", stderr.getvalue())

    def test_celery_worker_failure_reports_step_10_failure(self):
        with (
            patch.object(saasforge_cli, "step_check_requirements"),
            patch.object(saasforge_cli, "step_build_images"),
            patch.object(saasforge_cli, "step_start_postgres"),
            patch.object(saasforge_cli, "step_start_redis"),
            patch.object(saasforge_cli, "step_run_migrations_and_checks"),
            patch.object(saasforge_cli, "step_collect_static"),
            patch.object(saasforge_cli, "step_initialize_admin"),
            patch.object(saasforge_cli, "step_start_application_and_celery"),
            patch.object(
                saasforge_cli,
                "step_verify_health",
                side_effect=saasforge_cli.SetupError("No Celery workers responded"),
            ),
            patch("sys.stdout", new_callable=io.StringIO) as stdout,
            patch("sys.stderr", new_callable=io.StringIO) as stderr,
        ):
            exit_code = saasforge_cli.main(["setup", "--non-interactive"])

        self.assertEqual(exit_code, 1)
        self.assertIn("[10/10] Running health verification", stdout.getvalue())
        self.assertIn("No Celery workers responded", stderr.getvalue())

    def test_repeated_setup_execution_is_idempotent_and_prints_urls(self):
        verification_result = {
            "base_url": "http://localhost:8000",
            "runtime": {"postgresql": {"database": "app"}},
            "services": {},
        }
        with (
            patch.object(saasforge_cli, "step_check_requirements"),
            patch.object(saasforge_cli, "step_build_images"),
            patch.object(saasforge_cli, "step_start_postgres"),
            patch.object(saasforge_cli, "step_start_redis"),
            patch.object(saasforge_cli, "step_run_migrations_and_checks"),
            patch.object(saasforge_cli, "step_collect_static"),
            patch.object(saasforge_cli, "step_initialize_admin"),
            patch.object(saasforge_cli, "step_start_application_and_celery"),
            patch.object(
                saasforge_cli,
                "step_verify_health",
                return_value=verification_result,
            ),
            patch("sys.stdout", new_callable=io.StringIO) as stdout,
        ):
            first = saasforge_cli.main(["setup", "--non-interactive"])
            second = saasforge_cli.main(["setup", "--non-interactive", "--no-build"])

        self.assertEqual(first, 0)
        self.assertEqual(second, 0)
        output = stdout.getvalue()
        self.assertIn("SAASFORGE IS READY!", output)
        self.assertIn("http://localhost:8000/admin/", output)
        self.assertIn("http://localhost:8000/api/docs/", output)
        self.assertIn("SKIPPED", output)
