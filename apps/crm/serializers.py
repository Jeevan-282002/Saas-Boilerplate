from typing import Any

from django.utils.text import slugify
from rest_framework import serializers

from apps.contacts.models import Contact
from apps.crm.models import (
    Activity,
    Company,
    CRMChatMessage,
    CRMNote,
    CRMSetting,
    CRMTask,
    CustomFieldDefinition,
    Deal,
    Lead,
    PipelineStage,
)
from apps.crm.permissions import validate_org_member_id
from apps.crm.services import (
    ensure_crm_settings,
    resolve_central_users_map,
    validate_entity_custom_fields,
)


class CentralUserResolverMixin:
    """Resolve central auth user summaries once per serializer instance or batch."""

    user_id_fields: tuple[str, ...] = ("owner_id",)

    def _ensure_users_cache(self) -> dict[int, dict[str, Any]]:
        if "_crm_users_cache" not in self.context:
            ids: set[int] = set()
            instance = getattr(self, "instance", None)
            if instance is not None:
                items = instance if isinstance(instance, (list, tuple)) else [instance]
                if hasattr(instance, "__iter__") and not hasattr(instance, "_meta"):
                    items = list(instance)
                for obj in items:
                    for field in self.user_id_fields:
                        val = getattr(obj, field, None)
                        if val is not None:
                            ids.add(int(val))
            self.context["_crm_users_cache"] = resolve_central_users_map(ids)
        return self.context["_crm_users_cache"]

    def get_user_summary(self, user_id: int | None) -> dict[str, Any] | None:
        if user_id is None:
            return None
        cache = self._ensure_users_cache()
        uid = int(user_id)
        if uid not in cache:
            cache.update(resolve_central_users_map([uid]))
        return cache.get(uid)


class CRMSettingSerializer(serializers.ModelSerializer):
    updated_by_detail = serializers.SerializerMethodField()

    class Meta:
        model = CRMSetting
        fields = [
            "id",
            "default_currency",
            "fiscal_year_start_month",
            "enable_duplicate_email_check",
            "auto_create_company_on_lead_convert",
            "default_lead_source",
            "stale_deal_days",
            "updated_by_id",
            "updated_by_detail",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "updated_by_id", "updated_by_detail", "created_at", "updated_at"]

    def get_updated_by_detail(self, obj):
        if not obj.updated_by_id:
            return None
        users = resolve_central_users_map([obj.updated_by_id])
        return users.get(int(obj.updated_by_id))

    def validate_default_currency(self, value: str) -> str:
        cleaned = value.strip().upper()
        if len(cleaned) != 3 or not cleaned.isalpha():
            raise serializers.ValidationError("Currency must be a 3-letter ISO code (e.g. USD).")
        return cleaned


class CompanySerializer(CentralUserResolverMixin, serializers.ModelSerializer):
    user_id_fields = ("owner_id",)
    owner_detail = serializers.SerializerMethodField()
    contacts_count = serializers.IntegerField(
        source="annotated_contacts_count",
        read_only=True,
        default=0,
    )

    class Meta:
        model = Company
        fields = [
            "id",
            "name",
            "domain",
            "website",
            "industry",
            "company_size",
            "phone",
            "email",
            "address",
            "city",
            "state",
            "country",
            "annual_revenue",
            "description",
            "owner_id",
            "owner_detail",
            "contacts_count",
            "custom_fields",
            "is_archived",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "owner_detail", "contacts_count", "created_at", "updated_at"]
        extra_kwargs = {"owner_id": {"required": False}}

    def get_owner_detail(self, obj):
        return self.get_user_summary(obj.owner_id)

    def validate_domain(self, value: str) -> str:
        return value.strip().lower()

    def validate_owner_id(self, value):
        request = self.context.get("request")
        if request and getattr(request, "tenant", None):
            return validate_org_member_id(request.tenant, value, field_name="owner_id")
        return value

    def validate(self, attrs):
        request = self.context.get("request")
        tenant = getattr(request, "tenant", None) if request else None
        if tenant:
            tenant_db = tenant.database_alias
            domain = attrs.get("domain")
            name = attrs.get("name")
            if domain:
                qs = Company.objects.using(tenant_db).filter(
                    domain__iexact=domain,
                    is_archived=False,
                )
                if self.instance:
                    qs = qs.exclude(pk=self.instance.pk)
                if qs.exists():
                    raise serializers.ValidationError(
                        {"domain": f"A company with domain '{domain}' already exists."}
                    )
            elif name:
                qs = Company.objects.using(tenant_db).filter(
                    name__iexact=name.strip(),
                    is_archived=False,
                )
                if self.instance:
                    qs = qs.exclude(pk=self.instance.pk)
                if qs.exists():
                    raise serializers.ValidationError(
                        {"name": f"A company named '{name.strip()}' already exists."}
                    )
            if "custom_fields" in attrs or self.instance is None:
                attrs["custom_fields"] = validate_entity_custom_fields(
                    CustomFieldDefinition.EntityType.COMPANY,
                    attrs.get("custom_fields"),
                    tenant_db,
                    existing=self.instance.custom_fields if self.instance else None,
                    is_partial=self.partial,
                )
        return attrs


