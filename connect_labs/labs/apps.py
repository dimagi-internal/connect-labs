from django.apps import AppConfig
from django.db.models.signals import post_migrate


class LabsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "connect_labs.labs"
    verbose_name = "Labs"

    def ready(self):
        from connect_labs.labs import prod_reader

        # Once per migrate (sender=this app): keep labs_prod_reader's grants covering every
        # table, and its deny list applied to new ones. A no-op where the role does not exist.
        post_migrate.connect(prod_reader.refresh_after_migrate, sender=self, dispatch_uid="labs_prod_reader_grants")
