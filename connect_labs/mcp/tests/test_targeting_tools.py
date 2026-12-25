"""The targeting_* MCP tools, run as the caller: submit, history, current, compare, vocabulary.

Standing and the rules themselves are pinned in solicitations/tests/test_targeting.py;
these pin the tool contract: names, write flags, what each returns, and that an
outsider sees nothing.
"""

import pytest
from canopy_sdk.testing.built_once import built_once

from connect_labs.mcp.testing import call_tool, mint_token
from connect_labs.mcp.tool_registry import get_tool
from connect_labs.solicitations.tests.factories import grant, make_org, make_user

pytestmark = pytest.mark.django_db

SHAPES = {
    "b-baidoa": {
        "type": "Polygon",
        "coordinates": [[[43.5, 2.5], [43.7, 2.5], [43.7, 2.7], [43.5, 2.7], [43.5, 2.5]]],
    },
    "b-dinsoor": {
        "type": "Polygon",
        "coordinates": [[[43.1, 2.1], [43.3, 2.1], [43.3, 2.3], [43.1, 2.3], [43.1, 2.1]]],
    },
}


def area(name, bid, grade, **extra):
    return {
        "name": name,
        "level": 2,
        "source": "labs",
        "country": "SOM",
        "ref": {"boundary_id": bid},
        "grade": grade,
        **extra,
    }


@pytest.fixture(autouse=True)
def boundaries(monkeypatch):
    monkeypatch.setattr(
        "connect_labs.solicitations.service_areas._resolve_geometry",
        lambda desc: SHAPES.get((desc.get("ref") or {}).get("boundary_id")),
    )


def pat(user):
    _, raw = mint_token(user, name="t")
    return raw


def ok(envelope):
    assert envelope["result"]["isError"] is False, envelope
    return envelope["result"]["structuredContent"]


def err(envelope):
    return envelope["result"]["structuredContent"]["error"]["code"]


@built_once
def world(db):
    org = make_org("bay-partners", name="Bay Partners")
    member = make_user("member")
    grant(member, org)
    return {"org": org, "member_pat": pat(member), "outsider_pat": pat(make_user("outsider"))}


def test_registered_with_write_flags():
    assert get_tool("targeting_submit").is_write is True
    for name in ("targeting_vocabulary", "targeting_history", "targeting_current", "targeting_compare"):
        assert get_tool(name).is_write is False, name
    assert "targeting" in get_tool("geography_link_issue").input_schema["properties"]


def test_submit_supersede_compare_and_read_back(world):
    first = ok(
        call_tool(
            world["member_pat"],
            "targeting_submit",
            {
                "org": "bay-partners",
                "programme": "chc",
                "source": "eoi_response",
                "areas": [area("Baidoa", "b-baidoa", "not_confident"), area("Dinsoor", "b-dinsoor", "unsafe")],
            },
        )
    )
    assert first["is_current"] and first["grade_counts"] == {"not_confident": 1, "unsafe": 1}
    second = ok(
        call_tool(
            world["member_pat"],
            "targeting_submit",
            {
                "org": "bay-partners",
                "programme": "chc",
                "source": "followup_form",
                "areas": [area("Baidoa", "b-baidoa", "confident", evidence={"population": 52000})],
                "carry_forward": True,
            },
        )
    )
    assert second["supersedes_id"] == first["id"]
    assert [(c["name"], c["direction"]) for c in second["changes"]["changed"]] == [("Baidoa", "better")]
    assert {a["name"]: a["carried"] for a in second["areas"]} == {"Baidoa": False, "Dinsoor": True}

    history = ok(call_tool(world["member_pat"], "targeting_history", {"org": "bay-partners", "programme": "chc"}))
    assert [s["id"] for s in history["submissions"]] == [second["id"], first["id"]]
    current = ok(call_tool(world["member_pat"], "targeting_current", {"org": "bay-partners"}))
    assert [s["id"] for s in current["current"]] == [second["id"]]
    assert "geometry" not in current["current"][0]["areas"][0]
    assert "/solicitations/targeting/map/?orgs=bay-partners" in current["map_url"]
    with_shapes = ok(call_tool(world["member_pat"], "targeting_current", {"org": "bay-partners", "geometry": True}))
    assert with_shapes["current"][0]["areas"][0]["geometry"]["type"] == "Polygon"
    diff = ok(call_tool(world["member_pat"], "targeting_compare", {"submission_id": second["id"]}))
    assert diff["older_id"] == first["id"]


def test_an_outsider_reads_and_writes_nothing(world):
    refused = call_tool(
        world["outsider_pat"],
        "targeting_submit",
        {
            "org": "bay-partners",
            "programme": "chc",
            "source": "conversation",
            "areas": [area("Baidoa", "b-baidoa", "working")],
        },
    )
    assert err(refused) == "PERMISSION_DENIED"
    assert err(call_tool(world["outsider_pat"], "targeting_history", {"org": "bay-partners"})) == "PERMISSION_DENIED"


def test_the_vocabulary_lists_grades_best_first_and_sources(world):
    vocab = ok(call_tool(world["member_pat"], "targeting_vocabulary", {}))
    assert vocab["grades"][0]["key"] == "working" and vocab["grades"][0]["works_here"] is True
    assert {p["key"] for p in vocab["programmes"]} >= {"chc", "mbw", "kc"}
    assert "geography_link" in {s["key"] for s in vocab["sources"]}


def test_a_targeting_link_is_issued_for_one_programme(world):
    out = ok(
        call_tool(
            world["member_pat"],
            "geography_link_issue",
            {"org": "bay-partners", "targeting": True, "programme": "chc", "label": "for the programme lead"},
        )
    )
    assert out["link"]["targeting"] is True and out["link"]["programme"] == "chc"


def test_a_submission_links_to_a_directory_round(world):
    """An EOI round is outside `_calls()`, but a submission answering it may still name it (somalia-chc, 1000007)."""
    from connect_labs.solicitations.local_models import SOURCE_DIRECTORY, Solicitation
    from connect_labs.solicitations.tests.factories import make_response

    rnd = Solicitation.objects.create(title="CHP RFI 2026", source=SOURCE_DIRECTORY, status="active")
    answer = make_response(rnd, llo_entity=world["org"])
    args = {
        "org": "bay-partners",
        "programme": "chc",
        "source": "eoi_response",
        "areas": [area("Baidoa", "b-baidoa", "working")],
        "solicitation_id": rnd.pk,
    }
    # With its response: the round is the response's own call.
    linked = ok(call_tool(world["member_pat"], "targeting_submit", {**args, "response_id": answer.pk}))
    assert linked["solicitation_id"] == rnd.pk and linked["response_id"] == answer.pk
    # Dimagi staff (who run the rounds) may name the round alone; an organisation's member may not.
    staff = pat(make_user("runner", staff=True))
    assert ok(call_tool(staff, "targeting_submit", args))["solicitation_id"] == rnd.pk
    assert err(call_tool(world["member_pat"], "targeting_submit", args)) == "NOT_FOUND"
    # A response must answer the call named.
    other = Solicitation.objects.create(title="Another round", source=SOURCE_DIRECTORY, status="active")
    mismatch = call_tool(staff, "targeting_submit", {**args, "solicitation_id": other.pk, "response_id": answer.pk})
    assert err(mismatch) == "INVALID_ARGUMENT"
