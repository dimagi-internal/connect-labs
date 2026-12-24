"""What every `workspace_core.source.Source` must do, whoever makes it.

A test module subclasses `SourceContract` and gives it a ``world``: a `StubHQ` with two people in it, and
``world.open(person)``, the caller's own way of making a `Source` for one of them. The requests are HQ's to judge:
`StubHQ` fails any it wouldn't take.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import pytest
from django.core.cache import cache

from connect_labs.utils import encrypted_fields
from connect_labs.workspace_core import caseload
from connect_labs.workspace_core import direct as core
from connect_labs.workspace_core.files import File
from connect_labs.workspace_core.source import Source

from .stub_hq import CLOSE_ANSWERS, CLOSE_FORM, Person, StubHQ


class World(Protocol):
    hq: StubHQ
    ana: Person
    ben: Person

    def open(self, person: Person) -> Source:
        """A new source for one person, as a new request makes it."""
        ...


@dataclass
class Asked:
    method: str
    path: str
    query: dict
    bearer: bool


def asked(hq: StubHQ) -> list[Asked]:
    return [Asked(r.method, r.url.path, dict(r.url.params), "Authorization" in r.headers) for r in hq.requests]


def give_cases(world) -> None:
    world.ana.cases[:] = [("a-1", "hearing_followup", "Ana's case"), ("a-2", "baby", "Ana's baby")]
    world.ben.cases[:] = [("b-1", "hearing_followup", "Ben's case")]


class SourceContract:
    @pytest.fixture
    def held(self, world):
        give_cases(world)
        return world

    def test_every_request_is_one_hq_takes(self, held):
        hq, source = held.hq, held.open(held.ana)
        hq.requests.clear()
        cache.clear()
        project, build = f"/a/{hq.project}", f"/a/{hq.project}/apps/download/{hq.build_id}"
        source.suite_xml()
        source.xform("./modules-0/forms-0.xml")
        source.strings("en")
        source.cases()
        source.outside("jr://fixture/item-list:town")
        source.search([("case_type", "baby"), ("owner_id", held.ana.user_id)])
        source.form_search(hq.project, "search", hq.app_id, {"case_type": ["baby"]})
        source.form_search(hq.project, "case_fixture", hq.app_id, {"case_type": ["baby"], "case_id": ["a-2"]})
        source.claim(["a-2"])
        source.submit(b"<?xml version='1.0'?><data/>", {"p.txt": File("p.txt", 2, b"hi", b"hi")})
        got = asked(hq)
        assert [(a.method, a.path) for a in got] == [
            ("GET", f"{build}/suite.xml"),
            ("GET", f"{build}/modules-0/forms-0.xml"),
            ("GET", f"{build}/en/app_strings.txt"),
            ("GET", f"{build}/default/app_strings.txt"),
            ("GET", f"{project}/phone/restore/"),
            ("GET", f"{project}/phone/restore/"),
            ("POST", f"{project}/phone/search/"),
            ("POST", f"{project}/phone/search/{hq.app_id}/"),
            ("POST", f"{project}/phone/case_fixture/{hq.app_id}/"),
            ("POST", f"{project}/phone/claim-case/"),
            ("POST", f"{project}/receiver/secure/{hq.build_id}/"),
        ]
        assert [a.bearer for a in got] == [False] * 4 + [True] * 7
        cases, lookups = got[4].query, got[5].query
        assert cases == {"version": "2.0", "skip_fixtures": "true", "device_id": "labs-screens"}
        assert lookups == {"version": "2.0", "device_id": "labs-screens-lookups"}
        assert not any(a.query for a in got[6:])
        assert hq.claimed == [(held.ana.username, "a-2")]

    def test_it_reads_and_saves_as_the_person(self, held):
        source = held.open(held.ana)
        assert source.cases().user_id == held.ana.user_id
        assert {c["case_id"] for c in core.cases(source)["cases"]} == {"a-1", "a-2"}
        assert source.owners().owner_ids == (held.ana.user_id, f"team-of-{held.ana.username}")
        out = core.submit(source, CLOSE_FORM, CLOSE_ANSWERS, case_id="a-1")
        assert out["submitted"] is True, out
        ((who, build, body),) = held.hq.saved
        assert who is held.ana and build == held.hq.build_id and held.ana.user_id.encode() in body

    def test_another_persons_case_can_not_be_used(self, held):
        with pytest.raises(core.InvalidInput) as refused:
            core.submit(held.open(held.ana), CLOSE_FORM, CLOSE_ANSWERS, case_id="b-1")
        assert refused.value.code == core.CASE_NOT_YOURS and held.hq.saved == []

    def test_another_project_or_app_can_not_be_searched(self, held):
        source = held.open(held.ana)
        held.hq.requests.clear()
        for project, app in (("someone-elses", held.hq.app_id), (held.hq.project, "another-app")):
            with pytest.raises(core.InvalidInput):
                source.form_search(project, "search", app, {})
        with pytest.raises(core.InvalidInput):
            source.fetch("https://example.org/", [])
        assert held.hq.requests == []

    def test_what_is_kept_of_one_person_never_reaches_another(self, held, monkeypatch):
        monkeypatch.setattr(caseload, "SYNC_ABOVE", 1)
        town = "jr://fixture/item-list:town"

        def seen(person):
            source = held.open(person)
            return (
                source.cases().user_id,
                {c["case_id"] for c in source.cases().cases},
                source.owners().user_id,
                source.outside(town).findtext("{*}town/{*}name"),
            )

        def own(person):
            return person.user_id, {c[0] for c in person.cases}, person.user_id, f"Town of {person.username}"

        for person in (held.ana, held.ben, held.ana, held.ben):
            assert seen(person) == own(person)

    def test_a_persons_data_is_kept_as_ciphertext_or_not_at_all(self, held, monkeypatch):
        monkeypatch.setattr(caseload, "SYNC_ABOVE", 1)
        kept = {}
        real = cache.set
        monkeypatch.setattr(cache, "set", lambda k, v, *a, **kw: (kept.update({k: v}), real(k, v, *a, **kw)))

        def read():
            kept.clear()
            source = held.open(held.ana)
            source.cases(), source.owners(), source.outside("jr://fixture/item-list:town")
            return {k.rsplit(":", 1)[-1]: v for k, v in kept.items() if k.endswith(("caseload", "owners", "lookups"))}

        stored = read()
        assert set(stored) == {"caseload", "owners", "lookups"}
        assert all(v.startswith(encrypted_fields.PREFIX) for v in stored.values())
        cache.clear()
        monkeypatch.setattr(encrypted_fields, "can_encrypt", lambda: False)
        assert read() == {}
        assert "Ana's case" not in repr(kept) and "pbkdf2" not in repr(kept)
