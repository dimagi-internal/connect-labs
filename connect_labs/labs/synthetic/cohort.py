"""Cohort spec: a declarative YAML describing a synthetic clone cohort.

One file drives both phases — you hand the same spec to ``profile_cohort`` (Phase 1,
safe mode) and ``generate_cohort`` (Phase 2). It names the source opportunities, the
shared labs-only program, and where the bundles live::

    program_id: 10010            # optional — auto-allocated + written back if omitted
    program_name: "KMC (Synthetic)"
    org_name: "Dimagi-KMC (Synthetic)"
    bundle_root: "gdrive:"       # Phase 1 records the resolved gdrive:<folder_id> here
    opportunity_ids: [523, 524, 675, 874, 938, 1234, 1236, 1487, 1488, 1739, 1790]

Phase 1 resolves ``bundle_root`` (creating a Drive run folder when it is bare
``gdrive:``) and writes the concrete value back, so Phase 2 reads from exactly where
Phase 1 wrote. Phase 2 likewise records the allocated ``program_id`` back into the spec.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass
class CohortSpec:
    opportunity_ids: list[int]
    program_name: str = "Synthetic"
    org_name: str = "Synthetic"
    program_id: int | None = None
    bundle_root: str = "gdrive:"
    # When True, Phase 1 profiling curates for analytics signal (floors flag rates +
    # degenerate clinical categoricals, per-opp varied) instead of reproducing the
    # real opps' degeneracy. Numeric bounds + text fabrication apply regardless.
    curate: bool = False
    # Modelled case timelines (spec key ``case_timelines``; ``mirror`` is its old name
    # and still read). Phase 1 models each worker's caseload and each case's timeline
    # and ships cases SAMPLED from those models (generator/fixtures/case_model.py), so
    # each clone reproduces the source's visits/case, cases/FLW, spacing, growth and
    # date-derived axes like an infant growth curve (age = visit_date - dob, #734)
    # without copying any real case. Opt-in per cohort (cohorts/kmc.yaml sets it).
    mirror: bool = False
    # Image behaviour for every clone in the cohort, as a raw ImageConfig dict
    # (corpus, paths, showcase cases). Applied in PHASE 2, not Phase 1.
    #
    # It lives on the spec rather than the profiler because of a distinction the
    # two phases already draw: the profiler MEASURES the source (over_limit rate,
    # flag rates, trajectories) while the spec carries our CHOICES (curate,
    # mirror). Which corpus to photograph with, and which demo cases to stage,
    # are choices — nothing about them is observable in the real opportunity, and
    # baking them into a bundle would freeze a demo decision into a measurement.
    image_config: dict | None = None
    # Invented mother and baby names for the clones' cases, as a raw ``person_names``
    # dict: ``paths`` (mother / child / sex: the app's questions) and
    # ``locale_by_source`` (source opportunity id -> a pool in
    # generator/fixtures/person_names.LOCALES), with an optional ``default_locale``.
    # A Phase-2 CHOICE, like image_config: no real name is ever read or copied.
    person_names: dict | None = None
    # A transplant (transplant.py): generate the measured programme into a DIFFERENT app,
    # in other places, at a declared size -- one clone per ``transplant.clones`` entry
    # instead of one per source. Phase-2 CHOICES, like image_config; Phase 1 measures as
    # always. Needs case_timelines off (a real case belongs to its own app and place).
    transplant: dict | None = None

    @classmethod
    def from_dict(cls, data: dict) -> CohortSpec:
        data = data or {}
        ids = data.get("opportunity_ids")
        if not ids:
            raise ValueError("cohort spec needs a non-empty 'opportunity_ids' list")
        return cls(
            opportunity_ids=[int(x) for x in ids],
            program_name=str(data.get("program_name", "Synthetic")),
            org_name=str(data.get("org_name", "Synthetic")),
            program_id=int(data["program_id"]) if data.get("program_id") is not None else None,
            bundle_root=str(data.get("bundle_root", "gdrive:")),
            curate=bool(data.get("curate", False)),
            mirror=bool(data.get("case_timelines", False) or data.get("mirror", False)),
            image_config=data.get("image_config") or None,
            person_names=data.get("person_names") or None,
            transplant=data.get("transplant") or None,
        )

    @classmethod
    def from_yaml(cls, text: str) -> CohortSpec:
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ValueError(f"cohort spec YAML parse error: {exc}") from exc
        return cls.from_dict(data)

    def to_yaml(self) -> str:
        # Stable field order so a written-back spec stays readable + diff-friendly.
        return yaml.safe_dump(
            {
                "program_id": self.program_id,
                "program_name": self.program_name,
                "org_name": self.org_name,
                "bundle_root": self.bundle_root,
                "curate": self.curate,
                "case_timelines": self.mirror,
                **({"image_config": self.image_config} if self.image_config else {}),
                **({"person_names": self.person_names} if self.person_names else {}),
                **({"transplant": self.transplant} if self.transplant else {}),
                "opportunity_ids": self.opportunity_ids,
            },
            sort_keys=False,
        )


def load_cohort_spec(path) -> CohortSpec:
    return CohortSpec.from_yaml(Path(path).read_text())


def save_cohort_spec(path, spec: CohortSpec) -> None:
    Path(path).write_text(spec.to_yaml())
