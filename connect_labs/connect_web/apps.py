from django.apps import AppConfig


class ConnectWebConfig(AppConfig):
    name = "connect_labs.connect_web"
    label = "connect_web"
    verbose_name = "Connect Web"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from connect_labs.connect_web import surfaces  # noqa: F401 -- registers the `connect_web` settings namespace
