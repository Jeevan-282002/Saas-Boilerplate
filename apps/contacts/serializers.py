from rest_framework import serializers

from apps.contacts.models import Contact, ContactNote


class ContactNoteSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContactNote
        fields = ["id", "content", "author_id", "created_at"]
        read_only_fields = ["id", "author_id", "created_at"]


class ContactSerializer(serializers.ModelSerializer):
    notes = ContactNoteSerializer(many=True, read_only=True)

    class Meta:
        model = Contact
        fields = [
            "id",
            "first_name",
            "last_name",
            "email",
            "company",
            "company_profile",
            "job_title",
            "phone",
            "lifecycle_stage",
            "lead_source",
            "tags",
            "custom_fields",
            "last_contacted_at",
            "is_archived",
            "owner_id",
            "notes",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "owner_id", "created_at", "updated_at"]

    def validate(self, attrs):
        company_profile = attrs.get("company_profile")
        if company_profile and not attrs.get("company"):
            attrs["company"] = company_profile.name
        return attrs
