"""Row attributes: the values Labs works out for each visit and work, set in one place.

Connect's visit and work rows carry an opportunity id, not its program, partner, delivery
type, country or rate. Labs works those out from the synced opportunity tables
(``PulseOpportunity``, itself derived from ``PulseProgram``, the overrides and visit GPS)
and stores them on each row, because every global page filters on them.

They used to be written in four places that could disagree: at ingest (``normalize``), by
the hourly delivery-type push (``resync_service_slugs``), by the hourly works-country push
(``refresh_opportunity_countries``), and, for the payment value, nowhere after ingest.
Now ``apply()`` sets all of them from the opportunity tables, on visits and works, in two
SQL statements that only touch rows that disagree. Ingest still fills them provisionally so
the live view is right within the minute; ``apply()`` is the authority. It runs hourly
(``poll_slow_maintenance``) and first in the nightly warehouse transforms.

So a production sync of the core only has to write Connect's own fields: everything here is
re-derived from it.

Rules (each matches what ingest writes):

* ``program_id``, ``org_slug``: the opportunity's, where it has one.
* ``service_slug``: the opportunity's delivery type, where it has one.
* ``country`` on a visit: its own GPS country; a visit with no GPS (or none that resolved)
  takes the opportunity's. On a work: the opportunity's.
* ``usd_to_worker`` on a visit: the opportunity's per-service rate if the visit is approved,
  else nothing (only approved work pays). A missing rate keeps the visit's last value.
"""

from __future__ import annotations

from django.db import connection, transaction


def apply() -> dict:
    """Set the derived attributes on every visit and work that disagrees. Returns rows changed."""
    from connect_labs.pulse.models import PulseEvent, PulseOpportunity, PulseWork

    events = PulseEvent._meta.db_table
    works = PulseWork._meta.db_table
    opps = PulseOpportunity._meta.db_table
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute(f"""
            WITH want AS (
                SELECT e.id,
                       coalesce(o.program_id, e.program_id) AS program_id,
                       CASE WHEN o.org_slug <> '' THEN o.org_slug ELSE e.org_slug END AS org_slug,
                       CASE WHEN o.service_slug <> '' THEN o.service_slug ELSE e.service_slug END AS service_slug,
                       CASE WHEN (e.lat IS NULL OR e.country = '') AND o.country <> '' THEN o.country
                            ELSE e.country END AS country,
                       CASE WHEN e.status = 'approved' THEN coalesce(o.usd_per_service, e.usd_to_worker) END AS usd
                FROM {events} e JOIN {opps} o ON o.opportunity_id = e.opportunity_id
            )
            UPDATE {events} e
            SET program_id = w.program_id, org_slug = w.org_slug, service_slug = w.service_slug,
                country = w.country, usd_to_worker = w.usd
            FROM want w
            WHERE e.id = w.id
              AND (e.program_id IS DISTINCT FROM w.program_id OR e.org_slug IS DISTINCT FROM w.org_slug
                   OR e.service_slug IS DISTINCT FROM w.service_slug OR e.country IS DISTINCT FROM w.country
                   OR e.usd_to_worker IS DISTINCT FROM w.usd)
            """)
        visits = cur.rowcount
        cur.execute(f"""
            WITH want AS (
                SELECT k.id,
                       coalesce(o.program_id, k.program_id) AS program_id,
                       CASE WHEN o.org_slug <> '' THEN o.org_slug ELSE k.org_slug END AS org_slug,
                       CASE WHEN o.service_slug <> '' THEN o.service_slug ELSE k.service_slug END AS service_slug,
                       CASE WHEN o.country <> '' THEN o.country ELSE k.country END AS country
                FROM {works} k JOIN {opps} o ON o.opportunity_id = k.opportunity_id
            )
            UPDATE {works} k
            SET program_id = w.program_id, org_slug = w.org_slug, service_slug = w.service_slug, country = w.country
            FROM want w
            WHERE k.id = w.id
              AND (k.program_id IS DISTINCT FROM w.program_id OR k.org_slug IS DISTINCT FROM w.org_slug
                   OR k.service_slug IS DISTINCT FROM w.service_slug OR k.country IS DISTINCT FROM w.country)
            """)
        works_changed = cur.rowcount
    return {"visits": visits, "works": works_changed}
