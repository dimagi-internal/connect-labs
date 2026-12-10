"""query_advice reads a Data query's SQL and names what makes it slow (no database).

The SQL here has the shapes of the queries that timed out in a data space on 2026-12-10
(read from the database's error log), with field names generalised."""

from connect_labs.labsdata.query_advice import advise


def _says(notes, text):
    return any(text in n for n in notes)


def test_many_separate_form_reads_get_the_read_once_rewrite():
    sql = "SELECT " + ", ".join(f"COUNT(form_json #>> '{{form,q{i}}}')" for i in range(12)) + " FROM visits"
    notes = advise(sql)
    assert _says(notes, "reads form_json 12 times") and _says(notes, "OFFSET 0")


def test_a_few_form_reads_are_not_worth_a_note():
    assert advise("SELECT COUNT(form_json #>> '{form,a}'), COUNT(form_json #>> '{form,b}') FROM visits") == []


def test_the_read_once_pattern_is_not_flagged():
    sql = (
        "WITH raw AS (SELECT visit_id, form_json -> 'form' AS f FROM visits WHERE opportunity_id = 7 OFFSET 0), "
        "flat AS MATERIALIZED (SELECT visit_id, f #>> '{a}' AS a, f #>> '{b}' AS b, f #>> '{c}' AS c, "
        "f #>> '{d}' AS d FROM raw) "
        "SELECT COUNT(*) FROM flat x JOIN flat y USING (visit_id) WHERE x.a IS NOT NULL"
    )
    notes = advise(sql, opportunity_count=11)
    assert not _says(notes, "reads form_json") and not _says(notes, "materialized")
    assert not _says(notes, "never filters")


def test_materialising_whole_forms_is_flagged():
    # The household-key shape: one MATERIALIZED pass that keeps the whole form.
    sql = (
        "WITH src AS MATERIALIZED (SELECT opportunity_id, form_json -> 'form' AS f FROM visits "
        "WHERE opportunity_id IN (1, 2)) SELECT f #>> '{a}', f #>> '{b}' FROM src"
    )
    assert _says(advise(sql, opportunity_count=2), "keeps whole forms")


def test_reading_visits_twice_and_no_opportunity_filter():
    # The twins shape: two passes over visits, every opportunity in the space.
    sql = (
        "WITH reg AS (SELECT form_json #>> '{form,case,@case_id}' AS m FROM visits "
        "WHERE form_json #>> '{form,@name}' = 'Reg'), "
        "vis AS (SELECT form_json #>> '{form,w}' AS w, form_json #>> '{form,h}' AS h FROM visits) "
        "SELECT COUNT(*) FROM vis JOIN reg ON reg.m = vis.w"
    )
    notes = advise(sql, opportunity_count=11)
    assert _says(notes, "reads `visits` 2 times")
    assert _says(notes, "all 11 opportunities")


def test_pairwise_point_loops_get_the_grid_rewrite():
    sql = (
        "WITH c AS (SELECT ARRAY_AGG(lat) AS la FROM p_store GROUP BY username) "
        "SELECT (SELECT COUNT(*) FROM GENERATE_SERIES(1, ARRAY_LENGTH(c.la, 1)) AS m(j)) FROM c"
    )
    assert _says(advise(sql), "grid cell")


def test_a_self_join_asks_for_a_key_check():
    notes = advise("SELECT COUNT(*) FROM p_store AS a JOIN p_store AS b ON a.form_id = b.form_id")
    assert _says(notes, "`p_store` is joined to itself")


def test_unparseable_sql_gives_no_advice():
    assert advise("SELEC nonsense ((") == []
