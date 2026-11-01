from rest_framework import serializers

from apps.projects.models import Project, Task


class ProjectSerializer(serializers.ModelSerializer):
    tasks_count = serializers.IntegerField(source="tasks.count", read_only=True)

    class Meta:
        model = Project
        fields = ["id", "name", "description", "owner", "tasks_count", "created_at", "updated_at"]
        read_only_fields = ["id", "owner", "tasks_count", "created_at", "updated_at"]


class TaskSerializer(serializers.ModelSerializer):
    project_name = serializers.CharField(source="project.name", read_only=True)

    class Meta:
        model = Task
        fields = [
            "id",
            "project",
            "project_name",
            "title",
            "description",
            "status",
            "priority",
            "assignee_id",
            "created_by",
            "due_date",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "project_name", "created_by", "created_at", "updated_at"]
