"""What an agent's labs write role may delete in RDS (infra/labs-agent-readwrite.yml).

Deleting an instance takes its automated backups with it, so the rule that keeps those backups has to
hold for every database an agent did not make, not only the one that is live today: a blue/green
switchover gives the live name to the new database and leaves the old one, still production data,
under another.
"""

import json
import re
from fnmatch import fnmatchcase

import pytest

from connect_labs.labs.tests.test_cost_guardrails_template import _actions, _doc

DB = "arn:${AWS::Partition}:rds:${AWS::Region}:${AWS::AccountId}:db:"


def _document():
    return _doc("labs-agent-readwrite.yml")["Resources"]["ReadWriteDenyPolicy"]["Properties"]["PolicyDocument"]


def _listed(value):
    return [value] if isinstance(value, str) else value


def _denied(action, arn):
    for s in _document()["Statement"]:
        if s["Effect"] != "Deny" or "Condition" in s or action not in _actions(s):
            continue
        if "NotResource" in s:
            if not any(fnmatchcase(arn, p) for p in _listed(s["NotResource"])):
                return True
        elif any(fnmatchcase(arn, p) for p in _listed(s["Resource"])):
            return True
    return False


@pytest.mark.parametrize(
    "name",
    [
        "${ProductionDbInstance}",
        "labs-jj-postgres-old1",
        "labs-jj-postgres-green-abc123",
        "labs-jj-agent",
        "my-labs-jj-agent-copy",
        "something-else",
    ],
)
def test_a_database_no_agent_made_cannot_be_deleted(name):
    assert _denied("rds:DeleteDBInstance", DB + name)


def test_an_agents_own_copy_can_still_be_deleted():
    assert not _denied("rds:DeleteDBInstance", DB + "labs-jj-agent-restore-check")


def test_automated_backups_cannot_be_deleted_directly_either():
    assert _denied("rds:DeleteDBInstanceAutomatedBackup", "arn:any")


def test_the_deny_fits_a_managed_policy():
    # IAM counts the document without whitespace, up to 6,144; leave room for !Sub expansion.
    assert len(re.sub(r"\s", "", json.dumps(_document()))) < 5900
