"""Production container entrypoint that wires platform env defaults and boots Gunicorn."""

import os
import subprocess
import sys


def main() -> None:
    if not os.environ.get("DJANGO_ALLOWED_HOSTS"):
        fallback_host = (
            os.environ.get("RENDER_EXTERNAL_HOSTNAME")
            or os.environ.get("RAILWAY_PUBLIC_DOMAIN")
            or "localhost"
        )
        os.environ["DJANGO_ALLOWED_HOSTS"] = fallback_host

    if not os.environ.get("DJANGO_CACHE_URL") and os.environ.get("REDIS_URL"):
        os.environ["DJANGO_CACHE_URL"] = os.environ["REDIS_URL"]

    if not os.environ.get("TENANT_DATABASE_ADMIN_URL") and os.environ.get("DATABASE_URL"):
        os.environ["TENANT_DATABASE_ADMIN_URL"] = os.environ["DATABASE_URL"]

    subprocess.run(
        [sys.executable, "manage.py", "migrate", "--database", "default", "--noinput"],
        check=True,
    )
    subprocess.run(
        [
            sys.executable,
            "manage.py",
            "shell",
            "-c",
            "from apps.subscriptions.models import Plan; "
            "Plan.objects.get_or_create(code='free', defaults={'name': 'Free', 'price': 0})",
        ],
        check=True,
    )

    port = os.environ.get("PORT", "8000")
    workers = os.environ.get("WEB_CONCURRENCY", "2")
    os.execvp(
        "gunicorn",
        [
            "gunicorn",
            "config.wsgi:application",
            "--bind",
            f"0.0.0.0:{port}",
            "--workers",
            workers,
            "--timeout",
            "120",
            "--graceful-timeout",
            "30",
            "--access-logfile",
            "-",
            "--error-logfile",
            "-",
        ],
    )


if __name__ == "__main__":
    main()
