"""Vendor connect-cea-models' spec.json files and evidence cards, and re-derive the per-country summary from them.

    python manage.py effectiveness_vendor --from ../connect-cea-models              # live: copy, then derive
    python manage.py effectiveness_vendor --from ../connect-cea-models --ref abc123 # live, at a ref of the checkout
    python manage.py effectiveness_vendor --draft mbw-30nov --from ../connect-cea-models --ref shayoni/mbw
    python manage.py effectiveness_vendor --draft mbw-30nov --remove                # drop a draft
    python manage.py effectiveness_vendor                                            # derive only

Labs runs the models' own formulas from ``connect_labs/effectiveness/data/<model>.json`` (the *live* version) and shows
each input's evidence card from ``data/evidence/<model>.json`` (``effectiveness.evidence``) and its changes from
``data/history/<model>.json`` (``effectiveness.history``).
``effectiveness/data/cea_models.json`` keeps each country's name and alpha-3 code, the models' labels and Sheet links,
and GiveWell's bar; its numbers (multiple, price and deaths averted per 100,000 at the country's own figures) are
worked out here from the live specs, never typed, so the two cannot disagree.

``--draft <name>`` vendors the same files into ``data/drafts/<name>/`` instead: a version Labs can show next to live
(``?model_version=<name>`` on any page, ``model_version`` on the cea_ tools) and compare every saved scenario under,
without changing anything live. **Promoting a draft** is vendoring its ref as live (``--from <checkout> --ref <ref>``),
then removing the draft (``--draft <name> --remove``) in the same PR.

``--ref`` reads the files at that commit, branch or tag of the checkout (``git show``) without checking it out, so the
checkout is only ever read. Without it, the files are read from the working tree at its HEAD.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import date
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from connect_labs.effectiveness import engine, evidence, history, result, workforce_vendor

SUMMARY = Path(__file__).resolve().parents[2] / "data" / "cea_models.json"
REPO = "dimagi-internal/connect-cea-models"


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)


def _read(root: Path, rel: str, ref: str | None) -> bytes | None:
    """A file of the checkout, at ``ref`` when given (else the working tree); None when it is not there."""
    if ref:
        got = subprocess.run(["git", "-C", str(root), "show", f"{ref}:{rel}"], capture_output=True)
        return got.stdout if got.returncode == 0 else None
    f = root / rel
    return f.read_bytes() if f.is_file() else None


def vendor(root: Path, dest: Path, ref: str | None = None) -> dict:
    """Copy every spec, evidence and history file from the checkout ``root`` (at ``ref``) into ``dest``; write its
    SOURCE.json. Returns what SOURCE.json says. Raises ``CommandError`` for a missing spec; a missing evidence or
    history file is skipped."""
    commit = _git(root, "rev-parse", ref or "HEAD")
    if commit.returncode != 0:
        raise CommandError(f"{root} has no ref {ref or 'HEAD'!r}: {commit.stderr.strip()}")
    files = []
    specs = {}
    for m in engine.MODELS:
        rel = f"models/{m}/spec.json"
        got = _read(root, rel, ref)
        if got is None:
            raise CommandError(f"{root}/{rel} not found" + (f" at {ref}" if ref else ""))
        json.loads(got)  # a spec that does not parse is not vendored
        specs[m] = got
        files.append(rel)
    notes = {}
    for rel in (*(f"evidence/{n}.json" for n in evidence.FILES), *(f"history/{m}.json" for m in engine.MODELS)):
        got = _read(root, rel, ref)
        if got is not None:
            json.loads(got)
            notes[rel] = got
            files.append(rel)
    dest.mkdir(parents=True, exist_ok=True)
    for m, body in specs.items():
        (dest / f"{m}.json").write_bytes(body)
    for rel, body in notes.items():
        (dest / rel).parent.mkdir(exist_ok=True)
        (dest / rel).write_bytes(body)
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    src = {"repo": REPO, "commit": commit.stdout.strip(), "branch": branch, "files": files}
    if ref:
        src["ref"] = ref
    (dest / "SOURCE.json").write_text(json.dumps(src, indent=1) + "\n", encoding="utf-8")
    engine.spec.cache_clear()
    evidence.clear()
    history.clear()
    return src


class Command(BaseCommand):
    help = (
        "Vendor connect-cea-models' spec.json files and evidence cards (live, or as a draft with --draft) and "
        "re-derive effectiveness/data/cea_models.json from the live specs."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--from", dest="src", help="A connect-cea-models checkout to copy models/<m>/spec.json and evidence/ from."
        )
        parser.add_argument("--ref", help="A commit, branch or tag of the checkout to read the files at (git show).")
        parser.add_argument(
            "--draft", help="Vendor into data/drafts/<name>/ as a draft model version instead of live."
        )
        parser.add_argument("--remove", action="store_true", help="With --draft: delete that draft.")

    def handle(self, *args, src=None, ref=None, draft=None, remove=False, **options):
        if draft is not None:
            if not engine.valid_draft_name(draft):
                raise CommandError(
                    "A draft's name is 1-40 lower-case letters, digits, '-' or '_', starting with a letter or digit, "
                    "and not 'live'."
                )
            dest = engine.DRAFTS / draft
            if remove:
                if not dest.is_dir():
                    raise CommandError(f"There is no draft called {draft!r}.")
                shutil.rmtree(dest)
                engine.spec.cache_clear()
                evidence.clear()
                history.clear()
                self.stdout.write(self.style.SUCCESS(f"removed draft {draft}"))
                return
            if not src:
                raise CommandError("A draft is vendored from a checkout: give --from (and --ref for another ref).")
            got = vendor(Path(src), dest, ref)
            self.stdout.write(self.style.SUCCESS(f"vendored draft {draft} from {REPO} @ {got['commit'][:7]}"))
            return
        if remove:
            raise CommandError("--remove removes a draft: give --draft <name>.")

        if src:
            got = vendor(Path(src), engine.DATA, ref)
            self.stdout.write(
                f"copied specs and evidence from {src} @ {got['commit'][:7]}; "
                f"workforce: {workforce_vendor.vendor(Path(src)).name}"
            )

        with engine.using(engine.LIVE):
            summary = json.loads(SUMMARY.read_text(encoding="utf-8"))
            for iso2, c in summary["countries"].items():
                for m in engine.MODELS:
                    r = result.model_country_result(m, c["iso3"])
                    if r is None:
                        raise CommandError(f"{m} has no figures for {c['iso3']}")
                    c[m] = {"x": r["x"], "unit_cost": r["price"], "deaths_per_100k": r["deaths_per_100k"]}
            summary["models"]["kc"]["variant"] = (
                "home visits after discharge; risk = the model's own figure where it sets the country (Uganda), "
                "otherwise 4 x its newborn mortality"
            )
            summary["source"] = (
                f"connect_labs/effectiveness/data (connect-cea-models @ {engine.source()['commit'][:7]})"
            )
        # Dated only when a figure moved, so a re-vendor that changes nothing leaves the file (and the daily
        # re-vendor's diff, scripts/cea_models_sync.sh) alone.
        before = json.loads(SUMMARY.read_text(encoding="utf-8"))
        if {k: v for k, v in before.items() if k != "generated"} != {
            k: v for k, v in summary.items() if k != "generated"
        }:
            summary["generated"] = date.today().isoformat()
        SUMMARY.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.stdout.write(self.style.SUCCESS(f"re-derived {len(summary['countries'])} countries into {SUMMARY.name}"))
