from django.apps import AppConfig


class ProjectsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.projects"

    def ready(self):
        from apps.subscriptions.quota import quota_registry

        def _count_projects(subscription, tenant_database):
            from apps.projects.models import Project

            return Project.objects.using(tenant_database).count()

        quota_registry.register(
            "projects",
            counter=_count_projects,
            limit_key="projects",
            display_name="Projects",
        )
