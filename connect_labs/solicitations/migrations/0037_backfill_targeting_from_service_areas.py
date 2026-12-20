"""Every organisation's service areas so far become its first targeting submission.

One submission per `OrgServiceAreas` row, for no programme in particular, every area
graded "working", dated when the areas were last saved. From then on the service
areas are derived from submissions (`targeting.refresh_service_areas`), and this
first one is what the next save supersedes. The areas themselves are not touched.
"""

from django.db import migrations

SOURCE_LINK = "geography_link"
SOURCE_SERVICE_AREAS = "service_areas"


def forwards(apps, schema_editor):
    OrgServiceAreas = apps.get_model("solicitations", "OrgServiceAreas")
    TargetingSubmission = apps.get_model("solicitations", "TargetingSubmission")
    TargetingArea = apps.get_model("solicitations", "TargetingArea")
    for record in OrgServiceAreas.objects.exclude(areas=[]).iterator():
        if TargetingSubmission.objects.filter(org_id=record.org_id, programme="", synthetic=False).exists():
            continue
        submission = TargetingSubmission.objects.create(
            org_id=record.org_id,
            programme="",
            source=SOURCE_LINK if record.updated_via_id else SOURCE_SERVICE_AREAS,
            link_id=record.updated_via_id,
            entered_by_id=record.updated_by_id,
            submitted_at=record.updated_at,
            created_at=record.updated_at,
            note="Service areas as they stood when targeting submissions began.",
        )
        rows, seen = [], set()
        for area in record.areas or []:
            key = str(area.get("key") or "")
            if not key or key in seen:
                continue
            seen.add(key)
            rows.append(
                TargetingArea(
                    submission=submission,
                    area=area,
                    key=key[:300],
                    name=str(area.get("name") or "")[:300],
                    level=int(area.get("level") or 0),
                    country=str(area.get("country") or "")[:3],
                    grade="working",
                )
            )
        TargetingArea.objects.bulk_create(rows)


def backwards(apps, schema_editor):
    # The service areas were never changed; the submissions simply go.
    apps.get_model("solicitations", "TargetingSubmission").objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [("solicitations", "0036_targeting_submissions")]

    operations = [migrations.RunPython(forwards, backwards, hints={"run_on_secondary": False})]
