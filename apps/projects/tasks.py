import logging

from celery import shared_task
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail

logger = logging.getLogger(__name__)


@shared_task
def example_task(value: str) -> str:
    return value


@shared_task
def send_task_assignment_notification(
    task_id: int,
    task_title: str,
    assignee_id: int,
    tenant_slug: str,
    assigned_by_name: str,
) -> dict:
    """Send background notification when a task is assigned to a team member."""
    try:
        User = get_user_model()
        user = User.objects.using("default").filter(pk=assignee_id).first()
        if not user:
            logger.warning(
                "Task assignment notification skipped: User %s not found in default db.",
                assignee_id,
            )
            return {"status": "skipped", "reason": "user_not_found"}

        subject = f"[{tenant_slug}] New Task Assigned: {task_title}"
        message = (
            f"Hello {user.username},\n\n"
            f"You have been assigned to task '{task_title}' by {assigned_by_name} "
            f"in organization '{tenant_slug}'.\n\n"
            f"Log in to your SaaS dashboard to review and track this task."
        )
        recipient = [user.email] if user.email else []
        from_email = getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@saas.local")

        if recipient:
            send_mail(
                subject=subject,
                message=message,
                from_email=from_email,
                recipient_list=recipient,
                fail_silently=True,
            )
        logger.info(
            "Sent task assignment notification for task %s to user %s (%s).",
            task_id,
            user.username,
            user.email,
        )
        return {
            "status": "sent",
            "task_id": task_id,
            "assignee_id": assignee_id,
            "recipient": user.email,
        }
    except Exception as exc:
        logger.exception("Failed to send task notification: %s", exc)
        return {"status": "error", "error": str(exc)}
