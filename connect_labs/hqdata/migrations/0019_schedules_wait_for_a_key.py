from django.db import migrations

REASON = "Scheduled syncs now use this project's own CommCare API key, not a person's sign-in. Add one to carry on."


def wait_for_a_key(apps, schema_editor):
    """No project has a key yet, so every schedule stops here: say so on the project instead of skipping it."""
    project = apps.get_model("hqdata", "HQProject")
    project.objects.filter(storage_mode="persistent", sync_key=None).exclude(status="paused").update(
        status="needs_reauth", last_error=REASON
    )


class Migration(migrations.Migration):
    dependencies = [("hqdata", "0018_project_key_counts_and_purge")]

    operations = [
        migrations.RunPython(wait_for_a_key, migrations.RunPython.noop, hints={"run_on_secondary": False}),
    ]
