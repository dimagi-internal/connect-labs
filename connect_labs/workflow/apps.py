from django.apps import AppConfig


class WorkflowConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "connect_labs.workflow"

    def ready(self):
        from django.core import checks

        from connect_labs.workflow.sandbox import check_sandbox_settings

        # A switched-off sandbox outside DEBUG without the emergency override (sandbox.py).
        checks.register(check_sandbox_settings, checks.Tags.security)
