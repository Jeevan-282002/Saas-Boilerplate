from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class CRMSetting(models.Model):
    """Per-tenant CRM configuration stored inside the isolated tenant database."""

    default_currency = models.CharField(max_length=3, default="USD")
    fiscal_year_start_month = models.PositiveSmallIntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(12)],
    )
    enable_duplicate_email_check = models.BooleanField(default=True)
    auto_create_company_on_lead_convert = models.BooleanField(default=True)
    default_lead_source = models.CharField(max_length=32, default="website")
    stale_deal_days = models.PositiveIntegerField(
        default=30,
        validators=[MinValueValidator(1)],
    )
    updated_by_id = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        return f"CRM Settings ({self.default_currency})"


class Company(models.Model):
    """Tenant-scoped B2B organization/account profile."""

    class Size(models.TextChoices):
        XS = "1-10", "1-10"
        SMALL = "11-50", "11-50"
        MEDIUM = "51-200", "51-200"
        LARGE = "201-500", "201-500"
        ENTERPRISE = "500+", "500+"

    name = models.CharField(max_length=180, db_index=True)
    domain = models.CharField(max_length=255, blank=True, db_index=True)
    website = models.URLField(blank=True)
    industry = models.CharField(max_length=100, blank=True, db_index=True)
    company_size = models.CharField(max_length=16, choices=Size.choices, blank=True)
    phone = models.CharField(max_length=50, blank=True)
    email = models.EmailField(blank=True)
    address = models.CharField(max_length=255, blank=True)
    city = models.CharField(max_length=100, blank=True)
    state = models.CharField(max_length=100, blank=True)
    country = models.CharField(max_length=100, blank=True)
    annual_revenue = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    description = models.TextField(blank=True)
    owner_id = models.BigIntegerField(db_index=True)
    custom_fields = models.JSONField(default=dict, blank=True)
    is_archived = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "-created_at"]
        indexes = [
            models.Index(fields=["is_archived", "name"], name="crm_company_arch_name_idx"),
            models.Index(fields=["owner_id", "-created_at"], name="crm_company_owner_idx"),
        ]

    def __str__(self) -> str:
        return self.name


class PipelineStage(models.Model):
    """Configurable sales pipeline stage per tenant."""

    class StageType(models.TextChoices):
        OPEN = "open", "Open"
        WON = "won", "Won"
        LOST = "lost", "Lost"

    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=100, unique=True)
    order = models.PositiveIntegerField(default=0, db_index=True)
    probability = models.PositiveSmallIntegerField(
        default=10,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    stage_type = models.CharField(
        max_length=16,
        choices=StageType.choices,
        default=StageType.OPEN,
        db_index=True,
    )
    color = models.CharField(max_length=20, default="#6366f1")
    is_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["order", "id"]

    def __str__(self) -> str:
        return f"{self.name} ({self.probability}%)"


class Deal(models.Model):
    """Sales opportunity moving through tenant PipelineStages."""

    title = models.CharField(max_length=200, db_index=True)
    company = models.ForeignKey(
        Company,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="deals",
    )
    primary_contact = models.ForeignKey(
        "contacts.Contact",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="deals",
    )
    stage = models.ForeignKey(
        PipelineStage,
        on_delete=models.PROTECT,
        related_name="deals",
    )
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    currency = models.CharField(max_length=3, default="USD")
    probability = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    expected_close_date = models.DateField(null=True, blank=True, db_index=True)
    actual_close_date = models.DateField(null=True, blank=True)
    lost_reason = models.CharField(max_length=255, blank=True)
    source = models.CharField(max_length=64, blank=True)
    owner_id = models.BigIntegerField(db_index=True)
    assigned_to_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    position = models.PositiveIntegerField(default=0)
    custom_fields = models.JSONField(default=dict, blank=True)
    is_archived = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "-created_at"]
        indexes = [
            models.Index(fields=["stage", "is_archived"], name="crm_deal_stage_arch_idx"),
            models.Index(fields=["owner_id", "-created_at"], name="crm_deal_owner_idx"),
        ]

    @property
    def weighted_value(self) -> Decimal:
        prob = self.probability if self.probability is not None else self.stage.probability
        return (self.amount * Decimal(prob) / Decimal("100")).quantize(Decimal("0.01"))

    def __str__(self) -> str:
        return self.title


