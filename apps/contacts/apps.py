from django.apps import AppConfig


class ContactsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.contacts"

    def ready(self):
        from apps.subscriptions.quota import quota_registry

        def _count_contacts(subscription, tenant_database):
            from apps.contacts.models import Contact

            return Contact.objects.using(tenant_database).count()

        quota_registry.register(
            "contacts",
            counter=_count_contacts,
            limit_key="contacts",
            display_name="CRM Contacts",
        )
