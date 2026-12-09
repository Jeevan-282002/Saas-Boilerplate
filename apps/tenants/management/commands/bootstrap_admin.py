import getpass
import json
import os
import sys

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email


class Command(BaseCommand):
    help = "Idempotently ensure an active administrator (superuser) account exists."

    def add_arguments(self, parser):
        parser.add_argument(
            "--check-only",
            action="store_true",
            help="Exit 0 if an active superuser exists, or fail with exit code 1.",
        )
        parser.add_argument(
            "--non-interactive",
            action="store_true",
            help="Do not prompt for credentials; require environment or stdin credentials.",
        )
        parser.add_argument(
            "--credentials-stdin",
            action="store_true",
            help="Read JSON credentials {username, email, password} from stdin.",
        )

    def handle(self, *args, **options):
        User = get_user_model()
        existing = (
            User.objects.using("default")
            .filter(is_superuser=True, is_active=True)
            .order_by("pk")
            .first()
        )
        if existing:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Administrator account already exists ({existing.username}); "
                    "skipping creation."
                )
            )
            return

        if options["check_only"]:
            raise CommandError("No active administrator (superuser) account exists.")

        if options["credentials_stdin"]:
            username, email, password = self._read_stdin_credentials()
        else:
            username, email, password = self._read_env_credentials()

        if not (username and email is not None and password):
            if options["non_interactive"] or not sys.stdin.isatty():
                raise CommandError(
                    "No active administrator exists and no bootstrap credentials were provided. "
                    "Set SAASFORGE_ADMIN_USERNAME, SAASFORGE_ADMIN_EMAIL, and "
                    "SAASFORGE_ADMIN_PASSWORD (or DJANGO_SUPERUSER_*), or run interactively."
                )
            username, email, password = self._prompt_credentials(User)

        self._validate_and_create(User, username, email, password)

    def _read_env_credentials(self):
        username = (
            os.environ.get("SAASFORGE_ADMIN_USERNAME")
            or os.environ.get("DJANGO_SUPERUSER_USERNAME")
            or ""
        ).strip()
        email_raw = os.environ.get("SAASFORGE_ADMIN_EMAIL")
        if email_raw is None:
            email_raw = os.environ.get("DJANGO_SUPERUSER_EMAIL")
        email = email_raw.strip() if email_raw is not None else None
        password = (
            os.environ.get("SAASFORGE_ADMIN_PASSWORD")
            or os.environ.get("DJANGO_SUPERUSER_PASSWORD")
            or ""
        )
        if username and email is None:
            email = ""
        return username, email, password

    def _read_stdin_credentials(self):
        raw = sys.stdin.read().strip()
        if not raw:
            raise CommandError("Expected JSON credentials on stdin, received empty input.")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise CommandError("Invalid JSON credentials supplied on stdin.") from exc
        if not isinstance(payload, dict):
            raise CommandError("Credentials payload must be a JSON object.")
        username = str(payload.get("username", "")).strip()
        email = str(payload.get("email", "")).strip()
        password = str(payload.get("password", ""))
        if not username or not password:
            raise CommandError("Credentials payload must include non-empty username and password.")
        return username, email, password

    def _prompt_credentials(self, User):
        self.stdout.write("No active administrator account found. Let's create one.")
        while True:
            username = input("Admin username: ").strip()
            if not username:
                self.stderr.write("Username cannot be blank.")
                continue
            if User.objects.using("default").filter(username=username).exists():
                self.stderr.write(f"User '{username}' already exists. Choose another username.")
                continue
            break

        while True:
            email = input("Admin email: ").strip()
            if not email:
                self.stderr.write("Email cannot be blank.")
                continue
            try:
                validate_email(email)
                break
            except ValidationError:
                self.stderr.write("Enter a valid email address.")

        while True:
            password = getpass.getpass("Admin password: ")
            confirm = getpass.getpass("Confirm admin password: ")
            if not password:
                self.stderr.write("Password cannot be blank.")
                continue
            if password != confirm:
                self.stderr.write("Passwords do not match. Please try again.")
                continue
            candidate = User(username=username, email=email)
            try:
                validate_password(password, user=candidate)
                break
            except ValidationError as exc:
                for message in exc.messages:
                    self.stderr.write(f"Password error: {message}")

        return username, email, password

    def _validate_and_create(self, User, username, email, password):
        if email:
            try:
                validate_email(email)
            except ValidationError as exc:
                raise CommandError(f"Invalid administrator email: {email}") from exc

        existing_user = User.objects.using("default").filter(username=username).first()
        if existing_user:
            raise CommandError(
                f"Cannot bootstrap administrator '{username}': user already exists without "
                "active superuser privileges."
            )

        candidate = User(username=username, email=email)
        try:
            validate_password(password, user=candidate)
        except ValidationError as exc:
            raise CommandError("; ".join(exc.messages)) from exc

        user = User.objects.db_manager("default").create_superuser(
            username=username,
            email=email,
            password=password,
        )
        self.stdout.write(
            self.style.SUCCESS(f"Created administrator account '{user.username}'.")
        )