class Lead(models.Model):
    """Tenant-scoped prospective customer before qualification and conversion."""

    class Status(models.TextChoices):
        NEW = "new", "New"
        CONTACTED = "contacted", "Contacted"
        QUALIFIED = "qualified", "Qualified"
        UNQUALIFIED = "unqualified", "Unqualified"
        CONVERTED = "converted", "Converted"
        LOST = "lost", "Lost"

    class Source(models.TextChoices):
        WEBSITE = "website", "Website"
        REFERRAL = "referral", "Referral"
        OUTBOUND = "outbound", "Outbound"
        SOCIAL = "social", "Social"
        EVENT = "event", "Event"
        PARTNER = "partner", "Partner"
        OTHER = "other", "Other"

    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100, blank=True)
    email = models.EmailField(blank=True, db_index=True)
    phone = models.CharField(max_length=50, blank=True)
    company_name = models.CharField(max_length=180, blank=True)
    job_title = models.CharField(max_length=120, blank=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.NEW,
        db_index=True,
    )
    source = models.CharField(
        max_length=24,
        choices=Source.choices,
        default=Source.WEBSITE,
        db_index=True,
    )
    score = models.PositiveSmallIntegerField(
        default=0,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    estimated_value = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    owner_id = models.BigIntegerField(db_index=True)
    assigned_to_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    next_follow_up_at = models.DateTimeField(null=True, blank=True, db_index=True)
    notes_summary = models.TextField(blank=True)
    custom_fields = models.JSONField(default=dict, blank=True)
    converted_at = models.DateTimeField(null=True, blank=True)
    converted_contact = models.ForeignKey(
        "contacts.Contact",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="source_leads",
    )
    converted_company = models.ForeignKey(
        Company,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="source_leads",
    )
    converted_deal = models.ForeignKey(
        Deal,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="source_leads",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "-created_at"], name="crm_lead_status_created_idx"),
            models.Index(fields=["assigned_to_id", "status"], name="crm_lead_assignee_status_idx"),
        ]

    def __str__(self) -> str:
        full_name = f"{self.first_name} {self.last_name}".strip()
        return full_name or self.email or f"Lead #{self.pk}"