class CRMContactSerializer(CentralUserResolverMixin, serializers.ModelSerializer):
    user_id_fields = ("owner_id",)
    owner_detail = serializers.SerializerMethodField()
    company_profile_detail = serializers.SerializerMethodField()
    full_name = serializers.SerializerMethodField()

    class Meta:
        model = Contact
        fields = [
            "id",
            "first_name",
            "last_name",
            "full_name",
            "email",
            "company",
            "company_profile",
            "company_profile_detail",
            "job_title",
            "phone",
            "lifecycle_stage",
            "lead_source",
            "tags",
            "custom_fields",
            "last_contacted_at",
            "is_archived",
            "owner_id",
            "owner_detail",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "full_name",
            "company_profile_detail",
            "owner_detail",
            "created_at",
            "updated_at",
        ]
        extra_kwargs = {"owner_id": {"required": False}}

    def get_owner_detail(self, obj):
        return self.get_user_summary(obj.owner_id)

    def get_company_profile_detail(self, obj):
        if obj.company_profile_id and obj.company_profile:
            return {
                "id": obj.company_profile.pk,
                "name": obj.company_profile.name,
                "domain": obj.company_profile.domain,
            }
        return None

    def get_full_name(self, obj):
        return f"{obj.first_name} {obj.last_name}".strip()

    def validate_email(self, value: str) -> str:
        return value.strip().lower()

    def validate_tags(self, value):
        if value is None:
            return []
        if not isinstance(value, list) or not all(isinstance(tag, str) for tag in value):
            raise serializers.ValidationError("Tags must be a list of strings.")
        return [tag.strip() for tag in value if tag.strip()]

    def validate_owner_id(self, value):
        request = self.context.get("request")
        if request and getattr(request, "tenant", None):
            return validate_org_member_id(request.tenant, value, field_name="owner_id")
        return value

    def validate(self, attrs):
        request = self.context.get("request")
        tenant = getattr(request, "tenant", None) if request else None
        company_profile = attrs.get("company_profile")
        if company_profile and not attrs.get("company"):
            attrs["company"] = company_profile.name

        if tenant:
            tenant_db = tenant.database_alias
            if company_profile:
                if not Company.objects.using(tenant_db).filter(pk=company_profile.pk).exists():
                    raise serializers.ValidationError(
                        {"company_profile": "Company does not belong to this organization."}
                    )
            email = attrs.get("email")
            if email:
                crm_settings = ensure_crm_settings(tenant_db)
                if crm_settings.enable_duplicate_email_check:
                    qs = Contact.objects.using(tenant_db).filter(
                        email__iexact=email,
                        is_archived=False,
                    )
                    if self.instance:
                        qs = qs.exclude(pk=self.instance.pk)
                    if qs.exists():
                        raise serializers.ValidationError(
                            {"email": f"A contact with email '{email}' already exists."}
                        )
            if "custom_fields" in attrs or self.instance is None:
                attrs["custom_fields"] = validate_entity_custom_fields(
                    CustomFieldDefinition.EntityType.CONTACT,
                    attrs.get("custom_fields"),
                    tenant_db,
                    existing=self.instance.custom_fields if self.instance else None,
                    is_partial=self.partial,
                )
        return attrs


