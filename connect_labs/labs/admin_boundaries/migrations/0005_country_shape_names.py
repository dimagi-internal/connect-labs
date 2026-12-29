"""Name the country shapes geoBoundaries labels with one of the country's regions.

Checked against every geoBoundaries ADM0 file on 29 December 2026: these are the only two. The loader now names a
country from the release's ``boundaryName``; this corrects rows already loaded, in place, because reloading the layer
would leave the country's indicator values on the row it replaces."""

from django.db import migrations

WRONG = (("IND", "Puducherry", "India"), ("ITA", "Nord-Ovest", "Italy"))


def rename(apps, schema_editor):
    AdminBoundary = apps.get_model("admin_boundaries", "AdminBoundary")
    for iso, wrong, right in WRONG:
        AdminBoundary.all_versions.filter(
            source="geoboundaries", iso_code=iso, admin_level=0, name=wrong
        ).update(name=right)


class Migration(migrations.Migration):
    dependencies = [("admin_boundaries", "0004_boundary_versions")]

    operations = [migrations.RunPython(rename, migrations.RunPython.noop, hints={"run_on_secondary": False})]
