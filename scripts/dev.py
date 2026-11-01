"""Start and manage the local Django SaaS stack."""

import argparse
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env"
ENV_TEMPLATE = ROOT / ".env.example"
VENV = ROOT / ".venv"


def run(command, *, env=None):
    subprocess.run(command, cwd=ROOT, check=True, env=env)


def ensure_environment_file():
    if ENV_FILE.exists():
        return

    content = ENV_TEMPLATE.read_text(encoding="utf-8-sig")
    content = content.replace(
        "DJANGO_SECRET_KEY=replace-with-a-long-random-secret",
        f"DJANGO_SECRET_KEY={secrets.token_urlsafe(50)}",
    )
    ENV_FILE.write_text(content, encoding="utf-8")
    if os.name != "nt":
        ENV_FILE.chmod(0o600)
    print("Created .env with a generated local development secret.")


def read_environment_file():
    values = {}
    for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            name, value = line.split("=", 1)
            values[name.strip()] = value.strip().strip("\"'")
    return values


def ensure_venv():
    if not VENV.exists():
        if sys.version_info < (3, 13):  # noqa: UP036
            raise SystemExit(
                "Python 3.13 or newer is required to create the virtual environment. "
                "On Windows, invoke with `py -3.13 scripts/dev.py install`."
            )
        run([sys.executable, "-m", "venv", str(VENV)])
    if os.name == "nt":
        return VENV / "Scripts" / "python.exe"
    return VENV / "bin" / "python"


def local_environment(*, testing):
    values = read_environment_file()
    database_url = values.get("DATABASE_URL", "")
    parsed_database = urlsplit(database_url)
    if parsed_database.scheme not in {"postgres", "postgresql", "postgresql+psycopg"}:
        raise SystemExit("Local Compose tests require DATABASE_URL to use PostgreSQL.")

    port = os.environ.get("POSTGRES_PORT", values.get("POSTGRES_PORT", "5432"))
    redis_port = os.environ.get("REDIS_PORT", values.get("REDIS_PORT", "6379"))

    def local_url(name):
        parsed = urlsplit(values.get(name, database_url))
        if parsed.scheme not in {"postgres", "postgresql", "postgresql+psycopg"}:
            raise SystemExit(f"{name} must use PostgreSQL for local integration tests.")
        credentials = parsed.netloc.rsplit("@", 1)
        auth = f"{credentials[0]}@" if len(credentials) == 2 else ""
        path = parsed.path or "/app"
        return urlunsplit((parsed.scheme, f"{auth}127.0.0.1:{port}", path, parsed.query, ""))

    tenant_urls = {
        alias: urlunsplit(
            (
                parsed_database.scheme,
                f"{parsed_database.netloc.rsplit('@', 1)[0]}@127.0.0.1:{port}"
                if "@" in parsed_database.netloc
                else f"127.0.0.1:{port}",
                f"/{alias}",
                "",
                "",
            )
        )
        for alias in ("tenant_a", "tenant_b")
    }
    env = os.environ.copy()
    env.update(
        {
            "DJANGO_ENV": "test" if testing else "development",
            "DJANGO_DEBUG": "true",
            "DJANGO_LOAD_DOTENV": "true",
            "DJANGO_SECRET_KEY": values["DJANGO_SECRET_KEY"],
            "DJANGO_ALLOWED_HOSTS": "localhost,127.0.0.1,testserver,.localhost",
            "DJANGO_ALLOW_DEFAULT_TENANT": "true",
            "DJANGO_DEFAULT_TENANT_ALIAS": "default",
            "DATABASE_URL": local_url("DATABASE_URL"),
            "TENANT_DATABASE_ADMIN_URL": local_url("TENANT_DATABASE_ADMIN_URL"),
            "DJANGO_TENANT_DATABASES": json.dumps(tenant_urls),
            "REDIS_URL": f"redis://127.0.0.1:{redis_port}/0",
            "DJANGO_CACHE_URL": f"redis://127.0.0.1:{redis_port}/1",
        }
    )
    return env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        nargs="?",
        default="start",
        choices=(
            "start",
            "setup",
            "stop",
            "status",
            "logs",
            "install",
            "test",
            "check",
            "migrate",
        ),
        help="start the stack (default), install local test tools, run checks, or manage Compose",
    )
    args = parser.parse_args()

    ensure_environment_file()
    commands = {
        "start": [
            "docker",
            "compose",
            "up",
            "--build",
            "--detach",
            "--wait",
            "--wait-timeout",
            "180",
        ],
        "setup": [
            "docker",
            "compose",
            "up",
            "--build",
            "--detach",
            "--wait",
            "--wait-timeout",
            "180",
        ],
        "stop": ["docker", "compose", "down"],
        "status": ["docker", "compose", "ps"],
        "logs": ["docker", "compose", "logs", "--follow"],
    }
    if args.command in {"start", "setup"}:
        run(commands[args.command])
        values = read_environment_file()
        api_port = os.environ.get("DJANGO_API_PORT", values.get("DJANGO_API_PORT", "8000"))
        print(f"Local SaaS stack is ready at http://localhost:{api_port}/api/health/")
    elif args.command in {"stop", "status", "logs"}:
        run(commands[args.command])
    else:
        python = ensure_venv()
        if args.command == "install":
            run([str(python), "-m", "pip", "install", "-e", ".[dev]"])
            return
        environment = local_environment(testing=args.command == "test")
        command = {
            "test": [str(python), "-m", "pytest"],
            "check": [str(python), "manage.py", "check"],
            "migrate": [str(python), "manage.py", "migrate", "--noinput"],
        }[args.command]
        run(command, env=environment)


if __name__ == "__main__":
    main()