class LeadSerializer(CentralUserResolverMixin, serializers.ModelSerializer):
    user_id_fields = ("owner_id", "assigned_to_id")
    owner_detail = serializers.SerializerMethodField()
    assigned_to_detail = serializers.SerializerMethodField()
    full_name = serializers.SerializerMethodField()
    converted_contact_detail = serializers.SerializerMethodField()
    converted_company_detail = serializers.SerializerMethodField()
    converted_deal_detail = serializers.SerializerMethodField()

    class Meta:
        model = Lead
        fields = [
            "id",
            "first_name",
            "last_name",
            "full_name",
            "email",
            "phone",
            "company_name",
            "job_title",
            "status",
            "source",
            "score",
            "estimated_value",
            "owner_id",
            "owner_detail",
            "assigned_to_id",
            "assigned_to_detail",
            "next_follow_up_at",
            "notes_summary",
            "custom_fields",
            "converted_at",
            "converted_contact",
            "converted_contact_detail",
            "converted_company",
            "converted_company_detail",
            "converted_deal",
            "converted_deal_detail",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "full_name",
            "owner_detail",
            "assigned_to_detail",
            "converted_at",
            "converted_contact",
            "converted_contact_detail",
            "converted_company",
            "converted_company_detail",
            "converted_deal",
            "converted_deal_detail",
            "created_at",
            "updated_at",
        ]
        extra_kwargs = {"owner_id": {"required": False}}

    def get_owner_detail(self, obj):
        return self.get_user_summary(obj.owner_id)

    def get_assigned_to_detail(self, obj):
        return self.get_user_summary(obj.assigned_to_id)

    def get_full_name(self, obj):
        return f"{obj.first_name} {obj.last_name}".strip()

    def get_converted_contact_detail(self, obj):
        if obj.converted_contact_id and obj.converted_contact:
            contact = obj.converted_contact
            return {
                "id": contact.pk,
                "name": f"{contact.first_name} {contact.last_name}".strip(),
                "email": contact.email,
            }
        return None

    def get_converted_company_detail(self, obj):
        if obj.converted_company_id and obj.converted_company:
            return {
                "id": obj.converted_company.pk,
                "name": obj.converted_company.name,
            }
        return None

    def get_converted_deal_detail(self, obj):
        if obj.converted_deal_id and obj.converted_deal:
            return {
                "id": obj.converted_deal.pk,
                "title": obj.converted_deal.title,
                "amount": str(obj.converted_deal.amount),
            }
        return None

    def validate_email(self, value: str) -> str:
        return value.strip().lower()

    def validate_owner_id(self, value):
        request = self.context.get("request")
        if request and getattr(request, "tenant", None):
            return validate_org_member_id(request.tenant, value, field_name="owner_id")
        return value

    def validate_assigned_to_id(self, value):
        request = self.context.get("request")
        if request and getattr(request, "tenant", None):
            return validate_org_member_id(request.tenant, value, field_name="assigned_to_id")
        return value

    def validate(self, attrs):
        request = self.context.get("request")
        tenant = getattr(request, "tenant", None) if request else None
        if tenant and ("custom_fields" in attrs or self.instance is None):
            attrs["custom_fields"] = validate_entity_custom_fields(
                CustomFieldDefinition.EntityType.LEAD,
                attrs.get("custom_fields"),
                tenant.database_alias,
                existing=self.instance.custom_fields if self.instance else None,
                is_partial=self.partial,
            )
        return attrs


class LeadConvertSerializer(serializers.Serializer):
    create_company = serializers.BooleanField(default=True)
    existing_company_id = serializers.IntegerField(required=False, allow_null=True)
    create_deal = serializers.BooleanField(default=False)
    deal_title = serializers.CharField(max_length=200, required=False, allow_blank=True)
    deal_amount = serializers.DecimalField(
        max_digits=14,
        decimal_places=2,
        required=False,
        allow_null=True,
        min_value=0,
    )
    stage_id = serializers.IntegerField(required=False, allow_null=True)


