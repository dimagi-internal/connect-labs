"""Static checks on the production READ path: what the read task carries, and what it can reach.

The properties pinned here are enforced only at deploy/run time, or not at all:

- the read task definition (deploy/task-definitions/read.json) carries no app secret: its only
  secret is the reader's own password, and every secret web.json or worker.json carries is one
  the read settings refuse to boot with;
- it runs on config.settings.labs_prod_read, as labs_prod_reader, with the no-permission task
  role and its own log group;
- infra/labs-prod-read.yml: the task role has no policy, the security group has no ingress and
  egress only to RDS and 443, the deploy role may pass only that role, and the setup task is the
  one place the app's DATABASE_URL meets the reader's password;
- run-labs-command.yml keeps admin as the default, and read mode needs a recipient, runs only
  `shell -c`, and uses the read task definition;
- run_sealed on the read settings runs only `shell -c`.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from django.core.management import call_command
from django.core.management.base import CommandError

ROOT = Path(__file__).resolve().parents[3]
TASK_DEFS = ROOT / "deploy" / "task-definitions"
TEMPLATE = ROOT / "infra" / "labs-prod-read.yml"
WORKFLOW = ROOT / ".github" / "workflows" / "run-labs-command.yml"
DEPLOY = ROOT / ".github" / "workflows" / "deploy-labs.yml"


class _CfnLoader(yaml.SafeLoader):
    """SafeLoader that keeps CloudFormation short-form intrinsics as {"!Tag": value}."""


def _intrinsic(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {f"!{suffix}": value}


_CfnLoader.add_multi_constructor("!", _intrinsic)


def _container(name):
    (container,) = json.loads((TASK_DEFS / f"{name}.json").read_text())["containerDefinitions"]
    return container


def _forbidden():
    # Imported as text: importing the module would run its environment check here.
    ns: dict = {}
    src = (ROOT / "config" / "settings" / "labs_prod_read.py").read_text()
    start = src.index("FORBIDDEN_ENV = frozenset(")
    end = src.index("\n)\n", start) + 3
    exec(src[start:end], ns)  # noqa: S102 -- our own literal
    return ns["FORBIDDEN_ENV"]


@pytest.fixture(scope="module")
def doc():
    return yaml.load(TEMPLATE.read_text(), Loader=_CfnLoader)


# ── the read task definition ──────────────────────────────────────────────


def test_read_task_carries_no_app_secret():
    read = _container("read")
    assert [s["name"] for s in read["secrets"]] == ["LABS_PROD_READ_DB_PASSWORD"]
    assert read["secrets"][0]["valueFrom"].startswith("labs-jj-app-prod-reader-password")
    names = {e["name"] for e in read["environment"]} | {s["name"] for s in read["secrets"]}
    assert not names & _forbidden()


def test_every_app_secret_is_forbidden_on_the_read_task():
    """A secret added to web.json or worker.json must be one the read settings refuse."""
    forbidden = _forbidden()
    for kind in ("web", "worker"):
        missing = {s["name"] for s in _container(kind)["secrets"]} - forbidden
        assert not missing, f"{kind}.json secrets not in labs_prod_read.FORBIDDEN_ENV: {sorted(missing)}"


def test_read_task_runs_as_the_reader_with_no_permissions():
    taskdef = json.loads((TASK_DEFS / "read.json").read_text())
    web = json.loads((TASK_DEFS / "web.json").read_text())
    assert taskdef["family"] == "labs-jj-prod-read"
    assert taskdef["taskRoleArn"].endswith(":role/labs-jj-prod-read-task-role")
    assert taskdef["executionRoleArn"] == web["executionRoleArn"]
    read = _container("read")
    assert read["name"] == "read"
    assert read["image"] == _container("web")["image"]  # the deploy pins both to the same SHA
    env = {e["name"]: e["value"] for e in read["environment"]}
    assert env["DJANGO_SETTINGS_MODULE"] == "config.settings.labs_prod_read"
    assert env["LABS_PROD_READ_DB_USER"] == "labs_prod_reader"
    assert not read["portMappings"]
    assert read["logConfiguration"]["options"]["awslogs-group"] == "/ecs/labs-jj-prod-read"


def test_deploy_registers_the_read_task_without_failing_on_it():
    text = DEPLOY.read_text()
    assert "for KIND in web worker read; do" in text
    assert "could not register the read task definition" in text  # a warning, never a failure


# ── infra/labs-prod-read.yml ──────────────────────────────────────────────


def test_task_role_has_no_permissions(doc):
    resources = doc["Resources"]
    role = resources["TaskRole"]["Properties"]
    assert role["RoleName"] == "labs-jj-prod-read-task-role"
    assert "Policies" not in role and "ManagedPolicyArns" not in role
    for res in resources.values():
        if res["Type"] in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"):
            assert {"!Ref": "TaskRole"} not in res["Properties"].get("Roles", [])


def test_security_group_reaches_only_rds_and_443(doc):
    sg = doc["Resources"]["SecurityGroup"]["Properties"]
    assert sg["GroupName"] == "labs-jj-prod-read-sg"
    assert "SecurityGroupIngress" not in sg
    egress = {(r["IpProtocol"], r["FromPort"], r["ToPort"]) for r in sg["SecurityGroupEgress"]}
    assert egress == {("tcp", 5432, 5432), ("tcp", 443, 443)}
    (to_rds,) = (r for r in sg["SecurityGroupEgress"] if r["FromPort"] == 5432)
    assert to_rds["DestinationSecurityGroupId"] == {"!Ref": "RdsSecurityGroupId"}
    ingress = doc["Resources"]["RdsIngress"]["Properties"]
    assert ingress["GroupId"] == {"!Ref": "RdsSecurityGroupId"}
    assert (ingress["FromPort"], ingress["ToPort"]) == (5432, 5432)
    assert ingress["SourceSecurityGroupId"] == {"!Ref": "SecurityGroup"}


def test_deploy_role_may_pass_only_the_read_role(doc):
    statements = doc["Resources"]["DeployRoleDispatchPolicy"]["Properties"]["PolicyDocument"]["Statement"]
    pass_role = [s for s in statements if s["Action"] == "iam:PassRole"]
    assert [s["Resource"] for s in pass_role] == [{"!GetAtt": "TaskRole.Arn"}]
    for s in statements:
        assert "*" not in json.dumps(s["Action"])


def test_setup_task_is_the_only_place_the_app_login_meets_the_reader_password(doc):
    setup = doc["Resources"]["SetupTaskDefinition"]["Properties"]
    assert "TaskRoleArn" not in setup
    (container,) = setup["ContainerDefinitions"]
    assert container["Command"][:4] == ["python", "manage.py", "prod_reader_setup", "--set-login"]
    assert {s["Name"] for s in container["Secrets"]} == {"DATABASE_URL", "LABS_PROD_READ_DB_PASSWORD"}
    # The read task never gets the app's login.
    assert "DATABASE_URL" not in {s["name"] for s in _container("read")["secrets"]}


# ── run-labs-command.yml ──────────────────────────────────────────────────


def test_workflow_defaults_to_admin_and_read_is_boxed_in():
    wf = yaml.safe_load(WORKFLOW.read_text())
    mode = wf[True]["workflow_dispatch"]["inputs"]["mode"]
    assert mode["default"] == "admin" and mode["options"] == ["admin", "read"]
    script = wf["jobs"]["run-command"]["steps"][-1]["run"]
    assert "mode=read needs a recipient" in script
    assert "mode=read runs only: shell -c" in script
    assert "TASK_FAMILY=labs-jj-prod-read; CONTAINER=read" in script
    assert "labs-jj-prod-read-sg" in script
    # The main-branch guard is untouched.
    assert 'if [ "$ref" != "refs/heads/main" ]' in wf["jobs"]["guard"]["steps"][0]["run"]


# ── the read settings and run_sealed ──────────────────────────────────────


def _boot(extra_env):
    env = {
        "PATH": os.environ.get("PATH", ""),
        "DJANGO_SETTINGS_MODULE": "config.settings.labs_prod_read",
        "LABS_PROD_READ_DB_HOST": "db.invalid",
        "LABS_PROD_READ_DB_NAME": "x",
        "LABS_PROD_READ_DB_PASSWORD": "x" * 64,
        **extra_env,
    }
    code = (
        "import django; django.setup(); from django.conf import settings as s; "
        "print(s.LABS_PROD_READ, s.LABS_FIELD_ENCRYPTION_KEYS, s.CACHES['default']['BACKEND'], "
        "s.DATABASES['default']['USER'], bool(s.SECRET_KEY))"
    )
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)


def test_read_settings_boot_with_nothing_secret():
    p = _boot({})
    assert p.returncode == 0, p.stderr[-2000:]
    assert p.stdout.split() == [
        "True",
        "[]",
        "django.core.cache.backends.dummy.DummyCache",
        "labs_prod_reader",
        "True",
    ]


@pytest.mark.parametrize("name", ["LABS_FIELD_ENCRYPTION_KEYS", "DATABASE_URL", "CONNECT_OAUTH_CLIENT_SECRET"])
def test_read_settings_refuse_an_app_secret(name):
    p = _boot({name: "anything"})
    assert p.returncode != 0
    assert "refuses to start with app secrets" in p.stderr and name in p.stderr


def test_run_sealed_on_the_read_task_runs_only_a_snippet(settings):
    settings.LABS_PROD_READ = True
    pub = "A" * 43 + "="
    for wrapped in (["dumpdata", "users"], ["shell"], ["shell", "-c", "x", "extra"], ["migrate"]):
        with pytest.raises(CommandError, match="runs only `shell -c"):
            call_command("run_sealed", "--recipient", pub, "--", *wrapped)