class Activity(models.Model):
    """Sales communications and customer touchpoints linked to CRM records."""

    class ActivityType(models.TextChoices):
        CALL = "call", "Call"
        MEETING = "meeting", "Meeting"
        EMAIL = "email", "Email"
        FOLLOW_UP = "follow_up", "Follow-up"
        DEMO = "demo", "Demo"

    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        COMPLETED = "completed", "Completed"
        CANCELED = "canceled", "Canceled"

    activity_type = models.CharField(
        max_length=20,
        choices=ActivityType.choices,
        default=ActivityType.CALL,
        db_index=True,
    )
    subject = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    outcome = models.CharField(max_length=200, blank=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.COMPLETED,
        db_index=True,
    )
    scheduled_at = models.DateTimeField(null=True, blank=True, db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    duration_minutes = models.PositiveIntegerField(null=True, blank=True)
    contact = models.ForeignKey(
        "contacts.Contact",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="activities",
    )
    company = models.ForeignKey(
        Company,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="activities",
    )
    lead = models.ForeignKey(
        Lead,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="activities",
    )
    deal = models.ForeignKey(
        Deal,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="activities",
    )
    owner_id = models.BigIntegerField(db_index=True)
    assigned_to_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-scheduled_at", "-created_at"]
        indexes = [
            models.Index(fields=["status", "scheduled_at"], name="crm_act_status_sched_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.get_activity_type_display()}: {self.subject}"


class CRMTask(models.Model):
    """Actionable CRM follow-up task with priority, due date, and Celery reminder support."""

    class Priority(models.TextChoices):
        LOW = "low", "Low"
        MEDIUM = "medium", "Medium"
        HIGH = "high", "High"
        URGENT = "urgent", "Urgent"

    class Status(models.TextChoices):
        TODO = "todo", "To Do"
        IN_PROGRESS = "in_progress", "In Progress"
        COMPLETED = "completed", "Completed"
        CANCELED = "canceled", "Canceled"

    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    priority = models.CharField(
        max_length=16,
        choices=Priority.choices,
        default=Priority.MEDIUM,
        db_index=True,
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.TODO,
        db_index=True,
    )
    due_at = models.DateTimeField(null=True, blank=True, db_index=True)
    reminder_at = models.DateTimeField(null=True, blank=True, db_index=True)
    reminder_sent_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    owner_id = models.BigIntegerField(db_index=True)
    assigned_to_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    contact = models.ForeignKey(
        "contacts.Contact",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="crm_tasks",
    )
    company = models.ForeignKey(
        Company,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="crm_tasks",
    )
    lead = models.ForeignKey(
        Lead,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="crm_tasks",
    )
    deal = models.ForeignKey(
        Deal,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="crm_tasks",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["status", "due_at", "-created_at"]
        indexes = [
            models.Index(
                fields=["status", "reminder_at", "reminder_sent_at"],
                name="crm_task_reminder_idx",
            ),
        ]

    def __str__(self) -> str:
        return self.title


class CRMNote(models.Model):
    """Rich note attached to one or more CRM entities."""

    content = models.TextField()
    is_pinned = models.BooleanField(default=False, db_index=True)
    author_id = models.BigIntegerField(db_index=True)
    contact = models.ForeignKey(
        "contacts.Contact",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="crm_notes",
    )
    company = models.ForeignKey(
        Company,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="crm_notes",
    )
    lead = models.ForeignKey(
        Lead,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="crm_notes",
    )
    deal = models.ForeignKey(
        Deal,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="crm_notes",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_pinned", "-created_at"]

    def __str__(self) -> str:
        return self.content[:50]


class CustomFieldDefinition(models.Model):
    """Tenant-configurable custom schema fields for CRM entities."""

    class EntityType(models.TextChoices):
        CONTACT = "contact", "Contact"
        COMPANY = "company", "Company"
        LEAD = "lead", "Lead"
        DEAL = "deal", "Deal"

    class FieldType(models.TextChoices):
        TEXT = "text", "Text"
        NUMBER = "number", "Number"
        DATE = "date", "Date"
        BOOLEAN = "boolean", "Boolean"
        SELECT = "select", "Select"

    entity_type = models.CharField(max_length=20, choices=EntityType.choices, db_index=True)
    key = models.SlugField(max_length=64)
    label = models.CharField(max_length=120)
    field_type = models.CharField(
        max_length=16,
        choices=FieldType.choices,
        default=FieldType.TEXT,
    )
    options = models.JSONField(default=list, blank=True)
    is_required = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True, db_index=True)
    display_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["entity_type", "display_order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["entity_type", "key"],
                name="crm_unique_custom_field_key",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.entity_type}.{self.key} ({self.field_type})"


class CRMChatMessage(models.Model):
    """Per-user persistent CRM assistant conversation history inside tenant DB."""

    class Role(models.TextChoices):
        USER = "user", "User"
        ASSISTANT = "assistant", "Assistant"

    user_id = models.BigIntegerField(db_index=True)
    role = models.CharField(max_length=16, choices=Role.choices)
    content = models.TextField()
    intent = models.CharField(max_length=64, blank=True)
    cards = models.JSONField(default=list, blank=True)
    mutated = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["user_id", "created_at"], name="crm_chat_user_created_idx"),
        ]

    def __str__(self) -> str:
        return f"[{self.role}] {self.content[:40]}"