class PipelineStageSerializer(serializers.ModelSerializer):
    class Meta:
        model = PipelineStage
        fields = [
            "id",
            "name",
            "slug",
            "order",
            "probability",
            "stage_type",
            "color",
            "is_default",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]
        extra_kwargs = {"slug": {"required": False}}

    def validate(self, attrs):
        request = self.context.get("request")
        tenant = getattr(request, "tenant", None) if request else None
        raw_slug = attrs.get("slug") or (
            slugify(attrs["name"]) if attrs.get("name") else None
        )
        if raw_slug is not None:
            attrs["slug"] = raw_slug
        if tenant and raw_slug:
            qs = PipelineStage.objects.using(tenant.database_alias).filter(slug=raw_slug)
            if self.instance:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError(
                    {"slug": f"Stage with slug '{raw_slug}' already exists."}
                )
        return attrs


class StageReorderItemSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    order = serializers.IntegerField(min_value=0)


class DealSerializer(CentralUserResolverMixin, serializers.ModelSerializer):
    user_id_fields = ("owner_id", "assigned_to_id")
    owner_detail = serializers.SerializerMethodField()
    assigned_to_detail = serializers.SerializerMethodField()
    stage_detail = serializers.SerializerMethodField()
    company_detail = serializers.SerializerMethodField()
    primary_contact_detail = serializers.SerializerMethodField()
    weighted_value = serializers.DecimalField(
        max_digits=14,
        decimal_places=2,
        read_only=True,
    )

    class Meta:
        model = Deal
        fields = [
            "id",
            "title",
            "company",
            "company_detail",
            "primary_contact",
            "primary_contact_detail",
            "stage",
            "stage_detail",
            "amount",
            "currency",
            "probability",
            "weighted_value",
            "expected_close_date",
            "actual_close_date",
            "lost_reason",
            "source",
            "owner_id",
            "owner_detail",
            "assigned_to_id",
            "assigned_to_detail",
            "position",
            "custom_fields",
            "is_archived",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "company_detail",
            "primary_contact_detail",
            "stage_detail",
            "weighted_value",
            "owner_detail",
            "assigned_to_detail",
            "created_at",
            "updated_at",
        ]
        extra_kwargs = {
            "owner_id": {"required": False},
            "currency": {"required": False},
        }

    def get_owner_detail(self, obj):
        return self.get_user_summary(obj.owner_id)

    def get_assigned_to_detail(self, obj):
        return self.get_user_summary(obj.assigned_to_id)

    def get_stage_detail(self, obj):
        if obj.stage_id and obj.stage:
            return {
                "id": obj.stage.pk,
                "name": obj.stage.name,
                "slug": obj.stage.slug,
                "stage_type": obj.stage.stage_type,
                "probability": obj.stage.probability,
                "color": obj.stage.color,
            }
        return None

    def get_company_detail(self, obj):
        if obj.company_id and obj.company:
            return {"id": obj.company.pk, "name": obj.company.name, "domain": obj.company.domain}
        return None

    def get_primary_contact_detail(self, obj):
        if obj.primary_contact_id and obj.primary_contact:
            c = obj.primary_contact
            return {
                "id": c.pk,
                "name": f"{c.first_name} {c.last_name}".strip(),
                "email": c.email,
            }
        return None

    def validate_currency(self, value: str) -> str:
        cleaned = value.strip().upper()
        if len(cleaned) != 3 or not cleaned.isalpha():
            raise serializers.ValidationError("Currency must be a 3-letter ISO code.")
        return cleaned

    def validate_owner_id(self, value):
        request = self.context.get("request")
        if request and getattr(request, "tenant", None):
            return validate_org_member_id(request.tenant, value, field_name="owner_id")
        return value

    def validate_assigned_to_id(self, value):
        request = self.context.get("request")
        if request and getattr(request, "tenant", None):
            return validate_org_member_id(request.tenant, value, field_name="assigned_to_id")
        return value

    def validate(self, attrs):
        request = self.context.get("request")
        tenant = getattr(request, "tenant", None) if request else None
        if tenant:
            tenant_db = tenant.database_alias
            stage = attrs.get("stage")
            if stage and not PipelineStage.objects.using(tenant_db).filter(pk=stage.pk).exists():
                raise serializers.ValidationError(
                    {"stage": "Pipeline stage does not belong to this organization."}
                )
            company = attrs.get("company")
            if company and not Company.objects.using(tenant_db).filter(pk=company.pk).exists():
                raise serializers.ValidationError(
                    {"company": "Company does not belong to this organization."}
                )
            contact = attrs.get("primary_contact")
            if contact and not Contact.objects.using(tenant_db).filter(pk=contact.pk).exists():
                raise serializers.ValidationError(
                    {"primary_contact": "Contact does not belong to this organization."}
                )
            if "custom_fields" in attrs or self.instance is None:
                attrs["custom_fields"] = validate_entity_custom_fields(
                    CustomFieldDefinition.EntityType.DEAL,
                    attrs.get("custom_fields"),
                    tenant_db,
                    existing=self.instance.custom_fields if self.instance else None,
                    is_partial=self.partial,
                )
        return attrs


