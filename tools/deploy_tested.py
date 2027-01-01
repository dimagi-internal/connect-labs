#!/usr/bin/env python3
"""Refuse a deploy unless the tests passed on exactly the code it ships.

A green pull request merges against whatever main is by then, and main is tested at most once an hour
(CLAUDE.md, "`main` merges directly"). So two pull requests can each be green and break each other on
main: on 2027-01-01 that went live, and the Data page's Estimate failed for half an hour while main's
own tests would have said so. Nothing here slows a merge. The `tested` job of deploy-labs.yml runs this
beside the image build, and `release` waits for it.

In order, the first that holds:

1. The pull request's own run tested this very tree (usual: nothing else merged in between). A pull
   request's run is on a throwaway merge commit that its listing does not name, and a tag or an
   artifact proves nothing, since a pull request's own code writes those. The proof is the one the build
   trusts: the attestation ci.yml makes for the image, in which GitHub signs the source commit and the
   run. That commit's tree is main's, so the tests and the workflow that ran were main's as well; how
   they ended is read from GitHub's record of that run.
2. CI passed on main at this commit.
3. CI is running there: wait for it. Nothing ran (or it was cancelled): start it and wait.

A failed run is run again once, its failed jobs only: of the three failures this would have met in the
two weeks to 2027-01-01, one was an unreliable test and one GitHub's network. Then the deploy is
refused. Whatever cannot be read refuses too. The way past is the input `skip_tests_reason`.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time

# ci.yml's jobs, by the name GitHub reports. The first two are required on a pull request; the JavaScript
# tests are not, so one can merge with them red.
CHECKS = ("linter", "pytest", "render-tests")
CI_IMAGE = "ghcr.io/dimagi-internal/connect-labs-ci"
POLL = 15
APPEARS_WITHIN = 120  # seconds for a run just started to show in the listing
GIVE_UP_AFTER = 50 * 60  # under the job's own limit, so that the refusal is said, not cut off
FAILED_READS = 8  # in a row

WAY_PAST = (
    "If this must ship anyway: gh workflow run deploy-labs.yml --ref main -f skip_tests_reason='<why it cannot wait>'"
)


class Refused(Exception):
    """The deploy must not go on; the message says why and what to do."""


class CommandFailed(Exception):
    pass


def run_command(*cmd: str) -> str:
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if done.returncode:
        raise CommandFailed(f"{' '.join(cmd[:3])}: {done.stderr.strip()[-300:]}")
    return done.stdout


class Gate:
    def __init__(self, repo, sha, tree, *, run=run_command, sleep=time.sleep, clock=time.monotonic):
        self.repo, self.sha, self.tree = repo, sha, tree
        self.run, self.sleep, self.clock = run, sleep, clock
        self.started_at = None
        self.starts = 0
        self.rerun = set()

    def api(self, path: str, *args: str):
        out = self.run("gh", "api", *args, f"repos/{self.repo}/{path}")
        return json.loads(out) if out.strip() else {}

    def link(self, run_id) -> str:
        return f"https://github.com/{self.repo}/actions/runs/{run_id}"

    def state(self, run: dict) -> str:
        """`passed`, `running`, `failed`, or `nothing` for a cancelled run, which tested nothing."""
        if run["conclusion"] == "cancelled":
            return "nothing"
        jobs = self.api(f"actions/runs/{run['id']}/jobs?per_page=100")["jobs"]  # of the latest attempt
        ended = {job["name"]: job["conclusion"] for job in jobs}
        if all(ended.get(name) == "success" for name in CHECKS):
            return "passed"
        if run["status"] != "completed":
            return "running"
        # A re-run asked for a moment ago is not in the listing yet.
        return "running" if run["id"] in self.rerun and run["run_attempt"] < 2 else "failed"

    def pull_request_run(self) -> str | None:
        """The link of a pull request's run that passed on this tree. No proof is no answer, never an error."""
        tag = f"{CI_IMAGE}:tree-{self.tree}"
        try:
            manifest = self.run("docker", "buildx", "imagetools", "inspect", tag, "--format", "{{json .Manifest}}")
            image = f"oci://{CI_IMAGE}@{json.loads(manifest)['digest']}"
            signer = f"{self.repo}/.github/workflows/ci.yml"
            verify = ("gh", "attestation", "verify", image, "--repo", self.repo)
            proofs = json.loads(self.run(*verify, "--signer-workflow", signer, "--format", "json"))
            for proof in proofs:
                signed = proof["verificationResult"]["signature"]["certificate"]
                run_id = re.match(re.escape(self.link("")) + r"(\d+)/", signed["runInvocationURI"])
                source = self.api(f"git/commits/{signed['sourceRepositoryDigest']}")
                if run_id and source["tree"]["sha"] == self.tree:
                    if self.state(self.api(f"actions/runs/{run_id[1]}")) == "passed":
                        return self.link(run_id[1])
        except (CommandFailed, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as error:
            print(f"No pull request's run is proven to have tested this tree ({error}).")
        return None

    def look(self) -> str | None:
        """One look at main's runs of this commit: the link of one that passed, or None to look again."""
        runs = self.api(f"actions/workflows/ci.yml/runs?branch=main&head_sha={self.sha}&per_page=100")["workflow_runs"]
        states = [(self.state(run), run) for run in runs if run["event"] != "pull_request"]
        for state, run in states:
            if state == "passed":
                return self.link(run["id"])
        for state, run in states:
            if state == "running":
                print(f"Waiting for {self.link(run['id'])}", flush=True)
                return None
        # The night's run takes the tests in random order, so its failure may be about the order alone.
        failed = [run for state, run in states if state == "failed" and run["event"] != "schedule"]
        if failed:
            self.failed(max(failed, key=lambda run: run["id"]))
        elif self.started_at is None or self.clock() - self.started_at > APPEARS_WITHIN:
            self.start()
        return None

    def failed(self, run: dict) -> None:
        if run["run_attempt"] > 1:
            jobs = self.api(f"actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
            red = [job["name"] for job in jobs if job["name"] in CHECKS and job["conclusion"] != "success"]
            raise Refused(
                f"main's own tests fail at {self.sha[:9]}, twice: {', '.join(red)}. {self.link(run['id'])} "
                f"Fix main with a new pull request and deploy that. {WAY_PAST}"
            )
        print(f"Failed: {self.link(run['id'])}. Running its failed jobs once more.", flush=True)
        self.api(f"actions/runs/{run['id']}/rerun-failed-jobs", "-X", "POST")
        self.rerun.add(run["id"])

    def start(self) -> None:
        # CI is started on a branch, never on a commit: once main has moved it would test something else.
        tip = self.api("commits/main")["sha"]
        if tip != self.sha:
            raise Refused(
                f"main has moved on to {tip[:9]} and no test run covers {self.sha[:9]}. Deploy again: that ships "
                f"main as it is now, this change included. {WAY_PAST}"
            )
        if self.starts == 2:
            raise Refused(f"CI was started twice on {self.sha[:9]} and gave no result. {WAY_PAST}")
        print(f"Nothing has tested {self.sha[:9]} as it landed: starting CI on main.", flush=True)
        self.api("actions/workflows/ci.yml/dispatches", "-X", "POST", "-f", "ref=main")
        self.starts += 1
        self.started_at = self.clock()

    def decide(self) -> str:
        """The link of the run that passed on this code. Raises Refused."""
        link = self.pull_request_run()
        began, unread = self.clock(), 0
        while not link:
            try:
                link = self.look()
                unread = 0
            except (CommandFailed, subprocess.TimeoutExpired, ValueError) as error:
                unread += 1
                print(f"Could not read GitHub: {error}", flush=True)
                if unread == FAILED_READS:
                    raise Refused(f"GitHub could not say whether the tests passed: {error}. Deploy again. {WAY_PAST}")
            if not link:
                if self.clock() - began > GIVE_UP_AFTER:
                    raise Refused(
                        f"The tests of {self.sha[:9]} are still running after {GIVE_UP_AFTER // 60} minutes. "
                        f"Deploy again when they have ended. {WAY_PAST}"
                    )
                self.sleep(POLL)
        return link


def main() -> int:
    sha = os.environ["GITHUB_SHA"]
    typed = " ".join(os.environ.get("SKIP_TESTS_REASON", "").split())
    if typed:
        if len(typed) < 10:
            print(f"::error::skip_tests_reason is '{typed}': say why this cannot wait for the tests, or leave it out.")
            return 1
        said, level = f"Deploying {sha[:9]} without knowing that its tests pass. Reason given: {typed}", "::warning::"
    else:
        try:
            tree = run_command("git", "rev-parse", "HEAD^{tree}").strip()
            said, level = (
                f"The tests passed on this code: {Gate(os.environ['GITHUB_REPOSITORY'], sha, tree).decide()}",
                "",
            )
        except Refused as error:
            print(f"::error::{error}")
            return 1
    print(level + said)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        summary.write(said + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
