import csv
import io
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.http import HttpResponse
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.contacts.models import Contact
from apps.crm.models import Company, Lead
from apps.crm.permissions import enforce_crm_quota
from apps.crm.services import ensure_crm_settings
from apps.tenants.audit import log_audit_event

FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
MAX_IMPORT_ROWS = 2000


def sanitize_csv_cell(value: Any) -> str:
    """Prevent spreadsheet formula injection while rendering CSV cell values safely."""
    if value is None:
        return ""
    text = str(value)
    if text and text[0] in FORMULA_PREFIXES:
        return "'" + text
    return text


def stream_csv_response(filename: str, headers: list[str], rows: list[list[Any]]) -> HttpResponse:
    """Build a downloadable UTF-8 CSV response with sanitized cells."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([sanitize_csv_cell(h) for h in headers])
    for row in rows:
        writer.writerow([sanitize_csv_cell(cell) for cell in row])
    response = HttpResponse(buffer.getvalue(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def parse_csv_input(request, max_rows: int = MAX_IMPORT_ROWS) -> list[dict[str, str]]:
    """Parse an uploaded CSV file or JSON csv_content payload into stripped dicts."""
    raw_text = ""
    uploaded = request.FILES.get("file") if hasattr(request, "FILES") else None
    if uploaded is not None:
        raw_bytes = uploaded.read()
        try:
            raw_text = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValidationError({"file": "CSV file must be UTF-8 encoded."}) from exc
    elif isinstance(request.data, dict) and isinstance(request.data.get("csv_content"), str):
        raw_text = request.data["csv_content"].lstrip("\ufeff")
    else:
        raise ValidationError({"file": "Upload a CSV 'file' or provide 'csv_content'."})

    if not raw_text.strip():
        raise ValidationError({"file": "CSV content is empty."})

    reader = csv.DictReader(io.StringIO(raw_text))
    if not reader.fieldnames:
        raise ValidationError({"file": "CSV header row is missing."})

    normalized_rows: list[dict[str, str]] = []
    for idx, row in enumerate(reader, start=1):
        if idx > max_rows:
            raise ValidationError(
                {"file": f"Import exceeds the maximum limit of {max_rows} rows per upload."}
            )
        cleaned = {
            (k or "").strip().lower(): (v or "").strip()
            for k, v in row.items()
            if k is not None
        }
        if any(cleaned.values()):
            normalized_rows.append(cleaned)
    return normalized_rows


def import_contacts_csv(
    rows: list[dict[str, str]],
    tenant,
    actor,
    dry_run: bool = False,
    request=None,
) -> dict[str, Any]:
    """Validate and import CSV Contact rows into the active tenant database."""
    tenant_db = tenant.database_alias
    crm_settings = ensure_crm_settings(tenant_db)
    created = 0
    skipped = 0
    errors: list[dict[str, Any]] = []
    seen_emails: set[str] = set()

    for idx, row in enumerate(rows, start=2):
        first_name = row.get("first_name", "").strip()
        if not first_name:
            errors.append({"row": idx, "error": "Missing required 'first_name'."})
            continue
        email = row.get("email", "").strip().lower()
        if email:
            try:
                validate_email(email)
            except DjangoValidationError:
                errors.append({"row": idx, "error": f"Invalid email '{email}'."})
                continue
            if crm_settings.enable_duplicate_email_check:
                exists = email in seen_emails or Contact.objects.using(tenant_db).filter(
                    email__iexact=email,
                    is_archived=False,
                ).exists()
                if exists:
                    skipped += 1
                    continue
                seen_emails.add(email)

        if not dry_run:
            try:
                enforce_crm_quota(tenant, "contacts")
            except PermissionDenied as exc:
                errors.append({"row": idx, "error": str(exc.detail)})
                break

            company_name = row.get("company", "").strip()
            company_obj = None
            if company_name:
                company_obj = Company.objects.using(tenant_db).filter(
                    name__iexact=company_name,
                    is_archived=False,
                ).first()

            stage = row.get("lifecycle_stage", "lead").strip().lower()
            valid_stages = {choice[0] for choice in Contact.LifecycleStage.choices}
            if stage not in valid_stages:
                stage = Contact.LifecycleStage.LEAD

            Contact.objects.using(tenant_db).create(
                first_name=first_name[:100],
                last_name=row.get("last_name", "")[:100],
                email=email,
                phone=row.get("phone", "")[:50],
                company=company_name[:150],
                company_profile=company_obj,
                job_title=row.get("job_title", "")[:120],
                lifecycle_stage=stage,
                lead_source=row.get("lead_source", "")[:64],
                owner_id=actor.pk,
            )
        created += 1

    if not dry_run and created > 0:
        log_audit_event(
            tenant=tenant,
            action="crm.import.completed",
            resource_type="contact",
            resource_id="",
            actor=actor,
            metadata={"created": created, "skipped": skipped, "error_count": len(errors)},
            request=request,
        )

    return {"created": created, "skipped": skipped, "dry_run": dry_run, "errors": errors}


def import_leads_csv(
    rows: list[dict[str, str]],
    tenant,
    actor,
    dry_run: bool = False,
    request=None,
) -> dict[str, Any]:
    """Validate and import CSV Lead rows into the active tenant database."""
    tenant_db = tenant.database_alias
    created = 0
    skipped = 0
    errors: list[dict[str, Any]] = []
    seen_emails: set[str] = set()
    valid_sources = {choice[0] for choice in Lead.Source.choices}
    valid_statuses = {choice[0] for choice in Lead.Status.choices}

    for idx, row in enumerate(rows, start=2):
        first_name = row.get("first_name", "").strip()
        if not first_name:
            errors.append({"row": idx, "error": "Missing required 'first_name'."})
            continue
        email = row.get("email", "").strip().lower()
        if email:
            try:
                validate_email(email)
            except DjangoValidationError:
                errors.append({"row": idx, "error": f"Invalid email '{email}'."})
                continue
            if (
                email in seen_emails
                or Lead.objects.using(tenant_db).filter(email__iexact=email).exists()
            ):
                skipped += 1
                continue
            seen_emails.add(email)

        score_raw = row.get("score", "0").strip() or "0"
        try:
            score = int(score_raw)
            if not (0 <= score <= 100):
                raise ValueError()
        except ValueError:
            errors.append({"row": idx, "error": f"Score '{score_raw}' must be 0-100."})
            continue

        if not dry_run:
            try:
                enforce_crm_quota(tenant, "leads")
            except PermissionDenied as exc:
                errors.append({"row": idx, "error": str(exc.detail)})
                break

            source = row.get("source", "website").strip().lower()
            if source not in valid_sources:
                source = Lead.Source.OTHER
            lead_status = row.get("status", "new").strip().lower()
            if lead_status not in valid_statuses:
                lead_status = Lead.Status.NEW

            Lead.objects.using(tenant_db).create(
                first_name=first_name[:100],
                last_name=row.get("last_name", "")[:100],
                email=email,
                phone=row.get("phone", "")[:50],
                company_name=row.get("company_name", "")[:180],
                job_title=row.get("job_title", "")[:120],
                source=source,
                status=lead_status,
                score=score,
                owner_id=actor.pk,
            )
        created += 1

    if not dry_run and created > 0:
        log_audit_event(
            tenant=tenant,
            action="crm.import.completed",
            resource_type="lead",
            resource_id="",
            actor=actor,
            metadata={"created": created, "skipped": skipped, "error_count": len(errors)},
            request=request,
        )

    return {"created": created, "skipped": skipped, "dry_run": dry_run, "errors": errors}