class DealMoveStageSerializer(serializers.Serializer):
    stage_id = serializers.IntegerField()
    position = serializers.IntegerField(min_value=0, required=False, allow_null=True)
    lost_reason = serializers.CharField(max_length=255, required=False, allow_blank=True)


def _validate_tenant_entity_links(
    attrs: dict[str, Any],
    tenant_db: str,
    instance=None,
    require_any: bool = False,
) -> None:
    link_models = {
        "contact": Contact,
        "company": Company,
        "lead": Lead,
        "deal": Deal,
    }
    resolved_any = False
    for field, model_cls in link_models.items():
        if field in attrs:
            obj = attrs[field]
            if obj is not None:
                if not model_cls.objects.using(tenant_db).filter(pk=obj.pk).exists():
                    raise serializers.ValidationError(
                        {field: f"Selected {field} does not belong to this organization."}
                    )
                resolved_any = True
        elif instance is not None and getattr(instance, f"{field}_id", None):
            resolved_any = True

    if require_any and not resolved_any:
        raise serializers.ValidationError(
            {
                "non_field_errors": [
                    "Link this item to at least one Contact, Company, Lead, or Deal."
                ]
            }
        )


class ActivitySerializer(CentralUserResolverMixin, serializers.ModelSerializer):
    user_id_fields = ("owner_id", "assigned_to_id")
    owner_detail = serializers.SerializerMethodField()
    assigned_to_detail = serializers.SerializerMethodField()

    class Meta:
        model = Activity
        fields = [
            "id",
            "activity_type",
            "subject",
            "description",
            "outcome",
            "status",
            "scheduled_at",
            "completed_at",
            "duration_minutes",
            "contact",
            "company",
            "lead",
            "deal",
            "owner_id",
            "owner_detail",
            "assigned_to_id",
            "assigned_to_detail",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "owner_detail",
            "assigned_to_detail",
            "created_at",
            "updated_at",
        ]
        extra_kwargs = {"owner_id": {"required": False}}

    def get_owner_detail(self, obj):
        return self.get_user_summary(obj.owner_id)

    def get_assigned_to_detail(self, obj):
        return self.get_user_summary(obj.assigned_to_id)

    def validate_owner_id(self, value):
        request = self.context.get("request")
        if request and getattr(request, "tenant", None):
            return validate_org_member_id(request.tenant, value, field_name="owner_id")
        return value

    def validate_assigned_to_id(self, value):
        request = self.context.get("request")
        if request and getattr(request, "tenant", None):
            return validate_org_member_id(request.tenant, value, field_name="assigned_to_id")
        return value

    def validate(self, attrs):
        request = self.context.get("request")
        tenant = getattr(request, "tenant", None) if request else None
        if tenant:
            _validate_tenant_entity_links(
                attrs,
                tenant.database_alias,
                instance=self.instance,
                require_any=True,
            )
        return attrs


