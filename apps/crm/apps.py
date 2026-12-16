from django.apps import AppConfig


def _safe_count(model_getter, tenant_database: str) -> int:
    try:
        model = model_getter()
        return model.objects.using(tenant_database).count()
    except Exception:
        return 0


class CrmConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.crm"

    def ready(self):
        from apps.subscriptions.quota import quota_registry

        def _count_companies(subscription, tenant_database):
            from apps.crm.models import Company

            return Company.objects.using(tenant_database).filter(is_archived=False).count()

        def _count_leads(subscription, tenant_database):
            from apps.crm.models import Lead

            return Lead.objects.using(tenant_database).count()

        def _count_deals(subscription, tenant_database):
            from apps.crm.models import Deal

            return Deal.objects.using(tenant_database).filter(is_archived=False).count()

        quota_registry.register(
            "companies",
            counter=lambda sub, db: _safe_count(
                lambda: _import_model("Company"),
                db,
            )
            if not _model_exists("Company")
            else _count_companies(sub, db),
            limit_key="companies",
            display_name="CRM Companies",
        )
        quota_registry.register(
            "leads",
            counter=lambda sub, db: _safe_count(
                lambda: _import_model("Lead"),
                db,
            )
            if not _model_exists("Lead")
            else _count_leads(sub, db),
            limit_key="leads",
            display_name="CRM Leads",
        )
        quota_registry.register(
            "deals",
            counter=lambda sub, db: _safe_count(
                lambda: _import_model("Deal"),
                db,
            )
            if not _model_exists("Deal")
            else _count_deals(sub, db),
            limit_key="deals",
            display_name="CRM Deals",
        )


def _import_model(name: str):
    from apps.crm import models

    return getattr(models, name)


def _model_exists(name: str) -> bool:
    from apps.crm import models

    return hasattr(models, name)
