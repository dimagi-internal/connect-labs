"""Kept tables: a query's result stored in a data space (``models.KeptTable``, ``kept.py``).

The rows live in ``labsdata_kept_row`` (``models.KeptRow``), one shared table --
and Postgres decides who reads them, as it does for the visit and pipeline caches (labs
migrations 0039/0040):

* ``labs_data_reader`` may SELECT it, and row-level security shows that role a row only when
  its table is in ``labsdata_kept_readable()``: the statement wrote a kept grant for the table
  (``labsdata_kept_grant``, the same per-statement token as ``labsdata_scope_grant``) AND holds
  the raw-visit grant ``(opportunity_id, -1)`` of EVERY opportunity the table was built from.
  So a kept table reads only under the same grants as its sources, even for a statement that
  slipped past every check in the app. (A kept grant cannot ride in ``labsdata_scope_grant``'s
  ``pipeline_id``: raw-cache slots already fill the whole negative int4 range.)
* The reader cannot read ``labsdata_kept_grant`` or ``labsdata_kepttable``; the SECURITY
  DEFINER function reads them for it, for its own token only.
* Every other role reads and writes as before (``labsdata_everyone_else``).
* A table's rows go with it: ``ON DELETE CASCADE`` in the database (``KeptRow`` is a model
  with no Django constraint), so deleting a table (or its space) never loads its rows.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

ROLE = "labs_data_reader"
#: ``USER_VISITS_RAW_SLOT``: the raw-visit grant a statement over ``visits`` holds per opportunity.
RAW_SLOT = -1

ROWS = f"""
ALTER TABLE labsdata_kept_row
    ADD CONSTRAINT labsdata_kept_row_table_cascade
    FOREIGN KEY (table_id) REFERENCES labsdata_kepttable (id) ON DELETE CASCADE;

CREATE TABLE labsdata_kept_grant (
    table_id bigint NOT NULL,
    token text NOT NULL CHECK (length(token) >= 32),
    expires_at timestamptz NOT NULL
);
CREATE INDEX labsdata_kept_grant_token ON labsdata_kept_grant (token);

CREATE FUNCTION public.labsdata_kept_readable()
    RETURNS SETOF bigint
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
AS $$
    SELECT t.id
    FROM public.labsdata_kept_grant g
    JOIN public.labsdata_kepttable t ON t.id = g.table_id
    WHERE g.token = current_setting('labsdata.token', true)
      AND g.expires_at > now()
      AND jsonb_array_length(t.opportunity_ids) > 0
      AND NOT EXISTS (
          SELECT 1 FROM jsonb_array_elements_text(t.opportunity_ids) AS o(id)
          WHERE (o.id::integer, {RAW_SLOT}) NOT IN (
              SELECT s.opportunity_id, s.pipeline_id FROM public.labsdata_granted() s
          )
      )
$$;
REVOKE ALL ON FUNCTION public.labsdata_kept_readable() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.labsdata_kept_readable() TO {ROLE};

GRANT SELECT ON labsdata_kept_row TO {ROLE};
ALTER TABLE labsdata_kept_row ENABLE ROW LEVEL SECURITY;
CREATE POLICY labsdata_reader_scoped ON labsdata_kept_row FOR SELECT TO {ROLE}
    USING (table_id IN (SELECT public.labsdata_kept_readable()));
CREATE POLICY labsdata_everyone_else ON labsdata_kept_row FOR ALL TO PUBLIC
    USING (current_user <> '{ROLE}') WITH CHECK (current_user <> '{ROLE}');
"""

UNROWS = """
DROP POLICY IF EXISTS labsdata_everyone_else ON labsdata_kept_row;
DROP POLICY IF EXISTS labsdata_reader_scoped ON labsdata_kept_row;
ALTER TABLE labsdata_kept_row DISABLE ROW LEVEL SECURITY;
REVOKE SELECT ON labsdata_kept_row FROM labs_data_reader;
ALTER TABLE labsdata_kept_row DROP CONSTRAINT IF EXISTS labsdata_kept_row_table_cascade;
DROP FUNCTION IF EXISTS public.labsdata_kept_readable();
DROP TABLE IF EXISTS labsdata_kept_grant;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("labsdata", "0010_dataspace_statement_timeout_ms"),
        # labsdata_granted() and the reader role.
        ("labs", "0040_labs_data_reader_login"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="KeptTable",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=64)),
                ("sql", models.TextField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("queued", "Queued"),
                            ("building", "Building"),
                            ("ready", "Ready"),
                            ("failed", "Failed"),
                        ],
                        default="queued",
                        max_length=10,
                    ),
                ),
                ("error", models.CharField(blank=True, default="", max_length=300)),
                ("requested_at", models.DateTimeField(blank=True, null=True)),
                ("reads", models.JSONField(blank=True, default=list)),
                ("columns", models.JSONField(blank=True, default=list)),
                ("opportunity_ids", models.JSONField(blank=True, default=list)),
                ("sources", models.JSONField(blank=True, default=dict)),
                ("built_at", models.DateTimeField(blank=True, null=True)),
                ("row_count", models.PositiveIntegerField(default=0)),
                ("size_bytes", models.BigIntegerField(default=0)),
                ("build_ms", models.PositiveIntegerField(default=0)),
                (
                    "built_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "requested_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "saved_by",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "space",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="kept_tables",
                        to="labsdata.dataspace",
                    ),
                ),
            ],
            options={
                "ordering": ["name"],
                "constraints": [models.UniqueConstraint(fields=("space", "name"), name="labsdata_kept_table_name")],
            },
        ),
        migrations.CreateModel(
            name="KeptRow",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("ord", models.IntegerField()),
                ("data", models.JSONField()),
                (
                    "table",
                    models.ForeignKey(
                        db_constraint=False,
                        on_delete=django.db.models.deletion.DO_NOTHING,
                        related_name="+",
                        to="labsdata.kepttable",
                    ),
                ),
            ],
            options={
                "db_table": "labsdata_kept_row",
                "indexes": [models.Index(fields=["table", "ord"], name="labsdata_kept_row_table")],
            },
        ),
        migrations.RunSQL(ROWS, reverse_sql=UNROWS),
    ]
