"""Delete the schedule rows of tasks that no longer exist.

The database scheduler adds rows and never removes one, so beat kept sending these and the
worker kept throwing them away as unregistered (the malaria sweep, every 5 minutes).
"""

from django.db import migrations

RETIRED = (
    # Seeded by migrations of apps whose tasks were removed.
    "opportunity.tasks.bulk_approve_completed_work",
    "opportunity.tasks.delete_stale_opportunities",
    "opportunity.tasks.fetch_exchange_rates",
    "opportunity.tasks.generate_automated_service_delivery_invoice",
    "opportunity.tasks.issue_user_credentials",
    "opportunity.tasks.send_notification_inactive_users",
    # Written by beat from CELERY_BEAT_SCHEDULE entries since removed.
    "audit.reconcile_prior_audit_index",
    "labs.indicators.emod.tasks.sweep_dead_pmc_runs",
)


def drop(apps, schema_editor):
    PeriodicTask = apps.get_model("django_celery_beat", "PeriodicTask")
    # A row written before the package was renamed still carries the old prefix.
    paths = [f"{package}.{task}" for package in ("connect_labs", "commcare_connect") for task in RETIRED]
    PeriodicTask.objects.filter(task__in=paths).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("labs", "0044_rawvisitcache_content_hash"),
        ("opportunity", "0105_purge_stale_opportunities_periodic_task"),
        ("django_celery_beat", "0019_alter_periodictasks_options"),
    ]

    operations = [
        migrations.RunPython(drop, migrations.RunPython.noop, hints={"run_on_secondary": False}),
    ]