class CRMTaskSerializer(CentralUserResolverMixin, serializers.ModelSerializer):
    user_id_fields = ("owner_id", "assigned_to_id")
    owner_detail = serializers.SerializerMethodField()
    assigned_to_detail = serializers.SerializerMethodField()

    class Meta:
        model = CRMTask
        fields = [
            "id",
            "title",
            "description",
            "priority",
            "status",
            "due_at",
            "reminder_at",
            "reminder_sent_at",
            "completed_at",
            "owner_id",
            "owner_detail",
            "assigned_to_id",
            "assigned_to_detail",
            "contact",
            "company",
            "lead",
            "deal",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "reminder_sent_at",
            "completed_at",
            "owner_detail",
            "assigned_to_detail",
            "created_at",
            "updated_at",
        ]
        extra_kwargs = {"owner_id": {"required": False}}

    def get_owner_detail(self, obj):
        return self.get_user_summary(obj.owner_id)

    def get_assigned_to_detail(self, obj):
        return self.get_user_summary(obj.assigned_to_id)

    def validate_owner_id(self, value):
        request = self.context.get("request")
        if request and getattr(request, "tenant", None):
            return validate_org_member_id(request.tenant, value, field_name="owner_id")
        return value

    def validate_assigned_to_id(self, value):
        request = self.context.get("request")
        if request and getattr(request, "tenant", None):
            return validate_org_member_id(request.tenant, value, field_name="assigned_to_id")
        return value

    def validate(self, attrs):
        request = self.context.get("request")
        tenant = getattr(request, "tenant", None) if request else None
        if tenant:
            _validate_tenant_entity_links(
                attrs,
                tenant.database_alias,
                instance=self.instance,
                require_any=False,
            )
        return attrs


class CRMNoteSerializer(CentralUserResolverMixin, serializers.ModelSerializer):
    user_id_fields = ("author_id",)
    author_detail = serializers.SerializerMethodField()

    class Meta:
        model = CRMNote
        fields = [
            "id",
            "content",
            "is_pinned",
            "author_id",
            "author_detail",
            "contact",
            "company",
            "lead",
            "deal",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "author_id", "author_detail", "created_at", "updated_at"]

    def get_author_detail(self, obj):
        return self.get_user_summary(obj.author_id)

    def validate_content(self, value: str) -> str:
        if not value.strip():
            raise serializers.ValidationError("Note content cannot be empty.")
        return value.strip()

    def validate(self, attrs):
        request = self.context.get("request")
        tenant = getattr(request, "tenant", None) if request else None
        if tenant:
            _validate_tenant_entity_links(
                attrs,
                tenant.database_alias,
                instance=self.instance,
                require_any=True,
            )
        return attrs


class CustomFieldDefinitionSerializer(serializers.ModelSerializer):
    class Meta:
        model = CustomFieldDefinition
        fields = [
            "id",
            "entity_type",
            "key",
            "label",
            "field_type",
            "options",
            "is_required",
            "is_active",
            "display_order",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]
        validators = []
        extra_kwargs = {"key": {"required": False, "allow_blank": True}}

    def validate(self, attrs):
        request = self.context.get("request")
        tenant = getattr(request, "tenant", None) if request else None
        raw_key = attrs.get("key") or (
            slugify(attrs["label"]).replace("-", "_") if attrs.get("label") else None
        )
        if raw_key is not None:
            attrs["key"] = raw_key

        entity_type = attrs.get(
            "entity_type",
            self.instance.entity_type if self.instance else None,
        )
        field_type = attrs.get(
            "field_type",
            self.instance.field_type if self.instance else None,
        )
        options = attrs.get(
            "options",
            self.instance.options if self.instance else [],
        )
        if field_type == CustomFieldDefinition.FieldType.SELECT:
            cleaned_opts = (
                [str(o).strip() for o in options if str(o).strip()]
                if isinstance(options, list)
                else []
            )
            if not cleaned_opts:
                raise serializers.ValidationError(
                    {"options": "Select fields require a non-empty list of option strings."}
                )
            attrs["options"] = cleaned_opts
        elif "options" in attrs and not isinstance(options, list):
            raise serializers.ValidationError({"options": "Options must be a list."})

        if tenant and entity_type and raw_key:
            qs = CustomFieldDefinition.objects.using(tenant.database_alias).filter(
                entity_type=entity_type,
                key=raw_key,
            )
            if self.instance:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError(
                    {"key": f"Custom field '{raw_key}' already exists for {entity_type}."}
                )
        return attrs


class CRMChatInputSerializer(serializers.Serializer):
    message = serializers.CharField(max_length=2000, trim_whitespace=True)


class CRMChatMessageSerializer(serializers.ModelSerializer):
    class Meta:
        model = CRMChatMessage
        fields = ["id", "role", "content", "intent", "cards", "mutated", "created_at"]
        read_only_fields = fields
