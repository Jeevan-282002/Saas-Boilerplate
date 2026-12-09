#!/usr/bin/env python3
"""SaaSForge cross-platform local setup and lifecycle orchestrator.

Uses only Python 3.8+ standard library modules so developers do not need to
install host Python packages before running `./saasforge setup` or
`.\\saasforge.ps1 setup`.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import platform
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
ENV_EXAMPLE_FILE = ROOT / ".env.example"
COMPOSE_FILE = ROOT / "compose.yaml"
DOCKERFILE = ROOT / "Dockerfile"

PLACEHOLDER_MARKERS = (
    "replace-with-",
    "change-me",
    "changeme",
    "placeholder",
    "your-secret-key",
    "generate_on_setup",
)
POSTGRES_SCHEMES = {"postgres", "postgresql", "postgresql+psycopg"}
REDIS_SCHEMES = {"redis", "rediss"}
REQUIRED_SERVICES = ("db", "redis", "api", "worker", "beat")


class SetupError(RuntimeError):
    """Actionable failure during a SaaSForge setup or verification step."""

    def __init__(self, message: str, *, hint: str = "", logs: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.logs = logs


def _supports_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    return sys.stdout.isatty()


def _style(text: str, code: str) -> str:
    if not _supports_color():
        return text
    return f"\033[{code}m{text}\033[0m"


def _step_line(index: int, total: int, label: str, status: str) -> None:
    prefix = f"[{index}/{total}] {label}"
    padded = f"{prefix:<44}"
    if status == "SUCCESS":
        badge = _style("SUCCESS", "32;1")
    elif status == "SKIPPED":
        badge = _style("SKIPPED", "33;1")
    else:
        badge = _style("FAILED", "31;1")
    print(f"{padded} {badge}", flush=True)


def _banner(title: str) -> None:
    line = "=" * 52
    print(f"\n{line}", flush=True)
    print(f"{title:^52}", flush=True)
    print(f"{line}\n", flush=True)


def _run(
    command: list[str],
    *,
    env: dict[str, str] | None = None,
    capture: bool = True,
    stdin_text: str | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    merged_env.setdefault("MSYS_NO_PATHCONV", "1")
    return subprocess.run(
        command,
        cwd=str(ROOT),
        env=merged_env,
        input=stdin_text,
        text=True,
        capture_output=capture,
        check=check,
    )


def _compose_cmd(*args: str) -> list[str]:
    return ["docker", "compose", "-f", str(COMPOSE_FILE), *args]


def _compose_logs_tail(service: str, lines: int = 25) -> str:
    try:
        proc = _run(
            _compose_cmd("logs", "--no-color", "--tail", str(lines), service),
            check=False,
        )
        return (proc.stdout or proc.stderr or "").strip()
    except Exception:
        return ""


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or "=" not in raw_line:
            continue
        key, val = raw_line.split("=", 1)
        values[key.strip()] = val.strip().strip("\"'")
    return values


def _upsert_env_keys(path: Path, updates: dict[str, str]) -> None:
    """Update existing keys in-place and append missing keys without touching others."""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    remaining = dict(updates)
    new_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in line:
            key = line.split("=", 1)[0].strip()
            if key in remaining:
                new_lines.append(f"{key}={remaining.pop(key)}")
                continue
        new_lines.append(line)

    if remaining:
        if new_lines and new_lines[-1].strip():
            new_lines.append("")
        for key, value in remaining.items():
            new_lines.append(f"{key}={value}")

    path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o600)


def _is_placeholder_secret(value: str) -> bool:
    if not value or value != value.strip():
        return True
    lowered = value.lower()
    return any(marker in lowered for marker in PLACEHOLDER_MARKERS)


def _validate_url(name: str, value: str, schemes: set[str]) -> Any:
    if not value or not value.strip():
        raise SetupError(f"Environment variable {name} is missing or empty.")
    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise SetupError(f"Environment variable {name} is not a valid URL.") from exc
    if parsed.scheme not in schemes or not parsed.hostname:
        allowed = ", ".join(sorted(schemes))
        raise SetupError(
            f"{name} must use one of ({allowed}) with a valid hostname (got {value!r})."
        )
    return parsed


def _replace_url_host(url: str, new_host: str, new_port: int | None = None) -> str:
    parsed = urlsplit(url)
    userinfo = ""
    if parsed.username is not None:
        userinfo = parsed.username
        if parsed.password is not None:
            userinfo += f":{parsed.password}"
        userinfo += "@"
    port = new_port if new_port is not None else parsed.port
    host_part = f"{new_host}:{port}" if port else new_host
    return urlunsplit((parsed.scheme, f"{userinfo}{host_part}", parsed.path, parsed.query, ""))


def _derive_compose_env(env_values: dict[str, str]) -> dict[str, str]:
    """Derive Compose interpolation defaults from .env without overriding explicit keys."""
    derived: dict[str, str] = {}
    db_url = env_values.get("DATABASE_URL", "")
    if db_url:
        parsed = urlsplit(db_url)
        if parsed.hostname == "db":
            if "POSTGRES_USER" not in env_values and parsed.username:
                derived["POSTGRES_USER"] = parsed.username
            if "POSTGRES_PASSWORD" not in env_values and parsed.password:
                derived["POSTGRES_PASSWORD"] = parsed.password
            db_name = parsed.path.lstrip("/")
            if "POSTGRES_DB" not in env_values and db_name:
                derived["POSTGRES_DB"] = db_name
    return derived


def _confirm(prompt_text: str, *, non_interactive: bool) -> bool:
    if non_interactive or not sys.stdin.isatty():
        return False
    answer = input(f"{prompt_text} [y/N]: ").strip().lower()
    return answer in {"y", "yes"}


def _docker_daemon_hint() -> str:
    system = platform.system().lower()
    if system == "windows":
        return "Start Docker Desktop and wait until the Docker engine reports 'Running'."
    if system == "darwin":
        return "Open Docker Desktop on macOS and wait until the Docker engine is ready."
    if "microsoft" in platform.release().lower():
        return (
            "Start Docker Desktop on Windows and enable WSL 2 integration for this distro, "
            "or start the Docker daemon inside WSL."
        )
    return "Start the Docker service (for example: `sudo systemctl start docker`)."


WINDOWS_DOCKER_BIN = Path(r"C:\Program Files\Docker\Docker\resources\bin\docker.exe")
WINDOWS_DOCKER_DESKTOP = Path(r"C:\Program Files\Docker\Docker\Docker Desktop.exe")
WSL_DOCKER_DESKTOP = Path("/mnt/c/Program Files/Docker/Docker/Docker Desktop.exe")


def _find_docker_executable() -> str | None:
    found = shutil.which("docker")
    if found:
        return found
    if os.name == "nt" and WINDOWS_DOCKER_BIN.exists():
        return str(WINDOWS_DOCKER_BIN)
    return None


def _is_wsl() -> bool:
    rel = platform.release().lower()
    return "microsoft" in rel or "wsl" in rel


def _wait_for_docker_daemon(docker_exe: str, timeout_seconds: int = 90) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        probe = _run([docker_exe, "info", "--format", "{{.ServerVersion}}"], check=False)
        if probe.returncode == 0:
            return True
        time.sleep(3)
    return False


def _attempt_install_docker(*, non_interactive: bool) -> str | None:
    system = platform.system().lower()
    if system == "windows":
        if not shutil.which("winget"):
            return None
        if not _confirm(
            "Docker is not installed. Install Docker Desktop via winget now "
            "(Windows will prompt for administrator permission)?",
            non_interactive=non_interactive,
        ):
            return None
        print("Installing Docker Desktop via winget...", flush=True)
        proc = _run(
            [
                "winget",
                "install",
                "-e",
                "--id",
                "Docker.DockerDesktop",
                "--accept-package-agreements",
                "--accept-source-agreements",
            ],
            capture=False,
            check=False,
        )
        if proc.returncode not in {0, 3010}:
            raise SetupError(
                "Docker Desktop installation via winget did not complete.",
                hint=(
                    "Install Docker Desktop manually from "
                    "https://www.docker.com/products/docker-desktop/ and retry."
                ),
            )
        if proc.returncode == 3010:
            raise SetupError(
                "Docker Desktop was installed, and Windows requires a system reboot "
                "to finish setup.",
                hint=(
                    "Restart Windows, open Docker Desktop once, and then re-run "
                    "`.\\saasforge.ps1 setup`."
                ),
            )
        return _find_docker_executable()

    if system == "darwin":
        if not shutil.which("brew"):
            return None
        if not _confirm(
            "Docker is not installed. Install Docker Desktop via Homebrew now?",
            non_interactive=non_interactive,
        ):
            return None
        print("Installing Docker Desktop via Homebrew...", flush=True)
        proc = _run(["brew", "install", "--cask", "docker"], capture=False, check=False)
        if proc.returncode != 0:
            raise SetupError(
                "Docker installation via Homebrew failed.",
                hint=(
                    "Install Docker Desktop from "
                    "https://www.docker.com/products/docker-desktop/ and retry."
                ),
            )
        return _find_docker_executable()

    if system == "linux" and not _is_wsl():
        if not shutil.which("curl") and not shutil.which("wget"):
            return None
        if not _confirm(
            "Docker is not installed. Install Docker Engine + Compose plugin now "
            "(sudo permission prompt will appear)?",
            non_interactive=non_interactive,
        ):
            return None
        fetch = (
            "curl -fsSL https://get.docker.com | sh"
            if shutil.which("curl")
            else "wget -qO- https://get.docker.com | sh"
        )
        print("Installing Docker Engine (sudo password may be requested)...", flush=True)
        proc = _run(["sudo", "sh", "-c", fetch], capture=False, check=False)
        if proc.returncode != 0:
            raise SetupError(
                "Docker Engine installation failed.",
                hint="Install Docker Engine + docker-compose-plugin manually and retry.",
            )
        _run(["sudo", "systemctl", "enable", "--now", "docker"], capture=False, check=False)
        current_user = os.environ.get("USER")
        if current_user:
            _run(["sudo", "usermod", "-aG", "docker", current_user], capture=False, check=False)
        return _find_docker_executable()

    return None


def _attempt_start_docker_daemon(docker_exe: str, *, non_interactive: bool) -> bool:
    if non_interactive or not sys.stdin.isatty():
        return False

    system = platform.system().lower()
    if system == "windows":
        if WINDOWS_DOCKER_DESKTOP.exists() and _confirm(
            "Docker daemon is not running. Launch Docker Desktop now and wait for it to start?",
            non_interactive=non_interactive,
        ):
            print("Launching Docker Desktop (approve any Windows prompt if shown)...", flush=True)
            subprocess.Popen([str(WINDOWS_DOCKER_DESKTOP)], cwd=str(ROOT))
            return _wait_for_docker_daemon(docker_exe, timeout_seconds=90)
        return False

    if system == "darwin":
        if _confirm(
            "Docker daemon is not running. Launch Docker Desktop now and wait for it to start?",
            non_interactive=non_interactive,
        ):
            print("Launching Docker Desktop...", flush=True)
            _run(["open", "-a", "Docker"], capture=False, check=False)
            return _wait_for_docker_daemon(docker_exe, timeout_seconds=90)
        return False

    if system == "linux" and _is_wsl():
        if WSL_DOCKER_DESKTOP.exists() and _confirm(
            "Docker is not running in WSL. Launch Windows Docker Desktop and wait "
            "for WSL integration?",
            non_interactive=non_interactive,
        ):
            print("Launching Docker Desktop on Windows host...", flush=True)
            _run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-Command",
                    f'Start-Process "{WINDOWS_DOCKER_DESKTOP}"',
                ],
                capture=False,
                check=False,
            )
            return _wait_for_docker_daemon(docker_exe, timeout_seconds=90)
        return False

    if system == "linux" and shutil.which("systemctl"):
        if _confirm(
            "Docker daemon is not running. Start it with `sudo systemctl start docker`?",
            non_interactive=non_interactive,
        ):
            _run(["sudo", "systemctl", "start", "docker"], capture=False, check=False)
            return _wait_for_docker_daemon(docker_exe, timeout_seconds=45)
    return False


def step_check_requirements(*, non_interactive: bool = False) -> None:
    for required_file in (COMPOSE_FILE, DOCKERFILE, ENV_EXAMPLE_FILE):
        if not required_file.exists():
            raise SetupError(
                f"Required project file not found: {required_file}",
                hint="Run this command from the root of the SaaSForge repository.",
            )

    docker_exe = _find_docker_executable()
    if not docker_exe:
        docker_exe = _attempt_install_docker(non_interactive=non_interactive)

    if not docker_exe:
        raise SetupError(
            "Docker CLI is not installed or not on PATH.",
            hint=(
                "Install Docker Desktop (Windows/macOS) or Docker Engine + "
                "Compose plugin (Linux)."
            ),
        )

    compose_check = _run([docker_exe, "compose", "version"], check=False)
    if compose_check.returncode != 0:
        raise SetupError(
            "Docker Compose v2 (`docker compose`) is not available.",
            hint="Install or enable the Docker Compose v2 plugin and retry.",
            logs=(compose_check.stderr or compose_check.stdout or "").strip(),
        )

    daemon_check = _run([docker_exe, "info", "--format", "{{.ServerVersion}}"], check=False)
    if daemon_check.returncode != 0:
        if _attempt_start_docker_daemon(docker_exe, non_interactive=non_interactive):
            return
        raise SetupError(
            "Docker daemon is not running or is unreachable.",
            hint=_docker_daemon_hint(),
            logs=(daemon_check.stderr or daemon_check.stdout or "").strip(),
        )


def step_initialize_environment(*, non_interactive: bool) -> dict[str, str]:
    if not ENV_FILE.exists():
        template = ENV_EXAMPLE_FILE.read_text(encoding="utf-8-sig")
        generated_secret = secrets.token_urlsafe(50)
        if "DJANGO_SECRET_KEY=replace-with-a-long-random-secret" in template:
            content = template.replace(
                "DJANGO_SECRET_KEY=replace-with-a-long-random-secret",
                f"DJANGO_SECRET_KEY={generated_secret}",
                1,
            )
        else:
            content = template.rstrip() + f"\nDJANGO_SECRET_KEY={generated_secret}\n"
        ENV_FILE.write_text(content, encoding="utf-8")
        if os.name != "nt":
            ENV_FILE.chmod(0o600)
        return _parse_env_file(ENV_FILE)

    # Preserve existing .env; validate mandatory keys and Docker compatibility.
    values = _parse_env_file(ENV_FILE)
    proposed_updates: dict[str, str] = {}
    issues: list[str] = []

    django_env = values.get("DJANGO_ENV", "").strip().lower()
    if django_env not in {"development", "test", "production"}:
        issues.append("DJANGO_ENV must be set to development, test, or production.")

    secret_key = values.get("DJANGO_SECRET_KEY", "")
    if _is_placeholder_secret(secret_key):
        if _confirm(
            "Existing .env has a missing or placeholder DJANGO_SECRET_KEY. Generate a secure key?",
            non_interactive=non_interactive,
        ):
            proposed_updates["DJANGO_SECRET_KEY"] = secrets.token_urlsafe(50)
        else:
            issues.append(
                "DJANGO_SECRET_KEY is missing or uses an unsafe placeholder value in .env."
            )

    db_url = values.get("DATABASE_URL", "")
    try:
        parsed_db = _validate_url("DATABASE_URL", db_url, POSTGRES_SCHEMES)
        if not parsed_db.path or parsed_db.path == "/":
            issues.append("DATABASE_URL must include a PostgreSQL database name (e.g. /app).")
        elif parsed_db.hostname in {"localhost", "127.0.0.1"}:
            proposed_updates["DATABASE_URL"] = _replace_url_host(db_url, "db", 5432)
    except SetupError as exc:
        issues.append(exc.message)

    admin_url = values.get("TENANT_DATABASE_ADMIN_URL", "")
    if not admin_url:
        base_for_admin = proposed_updates.get("DATABASE_URL", db_url)
        try:
            parsed_base = _validate_url("DATABASE_URL", base_for_admin, POSTGRES_SCHEMES)
            derived_admin = urlunsplit(
                (parsed_base.scheme, parsed_base.netloc, "/postgres", parsed_base.query, "")
            )
            if _confirm(
                "TENANT_DATABASE_ADMIN_URL is missing in .env. Add derived PostgreSQL admin URL?",
                non_interactive=non_interactive,
            ):
                proposed_updates["TENANT_DATABASE_ADMIN_URL"] = derived_admin
            else:
                issues.append(
                    "TENANT_DATABASE_ADMIN_URL is missing in .env "
                    "(example: postgresql://app:app@db:5432/postgres)."
                )
        except SetupError:
            issues.append("TENANT_DATABASE_ADMIN_URL is missing in .env.")
    else:
        try:
            parsed_admin = _validate_url("TENANT_DATABASE_ADMIN_URL", admin_url, POSTGRES_SCHEMES)
            if parsed_admin.hostname in {"localhost", "127.0.0.1"}:
                proposed_updates["TENANT_DATABASE_ADMIN_URL"] = _replace_url_host(
                    admin_url, "db", 5432
                )
        except SetupError as exc:
            issues.append(exc.message)

    redis_url = values.get("REDIS_URL", "")
    try:
        parsed_redis = _validate_url("REDIS_URL", redis_url, REDIS_SCHEMES)
        if parsed_redis.hostname in {"localhost", "127.0.0.1"}:
            proposed_updates["REDIS_URL"] = _replace_url_host(redis_url, "redis", 6379)
    except SetupError as exc:
        issues.append(exc.message)

    cache_url = values.get("DJANGO_CACHE_URL", "")
    if cache_url:
        try:
            parsed_cache = _validate_url("DJANGO_CACHE_URL", cache_url, REDIS_SCHEMES)
            if parsed_cache.hostname in {"localhost", "127.0.0.1"}:
                proposed_updates["DJANGO_CACHE_URL"] = _replace_url_host(cache_url, "redis", 6379)
        except SetupError as exc:
            issues.append(exc.message)

    if not values.get("DJANGO_ALLOWED_HOSTS", "").strip():
        issues.append(
            "DJANGO_ALLOWED_HOSTS must be set in .env "
            "(e.g. localhost,127.0.0.1,api,.localhost)."
        )

    # Handle localhost -> Docker service hostname updates only with confirmation.
    host_updates = {
        k: v
        for k, v in proposed_updates.items()
        if k in {"DATABASE_URL", "TENANT_DATABASE_ADMIN_URL", "REDIS_URL", "DJANGO_CACHE_URL"}
        and k in values
    }
    if host_updates:
        keys_list = ", ".join(sorted(host_updates.keys()))
        if not _confirm(
            f"Existing .env points {keys_list} to localhost/127.0.0.1, which is unreachable "
            "from inside Docker containers. Update those hostnames to Docker Compose services "
            "(db/redis) while preserving all secrets and settings?",
            non_interactive=non_interactive,
        ):
            issues.append(
                f"{keys_list} in .env use localhost/127.0.0.1 instead of Docker service hostnames "
                "('db' for PostgreSQL, 'redis' for Redis)."
            )

    if issues:
        raise SetupError(
            "Existing .env validation failed:\n  - " + "\n  - ".join(issues),
            hint=(
                "Update .env with the required PostgreSQL/Redis Docker service "
                "settings and re-run setup."
            ),
        )

    if proposed_updates:
        _upsert_env_keys(ENV_FILE, proposed_updates)
        values = _parse_env_file(ENV_FILE)

    return values


def step_build_images(compose_env: dict[str, str], *, no_build: bool) -> None:
    if no_build:
        return
    proc = _run(_compose_cmd("build"), env=compose_env, check=False)
    if proc.returncode != 0:
        raise SetupError(
            "Docker image build failed.",
            hint="Review the Docker build error output above and verify network/disk availability.",
            logs=(proc.stderr or proc.stdout or "").strip(),
        )


def _wait_until_service_ready(
    service: str,
    probe_cmd: list[str],
    compose_env: dict[str, str],
    timeout_seconds: int = 90,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    last_error = ""
    while time.monotonic() < deadline:
        proc = _run(_compose_cmd("exec", "-T", service, *probe_cmd), env=compose_env, check=False)
        if proc.returncode == 0:
            return
        last_error = (proc.stderr or proc.stdout or "").strip()
        time.sleep(0.5)
    raise SetupError(
        f"Service '{service}' did not become ready within {timeout_seconds}s.",
        hint=f"Check `{service}` container logs with `docker compose logs {service}`.",
        logs=last_error or _compose_logs_tail(service),
    )


def _ensure_service_up(
    service: str,
    compose_env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    proc = _run(_compose_cmd("up", "-d", service), env=compose_env, check=False)
    if proc.returncode != 0:
        return proc

    cid_proc = _run(_compose_cmd("ps", "-q", service), env=compose_env, check=False)
    cid = cid_proc.stdout.strip().splitlines()[0] if cid_proc.stdout.strip() else ""
    if cid:
        net_proc = _run(
            ["docker", "inspect", cid, "--format", "{{len .NetworkSettings.Networks}}"],
            env=compose_env,
            check=False,
        )
        if net_proc.returncode == 0 and net_proc.stdout.strip() == "0":
            return _run(
                _compose_cmd("up", "-d", "--force-recreate", service),
                env=compose_env,
                check=False,
            )
    return proc


def step_start_postgres(env_values: dict[str, str], compose_env: dict[str, str]) -> None:
    proc = _ensure_service_up("db", compose_env)
    if proc.returncode != 0:
        raise SetupError(
            "Failed to start PostgreSQL container.",
            hint=(
                "Check if port 5432 is already in use on your machine or "
                "adjust POSTGRES_PORT in .env."
            ),
            logs=(proc.stderr or proc.stdout or "").strip(),
        )

    parsed_db = urlsplit(env_values["DATABASE_URL"])
    pg_user = env_values.get("POSTGRES_USER") or parsed_db.username or "app"
    pg_db = env_values.get("POSTGRES_DB") or parsed_db.path.lstrip("/") or "app"
    _wait_until_service_ready(
        "db",
        ["pg_isready", "-U", pg_user, "-d", pg_db],
        compose_env,
        timeout_seconds=90,
    )
    _wait_until_service_ready(
        "db",
        ["psql", "-U", pg_user, "-d", pg_db, "-c", "SELECT 1"],
        compose_env,
        timeout_seconds=30,
    )


def step_start_redis(compose_env: dict[str, str]) -> None:
    proc = _ensure_service_up("redis", compose_env)
    if proc.returncode != 0:
        raise SetupError(
            "Failed to start Redis container.",
            hint=(
                "Check if port 6379 is already in use on your machine or "
                "adjust REDIS_PORT in .env."
            ),
            logs=(proc.stderr or proc.stdout or "").strip(),
        )

    _wait_until_service_ready(
        "redis",
        ["redis-cli", "ping"],
        compose_env,
        timeout_seconds=60,
    )


def _run_in_oneoff_api(
    cmd: list[str],
    compose_env: dict[str, str],
    *,
    extra_env: dict[str, str] | None = None,
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    compose_args = ["run", "--rm", "-T", "--no-deps"]
    env = dict(compose_env)
    if extra_env:
        for key, value in extra_env.items():
            compose_args.extend(["-e", key])
            env[key] = value
    compose_args.append("api")
    compose_args.extend(cmd)
    return _run(_compose_cmd(*compose_args), env=env, stdin_text=stdin_text, check=False)


def step_run_migrations_and_checks(compose_env: dict[str, str]) -> None:
    batch_script = (
        "set -e\n"
        "python manage.py check\n"
        "python manage.py migrate --database default --noinput\n"
        "python manage.py migrate --database default --check\n"
        "python manage.py verify_runtime --phase prestart\n"
        "python manage.py migrate_tenants\n"
    )
    proc = _run_in_oneoff_api(["sh", "-c", batch_script], compose_env)
    if proc.returncode != 0:
        raise SetupError(
            "Django system check, migration, or provisioning preflight failed.",
            hint=(
                "Inspect the Django command output below; persistent database "
                "volumes were preserved."
            ),
            logs=(proc.stderr or proc.stdout or "").strip(),
        )


def step_collect_static(compose_env: dict[str, str]) -> None:
    proc = _run_in_oneoff_api(
        [
            "sh",
            "-c",
            "([ -f staticfiles/staticfiles.json ] || python manage.py collectstatic --noinput) "
            "&& test -f staticfiles/staticfiles.json",
        ],
        compose_env,
    )
    if proc.returncode != 0:
        raise SetupError(
            "Static file collection or manifest verification failed.",
            hint="Ensure STATIC_ROOT is writable inside the api container.",
            logs=(proc.stderr or proc.stdout or "").strip(),
        )


def _env_admin_credentials(env_values: dict[str, str]) -> tuple[str, str, str] | None:
    username = (
        os.environ.get("SAASFORGE_ADMIN_USERNAME")
        or os.environ.get("DJANGO_SUPERUSER_USERNAME")
        or env_values.get("SAASFORGE_ADMIN_USERNAME")
        or env_values.get("DJANGO_SUPERUSER_USERNAME")
        or ""
    ).strip()
    email = (
        os.environ.get("SAASFORGE_ADMIN_EMAIL")
        or os.environ.get("DJANGO_SUPERUSER_EMAIL")
        or env_values.get("SAASFORGE_ADMIN_EMAIL")
        or env_values.get("DJANGO_SUPERUSER_EMAIL")
        or ""
    ).strip()
    password = (
        os.environ.get("SAASFORGE_ADMIN_PASSWORD")
        or os.environ.get("DJANGO_SUPERUSER_PASSWORD")
        or env_values.get("SAASFORGE_ADMIN_PASSWORD")
        or env_values.get("DJANGO_SUPERUSER_PASSWORD")
        or ""
    )
    if username and password:
        return username, email, password
    return None


def step_initialize_admin(
    env_values: dict[str, str],
    compose_env: dict[str, str],
    *,
    non_interactive: bool,
) -> None:
    check_proc = _run_in_oneoff_api(
        ["python", "manage.py", "bootstrap_admin", "--check-only"],
        compose_env,
    )
    if check_proc.returncode == 0:
        return

    creds = _env_admin_credentials(env_values)
    if creds is not None:
        username, email, password = creds
        proc = _run_in_oneoff_api(
            ["python", "manage.py", "bootstrap_admin", "--credentials-stdin"],
            compose_env,
            stdin_text=json.dumps({"username": username, "email": email, "password": password}),
        )
        if proc.returncode != 0:
            raise SetupError(
                "Failed to create initial administrator account from bootstrap credentials.",
                hint=(
                    "Verify SAASFORGE_ADMIN_USERNAME / EMAIL / PASSWORD meet "
                    "Django validation rules."
                ),
                logs=(proc.stderr or proc.stdout or "").strip(),
            )
        return

    if non_interactive or not sys.stdin.isatty():
        raise SetupError(
            "No administrator account exists and setup is running non-interactively.",
            hint=(
                "Provide SAASFORGE_ADMIN_USERNAME, SAASFORGE_ADMIN_EMAIL, and "
                "SAASFORGE_ADMIN_PASSWORD (or run interactively without --non-interactive)."
            ),
        )

    print("\n  No active administrator account exists. Create one now:", flush=True)
    while True:
        username = input("  Admin username: ").strip()
        if not username:
            print("  Username cannot be blank.", flush=True)
            continue
        email = input("  Admin email: ").strip()
        if not email or "@" not in email:
            print("  Enter a valid email address.", flush=True)
            continue
        password = getpass.getpass("  Admin password: ")
        confirm = getpass.getpass("  Confirm password: ")
        if not password:
            print("  Password cannot be blank.", flush=True)
            continue
        if password != confirm:
            print("  Passwords do not match. Please try again.", flush=True)
            continue

        proc = _run_in_oneoff_api(
            ["python", "manage.py", "bootstrap_admin", "--credentials-stdin"],
            compose_env,
            stdin_text=json.dumps({"username": username, "email": email, "password": password}),
        )
        if proc.returncode == 0:
            return
        err = (proc.stderr or proc.stdout or "").strip()
        print(f"  Could not create administrator: {err}", flush=True)
        print("  Please try again.\n", flush=True)


def _get_compose_services() -> dict[str, dict[str, str]]:
    proc = _run(_compose_cmd("ps", "--format", "json"), check=False)
    if proc.returncode != 0:
        raise SetupError(
            "Unable to inspect Docker Compose service status.",
            logs=(proc.stderr or proc.stdout or "").strip(),
        )
    raw = proc.stdout.strip()
    if not raw:
        return {}
    entries: list[dict[str, Any]]
    if raw.startswith("["):
        entries = json.loads(raw)
    else:
        entries = [json.loads(line) for line in raw.splitlines() if line.strip()]

    services: dict[str, dict[str, str]] = {}
    for entry in entries:
        name = str(entry.get("Service") or entry.get("Name") or "")
        if name:
            services[name] = {
                "state": str(entry.get("State", "")).lower(),
                "health": str(entry.get("Health", "")).lower(),
                "status": str(entry.get("Status", "")),
            }
    return services


def step_start_application_and_celery(compose_env: dict[str, str]) -> None:
    proc = _run(
        _compose_cmd("up", "-d", "--wait", "--wait-timeout", "180", "api", "worker", "beat"),
        env=compose_env,
        check=False,
    )
    if proc.returncode != 0:
        combined_logs = "\n".join(
            f"--- {svc} ---\n{_compose_logs_tail(svc, 20)}"
            for svc in ("api", "worker", "beat")
        )
        raise SetupError(
            "Failed to start Django API, Celery Worker, or Celery Beat services.",
            hint="Inspect container logs with `docker compose logs api worker beat`.",
            logs=((proc.stderr or proc.stdout or "").strip() + "\n" + combined_logs).strip(),
        )

    services = _get_compose_services()
    unhealthy = []
    for svc in REQUIRED_SERVICES:
        info = services.get(svc)
        if not info or info["state"] != "running" or info["health"] not in {"healthy", ""}:
            unhealthy.append(f"{svc}={info}")
        elif info["health"] == "unhealthy":
            unhealthy.append(f"{svc}=unhealthy")
    if unhealthy:
        raise SetupError(
            f"One or more required services are not healthy: {', '.join(unhealthy)}",
            hint="Run `docker compose ps` and `docker compose logs` to inspect failing services.",
        )


def _probe_http(url: str, *, expected_status: int = 200) -> dict[str, Any] | str:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status != expected_status:
                raise SetupError(
                    f"GET {url} returned HTTP {resp.status}, expected {expected_status}."
                )
            body = resp.read().decode("utf-8", errors="replace")
            if resp.headers.get("Content-Type", "").startswith("application/json"):
                return json.loads(body) if body else {}
            return body
    except urllib.error.URLError as exc:
        raise SetupError(
            f"HTTP request to {url} failed: {exc}",
            hint="Check that the api service is running and bound to the expected port.",
            logs=_compose_logs_tail("api", 25),
        ) from exc


def step_verify_health(env_values: dict[str, str], compose_env: dict[str, str]) -> dict[str, Any]:
    services = _get_compose_services()
    for svc in REQUIRED_SERVICES:
        info = services.get(svc)
        if not info or info["state"] != "running":
            raise SetupError(
                f"Mandatory service '{svc}' is not running (state: {info}).",
                logs=_compose_logs_tail(svc, 25),
            )
        if info["health"] != "healthy":
            raise SetupError(
                f"Mandatory service '{svc}' is not healthy "
                f"(health: {info['health'] or 'unknown'}).",
                logs=_compose_logs_tail(svc, 25),
            )

    runtime_proc = _run(
        _compose_cmd(
            "exec",
            "-T",
            "api",
            "python",
            "manage.py",
            "verify_runtime",
            "--phase",
            "full",
            "--json",
        ),
        env=compose_env,
        check=False,
    )
    if runtime_proc.returncode != 0:
        raise SetupError(
            "Runtime health verification failed inside api container.",
            hint="Check PostgreSQL, Redis, Celery Worker, and Celery Beat logs.",
            logs=(runtime_proc.stderr or runtime_proc.stdout or "").strip(),
        )

    runtime_data = json.loads(runtime_proc.stdout.strip().splitlines()[-1])

    api_port = os.environ.get("DJANGO_API_PORT") or env_values.get("DJANGO_API_PORT") or "8000"
    base_url = f"http://localhost:{api_port}"
    health_payload = _probe_http(f"{base_url}/api/health/")
    if not isinstance(health_payload, dict) or health_payload.get("status") != "ok":
        raise SetupError(f"Unexpected /api/health/ response: {health_payload!r}")
    _probe_http(f"{base_url}/api/docs/")
    _probe_http(f"{base_url}/admin/login/")

    return {
        "base_url": base_url,
        "runtime": runtime_data,
        "services": services,
    }


def cmd_setup(args: argparse.Namespace) -> int:
    _banner("SAASFORGE SETUP")
    total = 10
    env_values: dict[str, str] = {}
    compose_env: dict[str, str] = {}
    verification: dict[str, Any] = {}

    steps: list[tuple[str, Any]] = [
        (
            "Checking system requirements",
            lambda: step_check_requirements(non_interactive=args.non_interactive),
        ),
        (
            "Initializing environment",
            lambda: _capture_env(args.non_interactive, env_values, compose_env),
        ),
        (
            "Building Docker image",
            lambda: step_build_images(compose_env, no_build=args.no_build),
        ),
        ("Starting PostgreSQL", lambda: step_start_postgres(env_values, compose_env)),
        ("Starting Redis", lambda: step_start_redis(compose_env)),
        ("Running Django migrations", lambda: step_run_migrations_and_checks(compose_env)),
        ("Collecting static files", lambda: step_collect_static(compose_env)),
        (
            "Initializing administrator",
            lambda: step_initialize_admin(
                env_values,
                compose_env,
                non_interactive=args.non_interactive,
            ),
        ),
        ("Starting Celery services", lambda: step_start_application_and_celery(compose_env)),
        (
            "Running health verification",
            lambda: verification.update(step_verify_health(env_values, compose_env)),
        ),
    ]

    for idx, (label, fn) in enumerate(steps, start=1):
        try:
            if idx == 3 and args.no_build:
                _step_line(idx, total, label, "SKIPPED")
                continue
            fn()
            _step_line(idx, total, label, "SUCCESS")
        except SetupError as exc:
            _step_line(idx, total, label, "FAILED")
            print(f"\nError at step [{idx}/{total}] ({label}):\n{exc.message}", file=sys.stderr)
            if exc.logs:
                print(f"\nDetails:\n{exc.logs}", file=sys.stderr)
            if exc.hint:
                print(f"\nRecovery hint:\n{exc.hint}", file=sys.stderr)
            print(
                "\nPersistent data and .env were preserved. Fix the issue above and re-run setup.",
                file=sys.stderr,
            )
            return 1

    if args.verify_tenants:
        print("\nRunning tenant lifecycle verification...", flush=True)
        tenant_exit = cmd_verify_tenants(args)
        if tenant_exit != 0:
            return tenant_exit

    base_url = verification["base_url"]
    _banner("SAASFORGE IS READY!")
    print(f"API:         {base_url}/")
    print(f"Health:      {base_url}/api/health/")
    print(f"Admin:       {base_url}/admin/")
    print(f"API Docs:    {base_url}/api/docs/\n")
    print("PostgreSQL:  CONNECTED")
    print("Redis:       CONNECTED")
    print("Celery:      HEALTHY")
    print("Celery Beat: HEALTHY")
    print("\nTip: Run `./saasforge verify-tenants` (or `.\\saasforge.ps1 verify-tenants`)")
    print("     to verify isolated PostgreSQL tenant database provisioning & Celery routing.")
    print(f"\n{'=' * 52}\n", flush=True)
    return 0


def _capture_env(
    non_interactive: bool,
    env_values: dict[str, str],
    compose_env: dict[str, str],
) -> None:
    values = step_initialize_environment(non_interactive=non_interactive)
    env_values.clear()
    env_values.update(values)
    compose_env.clear()
    compose_env.update(_derive_compose_env(values))


def _load_existing_env() -> tuple[dict[str, str], dict[str, str]]:
    if not ENV_FILE.exists():
        raise SetupError(
            ".env file does not exist.",
            hint="Run `./saasforge setup` first to initialize the environment and stack.",
        )
    values = _parse_env_file(ENV_FILE)
    return values, _derive_compose_env(values)


def cmd_verify(_args: argparse.Namespace) -> int:
    try:
        step_check_requirements()
        env_values, compose_env = _load_existing_env()
        verification = step_verify_health(env_values, compose_env)
    except SetupError as exc:
        print(f"Verification FAILED: {exc.message}", file=sys.stderr)
        if exc.logs:
            print(f"\nDetails:\n{exc.logs}", file=sys.stderr)
        if exc.hint:
            print(f"\nHint:\n{exc.hint}", file=sys.stderr)
        return 1

    print(f"All SaaSForge services are HEALTHY at {verification['base_url']}/")
    return 0


def cmd_verify_tenants(_args: argparse.Namespace) -> int:
    try:
        step_check_requirements()
        _, compose_env = _load_existing_env()
    except SetupError as exc:
        print(f"Cannot run tenant verification: {exc.message}", file=sys.stderr)
        return 1

    proc = _run(
        _compose_cmd("exec", "-T", "api", "python", "manage.py", "verify_tenant_lifecycle"),
        env=compose_env,
        capture=False,
        check=False,
    )
    return proc.returncode


def cmd_status(_args: argparse.Namespace) -> int:
    _, compose_env = _load_existing_env() if ENV_FILE.exists() else ({}, {})
    return _run(_compose_cmd("ps"), env=compose_env, capture=False, check=False).returncode


def cmd_logs(args: argparse.Namespace) -> int:
    _, compose_env = _load_existing_env() if ENV_FILE.exists() else ({}, {})
    cmd = _compose_cmd("logs", "--follow", *args.services)
    return _run(cmd, env=compose_env, capture=False, check=False).returncode


def cmd_stop(_args: argparse.Namespace) -> int:
    _, compose_env = _load_existing_env() if ENV_FILE.exists() else ({}, {})
    return _run(_compose_cmd("stop"), env=compose_env, capture=False, check=False).returncode


def cmd_restart(args: argparse.Namespace) -> int:
    _, compose_env = _load_existing_env() if ENV_FILE.exists() else ({}, {})
    cmd = _compose_cmd("restart", *args.services)
    return _run(cmd, env=compose_env, capture=False, check=False).returncode


def cmd_createsuperuser(_args: argparse.Namespace) -> int:
    _, compose_env = _load_existing_env()
    return _run(
        _compose_cmd("exec", "api", "python", "manage.py", "createsuperuser"),
        env=compose_env,
        capture=False,
        check=False,
    ).returncode


def cmd_migrate(_args: argparse.Namespace) -> int:
    _, compose_env = _load_existing_env()
    central = _run(
        _compose_cmd(
            "exec",
            "-T",
            "api",
            "python",
            "manage.py",
            "migrate",
            "--database",
            "default",
            "--noinput",
        ),
        env=compose_env,
        capture=False,
        check=False,
    )
    if central.returncode != 0:
        return central.returncode
    return _run(
        _compose_cmd("exec", "-T", "api", "python", "manage.py", "migrate_tenants"),
        env=compose_env,
        capture=False,
        check=False,
    ).returncode


def cmd_test(args: argparse.Namespace) -> int:
    from scripts.dev import ensure_venv, local_environment

    python = ensure_venv()
    env = local_environment(testing=True)
    cmd = [str(python), "-m", "pytest", *args.pytest_args]
    return subprocess.run(cmd, cwd=str(ROOT), env=env, check=False).returncode


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="saasforge",
        description="SaaSForge one-command local setup and lifecycle management CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_setup = sub.add_parser("setup", help="Run complete idempotent local setup.")
    p_setup.add_argument(
        "--non-interactive",
        action="store_true",
        help="Fail instead of prompting for confirmation or admin credentials.",
    )
    p_setup.add_argument(
        "--no-build",
        action="store_true",
        help="Skip building Docker images during setup.",
    )
    p_setup.add_argument(
        "--verify-tenants",
        action="store_true",
        help="Also run full isolated tenant database lifecycle verification after setup.",
    )
    p_setup.set_defaults(func=cmd_setup)

    p_verify = sub.add_parser("verify", help="Verify running SaaSForge services and endpoints.")
    p_verify.set_defaults(func=cmd_verify)

    p_vt = sub.add_parser(
        "verify-tenants",
        help="Verify database-per-tenant provisioning, routing, Celery context, and isolation.",
    )
    p_vt.set_defaults(func=cmd_verify_tenants)

    p_status = sub.add_parser("status", help="Show container status.")
    p_status.set_defaults(func=cmd_status)

    p_logs = sub.add_parser("logs", help="Follow logs for all or selected services.")
    p_logs.add_argument(
        "services",
        nargs="*",
        help="Optional service names (api, worker, beat, db, redis).",
    )
    p_logs.set_defaults(func=cmd_logs)

    p_stop = sub.add_parser("stop", help="Stop running containers without removing data volumes.")
    p_stop.set_defaults(func=cmd_stop)

    p_restart = sub.add_parser("restart", help="Restart all or selected services.")
    p_restart.add_argument("services", nargs="*", help="Optional service names.")
    p_restart.set_defaults(func=cmd_restart)

    p_su = sub.add_parser("createsuperuser", help="Create an administrator account interactively.")
    p_su.set_defaults(func=cmd_createsuperuser)

    p_mig = sub.add_parser("migrate", help="Run central and ready-tenant migrations.")
    p_mig.set_defaults(func=cmd_migrate)

    p_test = sub.add_parser("test", help="Run the pytest suite against local PostgreSQL/Redis.")
    p_test.add_argument("pytest_args", nargs=argparse.REMAINDER, help="Extra arguments for pytest.")
    p_test.set_defaults(func=cmd_test)

    return parser


def main(argv: list[str] | None = None) -> int:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
