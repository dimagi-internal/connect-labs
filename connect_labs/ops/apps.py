from django.apps import AppConfig


class OpsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "connect_labs.ops"

    def ready(self):
        from . import error_reports

        error_reports.install()
