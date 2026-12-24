"""A kept caseload must always be the one a fresh restore would give (`caseload.refresh`)."""

import copy
import random

import pytest

from connect_labs.workspace_core import caseload
from connect_labs.workspace_core.direct import parse_restore

ME = "worker-1"


class FakeHQ:
    """The parts of HQ's restore API that matter here: what a user holds, what changed since a sync,
    and the 412 for a token it doesn't know or cases that aren't the ones it holds for that sync."""

    def __init__(self):
        self.cases, self.group, self.clock, self.syncs, self.calls = {}, "g1", 0, {}, []

    def put(self, case_id, **fields):
        self.clock += 1
        case = self.cases.setdefault(case_id, {"owner": ME, "closed": False, "parent": "", "kind": ""})
        case.update(fields, modified=self.clock)

    def live(self):
        ids = {i for i, c in self.cases.items() if not c["closed"] and c["owner"] in (ME, self.group)}
        while more := {self.cases[i]["parent"] for i in ids} - ids - {""}:  # a parent comes with its child
            ids |= more
        return ids

    def fetch(self, since, state):
        self.calls.append("changes" if since else "all")
        if since:
            if since not in self.syncs or state != caseload.state_hash(self.syncs[since][1]):
                raise caseload.SyncRefused
            at, had = self.syncs[since]
        else:
            at, had = 0, set()
        live = self.live()
        send = [i for i in sorted(live | had) if i in live - had or self.cases[i]["modified"] > at]
        token = f"sync-{len(self.syncs)}"
        self.syncs[token] = (self.clock, live)
        return f"""<OpenRosaResponse xmlns="http://openrosa.org/http/response">
            <Sync xmlns="http://commcarehq.org/sync"><restore_id>{token}</restore_id></Sync>
            <Registration xmlns="http://openrosa.org/user/registration"><username>w</username><uuid>{ME}</uuid>
            </Registration>{"".join(self._xml(i, i not in had) for i in send)}</OpenRosaResponse>""".encode()

    def _xml(self, case_id, new):
        c = self.cases[case_id]
        named = f"<case_type>t</case_type><case_name>{case_id}</case_name><owner_id>{c['owner']}</owner_id>"
        return (
            f'<case xmlns="http://commcarehq.org/case/transaction/v2" case_id="{case_id}">'
            + (f"<create>{named}</create><update>" if new else f"<update>{named}")
            + f"<kind>{c['kind']}</kind></update>"
            + f'<index><parent case_type="t">{c["parent"]}</parent></index>'
            + ("<close/>" if c["closed"] else "")
            + "</case>"
        )

    def fresh(self):
        return as_dict(parse_restore(copy.deepcopy(self).fetch("", "")))


def as_dict(restore):
    return {c["case_id"]: {**c, "index": {k: v for k, v in c["index"].items() if v["case_id"]}} for c in restore.cases}


@pytest.fixture(autouse=True)
def sync_any_size(monkeypatch):
    monkeypatch.setattr(caseload, "SYNC_ABOVE", 1)


def hq_with(n):
    hq = FakeHQ()
    for i in range(n):
        hq.put(f"c{i}", kind="red")
    return hq


@pytest.mark.parametrize("seed", range(40))
def test_the_kept_copy_is_what_a_fresh_restore_gives(seed):
    rnd, hq = random.Random(seed), hq_with(12)
    held = caseload.refresh(None, hq.fetch)
    for step in range(25):
        for _ in range(rnd.randint(0, 3)):
            some = rnd.choice(list(hq.cases))
            older = [i for i in hq.cases if i < some]
            rnd.choice(
                [
                    lambda: hq.put(f"n{seed}-{step}-{rnd.random()}", parent=some),
                    lambda: hq.put(some, kind=rnd.choice("abc")),
                    lambda: hq.put(some, closed=rnd.random() < 0.6),
                    lambda: hq.put(some, owner=rnd.choice([ME, "g1", "g2", "someone"])),
                    lambda: hq.put(some, parent=rnd.choice(["", *older])),
                    lambda: setattr(hq, "group", rnd.choice(["g1", "g2"])),
                ]
            )()
        held = caseload.refresh(held, hq.fetch)
        assert as_dict(held) == hq.fresh()


def test_an_ordinary_change_never_reads_everything_again():
    hq = hq_with(5)
    held = caseload.refresh(None, hq.fetch)
    hq.put("c1", kind="blue")
    hq.put("c2", closed=True)
    hq.put("c3", owner="someone")
    hq.put("new", parent="c1")
    held = caseload.refresh(held, hq.fetch)
    assert hq.calls == ["all", "changes", "changes"]
    assert set(as_dict(held)) == {"c0", "c1", "c4", "new"} and held.case("c1")["properties"]["kind"] == "blue"


def test_a_case_lost_without_a_change_to_it_is_not_kept():
    hq = hq_with(3)
    hq.put("c0", owner="g1")
    held = caseload.refresh(None, hq.fetch)
    hq.group = "g2"  # the worker moved group: HQ sends no case for this
    assert caseload.refresh(held, hq.fetch).case("c0") is None


def test_a_token_hq_no_longer_knows_reads_everything():
    hq = hq_with(3)
    held = caseload.refresh(None, hq.fetch)
    hq.syncs.clear()
    assert as_dict(caseload.refresh(held, hq.fetch)) == hq.fresh()


def test_a_small_caseload_is_always_read_whole(monkeypatch):
    monkeypatch.setattr(caseload, "SYNC_ABOVE", 4)
    hq = hq_with(3)
    caseload.refresh(caseload.refresh(None, hq.fetch), hq.fetch)
    assert hq.calls == ["all", "all"]


def test_another_failure_is_not_hidden():
    hq = hq_with(3)
    held = caseload.refresh(None, hq.fetch)

    def down(since, state):
        raise ConnectionError

    with pytest.raises(ConnectionError):
        caseload.refresh(held, down)


def test_the_hash_is_hqs():
    # The example in casexml.apps.phone.checksum.
    assert caseload.state_hash(["abc123", "123abc"]) == "ccsh:409c5c597fa2c2a693b769f0d2ad432b"
    assert caseload.state_hash([]) == "ccsh:"
