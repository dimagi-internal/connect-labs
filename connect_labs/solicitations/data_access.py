"""Data access for solicitations -- the single choke point.

Every read and write of a solicitation, response or review goes through
`SolicitationsDataAccess`, which runs as one caller (a request, or a user for
MCP tools and agents) and enforces that caller's standing here, once
(`solicitations/access.py`). Views, MCP tools and AI agents do not check
permissions themselves; they get `None`/`[]` for what the caller may not see and
`PermissionDenied` for what they may not do.

The store is the labs database (`local_models.py`). Returned objects are the
models themselves, which keep the property names the old LabsRecord proxies
exposed (`title`, `is_public`, `criteria_locked`, `solicitation_id`,
`llo_entity_name`, `reward_budget`, `reviewer_username` ...).

Edits MERGE: a key the caller does not send is never cleared.
"""

from __future__ import annotations

import logging
from datetime import date, datetime

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import HttpRequest
from django.utils import timezone

from connect_labs.solicitations import access, demo, reach, service_areas, vocabulary
from connect_labs.solicitations.local_models import (
    AWARD_STAGES,
    OUTCOMES,
    REVIEW_AI,
    REVIEW_HUMAN,
    SOURCE_LABS,
    STANCES,
    RubricVersion,
    Solicitation,
    SolicitationResponse,
    SolicitationReview,
    weighted_score,
)
from connect_labs.solicitations.validation import validate_solicitation_payload

logger = logging.getLogger(__name__)

# The old LabsRecord types, named by the prod import.
SOLICITATION_TYPE = "solicitation"
RESPONSE_TYPE = "solicitation_response"
REVIEW_TYPE = "solicitation_review"

_TEXT_FIELDS = (
    "title",
    "description",
    "scope_of_work",
    "solicitation_type",
    "status",
    "estimated_scale",
    "contact_email",
    "program_name",
    "currency",
)
_JSON_LIST_FIELDS = ("questions", "evaluation_criteria", "plans", "source_plan_ids", "service_area_limits")
_DATE_FIELDS = ("application_deadline", "expected_start_date", "expected_end_date")
_INT_FIELDS = ("connect_opportunity_id", "fund_id", "source_program_id", "source_group_id")
# Not data fields: who owns a call and where it is listed travel beside the payload.
_ENVELOPE_KEYS = ("is_public", "org_slug", "owner_org", "program_id", "organization_id")

_RESPONDENT_FIELDS = (
    "responses",
    "submitted_by_name",
    "submitted_by_email",
    "org_name",
    "llo_entity_name",
    "selected_plan_ids",
    "selected_plan_names",
    "service_areas",
    # After `service_areas`: the ratings are checked against the areas just set.
    "service_area_reach",
)
_RESPONDENT_STATUSES = ("draft", "submitted")
_OWNER_RESPONSE_STATUSES = ("submitted", "under_review", "rejected")


class AlreadyAwarded(Exception):
    """An award of a response that was already awarded: refused, so no second
    fund allocation and no second email."""


class HasResponses(Exception):
    """A delete that would destroy responses or reviews, without `force`."""

    def __init__(self, responses: int, reviews: int):
        self.responses, self.reviews = responses, reviews
        super().__init__(f"{responses} responses + {reviews} reviews would be destroyed")


def _clean_criteria(criteria) -> list[dict]:
    """A round's criteria as stored: {id, name, weight, scoring_guide, rationale}, weights summing to 100."""
    cleaned, seen = [], set()
    for raw in criteria or []:
        cid = str(raw.get("id") or "").strip()
        name = str(raw.get("name") or "").strip()
        if not cid or not name:
            raise ValidationError({"criteria": "Every criterion needs an id and a name."})
        if cid in seen:
            raise ValidationError({"criteria": f"Criterion id {cid!r} appears twice."})
        seen.add(cid)
        cleaned.append(
            {
                "id": cid,
                "name": name,
                "weight": float(raw.get("weight") or 0),
                "scoring_guide": str(raw.get("scoring_guide") or ""),
                "rationale": str(raw.get("rationale") or ""),
            }
        )
    total = sum(c["weight"] for c in cleaned)
    if cleaned and abs(total - 100) > 0.5:
        raise ValidationError({"criteria": f"Weights add up to {total:g}, not 100."})
    return cleaned


def _resolve_limits(payload: dict) -> None:
    """Turn sent service_area_limits descriptors into resolved boundaries, in place."""
    if "service_area_limits" in payload:
        payload["service_area_limits"] = service_areas.normalise(
            payload["service_area_limits"], field="service_area_limits"
        )


def _require_areas_to_submit(response) -> None:
    """A call limited to some areas asks where in them you would work: one area at least, to submit."""
    solicitation = response.solicitation
    if service_areas.area_mode(solicitation) == service_areas.AREA_MODE_WITHIN and not service_areas.says_where(
        response.service_areas
    ):
        raise ValidationError({"service_areas": "Pick at least one area you would work in to submit."})


def _require_reach_to_submit(response) -> None:
    """Every place a response names is rated for how easy it is to reach (`reach`); pages ask this."""
    if response.service_areas:
        reach.clean(response.service_area_reach, response.service_areas, required=True, field="service_areas")


def _parse_date(value):
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def _parse_datetime(value):
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed)
    return parsed


def _int_or_none(value):
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def by_public_id(queryset, record_id):
    """An imported row by its prod id first (links already sent), then by pk."""
    record_id = _int_or_none(record_id)
    if record_id is None:
        return None
    row = queryset.filter(legacy_record_id=record_id).first()
    return row if row is not None else queryset.filter(pk=record_id).first()


class SolicitationsDataAccess:
    """Solicitations, responses and reviews, as one caller.

    Args:
        program_id: Default programme for a new call (and its owner, via the
            programme's running organisation, when no owner is named).
        organization_id: Default owner for a new call (a LabsOrg slug, Connect
            slug or Connect id).
        access_token: Connect OAuth token. Only fund allocation on award needs
            it (funds are prod records); everything else is local.
        request: The request; its user is the caller and its session supplies
            the token and Connect organisations.
        user: The caller when there is no request (MCP tools, Celery).
    """

    def __init__(
        self,
        program_id: str | int | None = None,
        organization_id: str | int | None = None,
        access_token: str | None = None,
        request: HttpRequest | None = None,
        user=None,
    ):
        labs_context = getattr(request, "labs_context", None) or {}
        self.program_id = _int_or_none(program_id) or _int_or_none(labs_context.get("program_id"))
        self.organization_id = organization_id or labs_context.get("organization_id")
        self.request = request

        if not access_token and request is not None:
            labs_oauth = (getattr(request, "session", None) or {}).get("labs_oauth", {}) or {}
            if timezone.now().timestamp() < (labs_oauth.get("expires_at") or 0):
                access_token = labs_oauth.get("access_token")
        self.access_token = access_token

        if user is None and request is not None:
            user = getattr(request, "user", None)
        self.caller = access.Caller(user=user, request=request)

    @property
    def user(self):
        return self.caller.user if self.caller.is_authenticated else None

    # =========================================================================
    # Solicitations
    # =========================================================================

    def _calls(self):
        return Solicitation.objects.calls().select_related("owner_org", "created_by")

    def get_solicitations(
        self,
        status: str | None = None,
        solicitation_type: str | None = None,
        *,
        org=None,
        program_id: int | None = None,
        include_listed: bool = False,
    ) -> list[Solicitation]:
        """The calls this caller manages (staff: every call), newest first.

        `org` narrows to one organisation's calls: all of them for someone who
        manages it, its publicly visible ones for anyone else. `include_listed`
        adds every publicly visible call.
        """
        qs = self._calls()
        if org is not None:
            org = access.resolve_org(org)
            if org is None:
                return []
            qs = qs.filter(owner_org=org)
            if not access.can_manage_org(self.caller, org):
                qs = qs.exclude(status="draft")
                if not demo.is_demo_org(org):
                    qs = qs.filter(listed=True)
        elif not self.caller.is_operator:
            scope = Q(owner_org__in=[o.pk for o in access.manageable_orgs(self.caller)])
            if include_listed:
                scope |= Q(listed=True) & ~Q(status="draft")
            qs = qs.filter(scope)
        if program_id not in (None, ""):
            qs = qs.filter(program_id=_int_or_none(program_id))
        if status:
            qs = qs.filter(status=status)
        if solicitation_type:
            qs = qs.filter(solicitation_type=solicitation_type)
        return list(qs.order_by("-created_at", "-pk"))

    def get_public_solicitations(
        self,
        solicitation_type: str | None = None,
        *,
        open_only: bool = False,
        owner=None,
    ) -> list[Solicitation]:
        """Listed, published calls -- readable by anyone, signed in or not.

        `open_only`: still taking responses (active, deadline today or later).
        """
        qs = self._calls().filter(listed=True).exclude(status="draft")
        if solicitation_type:
            qs = qs.filter(solicitation_type=solicitation_type)
        if owner is not None:
            org = access.resolve_org(owner)
            if org is None:
                return []
            qs = qs.filter(owner_org=org)
        if open_only:
            today = timezone.localdate()
            qs = qs.filter(status="active").filter(
                Q(application_deadline__isnull=True) | Q(application_deadline__gte=today)
            )
        return list(qs.order_by("application_deadline", "-created_at"))

    def get_solicitations_by_fund_id(self, fund_id: int) -> list[Solicitation]:
        """Calls linked to a fund that this caller can see."""
        qs = self._calls().filter(fund_id=_int_or_none(fund_id))
        return [s for s in qs if access.can_read(self.caller, s)]

    def get_solicitation_by_id(self, solicitation_id: int) -> Solicitation | None:
        """A call by its public id (prod id if imported, else pk), or None if missing or not readable."""
        solicitation = by_public_id(self._calls(), solicitation_id)
        if solicitation is None or not access.can_read(self.caller, solicitation):
            return None
        return solicitation

    # --- past calls: the marketplace's historical rounds, read-only -----------

    def get_past_calls(self) -> list[Solicitation]:
        """Directory rounds that have finished, newest first, for anyone.

        Read-only: no method here edits, deletes, answers or awards one --
        every other path reads `_calls()`, which leaves them out, except
        `get_round_form`, which shows a round's questions and nothing else.
        """
        from connect_labs.solicitations import past_calls

        return past_calls.all_past_calls()

    def get_open_calls(self) -> list[Solicitation]:
        """Directory rounds still taking applications, for anyone: the real EOIs."""
        from connect_labs.solicitations import past_calls

        return past_calls.all_open_calls()

    def get_round_form(self, solicitation_id) -> Solicitation | None:
        """A directory round, by public id, for its form only -- to someone signed in.

        The round's questions are its application form, which it put in front
        of anyone it wanted answers from. Its responses came through that
        Google Form, so this is read-only: nothing answers a round here.
        """
        if not self.caller.is_authenticated:
            return None
        return by_public_id(Solicitation.objects.directory_rounds(), solicitation_id)

    def set_round_summary(self, slug: str, url: str) -> Solicitation:
        """Link a directory round to its written summary, or clear the link with an empty url."""
        from django.core.validators import URLValidator

        round_ = Solicitation.objects.select_related("owner_org").filter(slug=slug).first()
        if round_ is not None and not access.is_directory_round(round_):
            # An owned call's summary is its managers' to link; to anyone else it does not exist.
            if not access.can_manage(self.caller, round_):
                round_ = None
        if round_ is None:
            raise Solicitation.DoesNotExist(f"No marketplace round with slug {slug!r}")
        access.require(
            access.can_set_round_criteria(self.caller, round_) or not access.is_directory_round(round_),
            "Only members of the organisation that ran this round may link its summary.",
        )
        url = (url or "").strip()
        if url:
            URLValidator(schemes=["https"])(url)
        round_.summary_url = url
        round_.save(update_fields=["summary_url"])
        return round_

    def set_round_priority_countries(self, slug: str, countries: list) -> Solicitation:
        """Set the countries a directory round puts first, or clear them with an empty list.

        Names are resolved to ISO 3166's own words, so "DRC" and "Congo, the
        Democratic Republic of the" are one country. A name nothing resolves is
        refused rather than stored: a priority that can never match anyone
        looks like a country with no applicants.
        """
        from django.core.exceptions import ValidationError

        from connect_labs.marketplace import countries as country_names

        round_ = Solicitation.objects.directory_rounds().select_related("owner_org").filter(slug=slug).first()
        if round_ is None:
            raise Solicitation.DoesNotExist(f"No marketplace round with slug {slug!r}")
        access.require(
            access.can_set_round_criteria(self.caller, round_),
            "Only members of the organisation that ran this round may set its priority countries.",
        )
        names: list[str] = []
        unresolved: list[str] = []
        for raw in countries or []:
            found, missed = country_names.parse_cell(str(raw))
            unresolved.extend(missed)
            names.extend(n for n in found if n not in names)
        if unresolved:
            raise ValidationError(f"Not countries: {', '.join(unresolved)}")
        round_.priority_countries = names
        round_.save(update_fields=["priority_countries"])
        return round_

    def set_round_goals(self, slug: str, goals: dict) -> Solicitation:
        """Set what a directory round set out to achieve, or clear it with an empty object.

        Checked against the round's own questions (`marketplace.goals.normalise`),
        so a goal that could only ever count nobody is refused rather than shown
        as zero.
        """
        from connect_labs.marketplace import goals as round_goals

        round_ = Solicitation.objects.directory_rounds().select_related("owner_org").filter(slug=slug).first()
        if round_ is None:
            raise Solicitation.DoesNotExist(f"No marketplace round with slug {slug!r}")
        access.require(
            access.can_set_round_criteria(self.caller, round_),
            "Only members of the organisation that ran this round may set its goals.",
        )
        round_.goals = round_goals.normalise(
            goals or {}, round_.questions, round_.priority_countries, round_.followup_forms
        )
        round_.save(update_fields=["goals"])
        return round_

    def decide_screen(self, response_id: int, result: str, why: str):
        """A person's word on a directory round submission's Screen (`marketplace.screen`).

        It outranks the checks. `result` is "pass" or "fail", `why` is required.
        "clear" removes this submission's decision; the organisation's checks
        count again only when none of its other submissions has a decision
        (the latest one on any of them counts). Only those who review the
        round may decide.
        """
        from connect_labs.solicitations.local_models import ScreenDecision

        response = (
            SolicitationResponse.objects.filter(
                pk=response_id, solicitation__in=Solicitation.objects.directory_rounds()
            )
            .select_related("solicitation", "solicitation__owner_org")
            .first()
        )
        if response is None:
            raise SolicitationResponse.DoesNotExist(f"No marketplace round submission {response_id}")
        access.require(
            access.can_set_round_criteria(self.caller, response.solicitation),
            "Only those who review this round may decide its Screen.",
        )
        if not (response.solicitation.goals or {}).get("screen"):
            raise ValueError("This round does not use the Screen.")
        if result == "clear":
            ScreenDecision.objects.filter(response=response).delete()
            return None
        if result not in ("pass", "fail"):
            raise ValueError("result must be pass, fail or clear.")
        why = (why or "").strip()
        if not why:
            raise ValueError("Say why.")
        decision, _ = ScreenDecision.objects.update_or_create(
            response=response,
            defaults={"result": result, "why": why[:500], "decided_by": self.user, "decided_at": timezone.now()},
        )
        return decision

    def set_round_followup_forms(self, slug: str, forms: list) -> Solicitation:
        """Name where a directory round's follow-up forms are, or clear them with an empty list.

        Their answers add to the applicants they link to and are read at the
        next import (`marketplace.followup_responses`); removing a form removes
        its follow-ups then.
        """
        from connect_labs.marketplace import followup_responses

        round_ = Solicitation.objects.directory_rounds().select_related("owner_org").filter(slug=slug).first()
        if round_ is None:
            raise Solicitation.DoesNotExist(f"No marketplace round with slug {slug!r}")
        access.require(
            access.can_set_round_criteria(self.caller, round_),
            "Only members of the organisation that ran this round may set its follow-up forms.",
        )
        round_.followup_forms = followup_responses.normalise_forms(forms, round_.followup_forms)
        round_.save(update_fields=["followup_forms"])
        return round_

    def link_round_followup(self, slug: str, form: str, org_name: str, response_id: int | None) -> tuple:
        """Say which application a round's follow-up belongs to, or take that back (None).

        Returns (round, the follow-ups it covers), linked at once.
        """
        from connect_labs.marketplace import followup_responses

        round_ = Solicitation.objects.directory_rounds().select_related("owner_org").filter(slug=slug).first()
        if round_ is None:
            raise Solicitation.DoesNotExist(f"No marketplace round with slug {slug!r}")
        access.require(
            access.can_set_round_criteria(self.caller, round_),
            "Only members of the organisation that ran this round may link its follow-ups.",
        )
        return round_, followup_responses.set_link(round_, form, org_name, response_id)

    def classify_round_area_choices(self, slug: str) -> dict:
        """Queue the AI labelling of a round's "how did you choose your areas" answers.

        Only those who may set the round's goals may start it. Returns how many
        answers are waiting for a label (new, or changed since they were labelled).
        """
        from connect_labs.marketplace import area_choice

        round_ = Solicitation.objects.directory_rounds().select_related("owner_org").filter(slug=slug).first()
        if round_ is None:
            raise Solicitation.DoesNotExist(f"No marketplace round with slug {slug!r}")
        access.require(
            access.can_set_round_criteria(self.caller, round_),
            "Only members of the organisation that ran this round may classify its answers.",
        )
        if not (round_.goals or {}).get("area_choice_questions"):
            raise ValidationError("This round's goals name no area_choice_questions.")
        waiting = len(area_choice.stale(round_))
        return {
            "slug": round_.slug,
            "answered": len(area_choice.answers(round_)),
            "waiting": waiting,
            "queued": bool(waiting) and area_choice.queue(round_),
        }

    def set_round_criteria(self, slug: str, criteria: list, basis: str = "", outcome_rules: str = "") -> Solicitation:
        """Replace a directory round's evaluation criteria, and bump its rubric version.

        Each criterion is {id, name, weight, scoring_guide, rationale}; weights
        are percentages. `outcome_rules` says how scores become outcomes (slots,
        conditions, overrides) and is kept on the new version. Reviews already
        scored keep the version they scored.
        """
        round_ = Solicitation.objects.directory_rounds().select_related("owner_org").filter(slug=slug).first()
        if round_ is None:
            raise Solicitation.DoesNotExist(f"No marketplace round with slug {slug!r}")
        access.require(
            access.can_set_round_criteria(self.caller, round_),
            "Only members of the organisation that ran this round may set its criteria.",
        )
        cleaned = _clean_criteria(criteria)
        previous = _int_or_none((round_.rubric_version or "v0").lstrip("v")) or 0
        # The highest version any earlier rubric used: a deleted version's
        # number is never reused, so a review's version always means one thing.
        used = [_int_or_none(v.lstrip("v")) or 0 for v in round_.rubric_versions.values_list("version", flat=True)]
        round_.evaluation_criteria = cleaned
        round_.criteria_basis = basis or ""
        round_.rubric_version = f"v{max([previous, *used]) + 1}"
        round_.save(update_fields=["evaluation_criteria", "criteria_basis", "rubric_version"])
        RubricVersion.objects.create(
            solicitation=round_,
            version=round_.rubric_version,
            criteria=cleaned,
            basis=basis or "",
            outcome_rules=(outcome_rules or "").strip(),
            created_by=self.user,
        )
        return round_

    def set_round_observations(
        self, slug: str, version: str, observations: str, compared_with: str = ""
    ) -> RubricVersion:
        """Write (or, with empty text, clear) the AI Observations on one criteria version's scores.

        `compared_with` names the version the observations read the scores
        against, usually the one before. Writing again replaces them. Only
        members of the organisation that ran the round may write them.
        """
        round_ = Solicitation.objects.directory_rounds().select_related("owner_org").filter(slug=slug).first()
        if round_ is None:
            raise Solicitation.DoesNotExist(f"No marketplace round with slug {slug!r}")
        access.require(
            access.can_set_round_criteria(self.caller, round_),
            "Only members of the organisation that ran this round may write its AI Observations.",
        )
        record = round_.rubric_versions.filter(version=version).first()
        if record is None:
            raise RubricVersion.DoesNotExist(f"{slug} has no criteria version {version}.")
        compared_with = (compared_with or "").strip()
        if compared_with and (
            compared_with == version or not round_.rubric_versions.filter(version=compared_with).exists()
        ):
            raise ValidationError({"compared_with": f"{compared_with} is not another version of {slug}."})
        text = (observations or "").strip()
        record.observations = text
        record.observations_compared_with = compared_with if text else ""
        record.observations_by = self.user if text else None
        record.observations_at = timezone.now() if text else None
        record.save(update_fields=["observations", "observations_compared_with", "observations_by", "observations_at"])
        return record

    def get_past_call(self, key) -> Solicitation | None:
        """One directory round by slug or id, open or finished, or None."""
        from connect_labs.solicitations import past_calls

        return past_calls.get_round(key)

    def past_call_applicant_count(self, call) -> int | None:
        """How many organisations applied -- to someone signed in; None otherwise.

        Never who: applicants are the marketplace's, behind its login.
        """
        if not self.caller.is_authenticated:
            return None
        from connect_labs.solicitations import past_calls

        return past_calls.organisations_applied(call)

    def standing(self, solicitation) -> str:
        return access.standing(self.caller, solicitation)

    def can_manage(self, solicitation) -> bool:
        return access.can_manage(self.caller, solicitation)

    def manageable_orgs(self):
        return access.manageable_orgs(self.caller)

    def count_responses(self, solicitation) -> int:
        """Submitted (non-draft) responses -- what an owner sees in their inbox."""
        return solicitation.responses.exclude(status="draft").count()

    def _resolve_owner(self, data: dict, owner_org=None):
        for key in (owner_org, data.get("org_slug"), data.get("owner_org"), data.get("organization_id")):
            if key not in (None, ""):
                org = access.resolve_org(key)
                if org is None:
                    raise ValidationError({"org_slug": f"no organisation {key!r} in labs"})
                return org
        if self.organization_id:
            org = access.resolve_org(self.organization_id)
            if org is not None:
                return org
        program_id = _int_or_none(data.get("program_id")) or self.program_id
        if program_id is not None:
            from connect_labs.supply_chain.runner import running_org

            # A declared runner owns its programme's calls; whether this caller
            # may create one is asked by create_solicitation, as for any owner.
            org = running_org(program_id)
            if org is not None:
                return org
            # Otherwise the programme's own organisation -- but only for someone
            # who could manage it anyway: seeing a programme is not owning it.
            org = access.programme_owner(self.caller, program_id)
            if org is not None and access.can_manage_org(self.caller, org):
                return org
            reason = (
                f"program {program_id} belongs to {org.name}, which you are not a member of"
                if org is not None
                else f"program {program_id} has no running organisation and no organisation labs knows"
            )
            raise ValidationError(
                {"org_slug": f"{reason}, so it cannot own this call. Name the owning organisation with org_slug."}
            )
        raise ValidationError({"org_slug": "Name the organisation that owns this call (org_slug)."})

    def create_solicitation(self, data: dict, *, owner_org=None) -> Solicitation:
        """Create a call owned by an organisation the caller manages.

        The owner is, in order: `owner_org`, `org_slug`/`owner_org`/
        `organization_id` in `data`, this access's `organization_id`, or the
        running organisation of `program_id` (in `data`, else this access's).
        Raises ValidationError for drift or a missing owner, PermissionDenied
        if the caller does not manage the owner.
        """
        data = dict(data)
        owner = self._resolve_owner(data, owner_org)
        access.require(
            access.can_manage_org(self.caller, owner),
            f"You are not a member of {owner.name}, so you cannot create a call for it.",
        )
        payload = {k: v for k, v in data.items() if k not in _ENVELOPE_KEYS}
        _resolve_limits(payload)
        validate_solicitation_payload(payload)

        solicitation = Solicitation(
            source=SOURCE_LABS,
            owner_org=owner,
            program_id=_int_or_none(data.get("program_id")) or self.program_id,
            listed=bool(data.get("is_public", False)),
            created_by=self.user,
        )
        self._apply_fields(solicitation, payload)
        if payload.get("criteria_locked"):
            solicitation.criteria_locked_at = _parse_datetime(payload.get("criteria_locked_at")) or timezone.now()
        solicitation.save()
        return solicitation

    def update_solicitation(self, solicitation_id: int, data: dict) -> Solicitation:
        """Merge `data` into a call the caller manages. Unsent fields are kept.

        The rubric lock holds here, whatever the caller: once locked, the
        evaluation criteria cannot change and the lock cannot be lifted.
        """
        solicitation = self._managed_solicitation(solicitation_id)
        data = dict(data)
        payload = {k: v for k, v in data.items() if k not in _ENVELOPE_KEYS}
        payload.pop("created_by", None)  # provenance, never edited
        payload.pop("criteria_locked_at", None)  # stamped here, never sent

        if solicitation.criteria_locked:
            if "evaluation_criteria" in payload and (payload["evaluation_criteria"] or []) != (
                solicitation.evaluation_criteria or []
            ):
                raise ValidationError(
                    {"evaluation_criteria": "the rubric is locked: its criteria cannot change after publishing"}
                )
            if "criteria_locked" in payload and not payload["criteria_locked"]:
                raise ValidationError({"criteria_locked": "the rubric is locked and cannot be unlocked"})

        _resolve_limits(payload)
        merged = {k: v for k, v in solicitation.to_data().items() if k != "created_by"}
        merged.update(payload)
        validate_solicitation_payload(merged, partial=True)

        new_owner = None
        for key in ("org_slug", "owner_org"):
            if data.get(key) not in (None, ""):
                new_owner = access.resolve_org(data[key])
                if new_owner is None:
                    raise ValidationError({"org_slug": f"no organisation {data[key]!r} in labs"})
        if new_owner is not None and new_owner.pk != solicitation.owner_org_id:
            access.require(
                access.can_manage_org(self.caller, new_owner),
                f"You are not a member of {new_owner.name}, so you cannot hand this call to it.",
            )
            solicitation.owner_org = new_owner

        self._apply_fields(solicitation, payload)
        if payload.get("criteria_locked") and not solicitation.criteria_locked_at:
            solicitation.criteria_locked_at = timezone.now()
        if "is_public" in data:
            solicitation.listed = bool(data["is_public"])
        if "program_id" in data:
            solicitation.program_id = _int_or_none(data["program_id"])
        solicitation.save()
        return solicitation

    def delete_solicitation(self, solicitation_id: int, *, force: bool = False) -> dict:
        """Delete a call and, with `force`, its responses and reviews. Returns the counts."""
        solicitation = self._managed_solicitation(solicitation_id)
        responses = solicitation.responses.count()
        reviews = SolicitationReview.all_versions.filter(response__solicitation=solicitation).count()
        if (responses or reviews) and not force:
            raise HasResponses(responses, reviews)
        solicitation.delete()  # responses and reviews cascade
        return {"solicitations": 1, "responses": responses, "reviews": reviews}

    def _managed_solicitation(self, solicitation_id) -> Solicitation:
        solicitation = by_public_id(self._calls(), solicitation_id)
        if solicitation is None or not access.can_read(self.caller, solicitation):
            raise Solicitation.DoesNotExist(f"Solicitation {solicitation_id} not found")
        access.require(
            access.can_manage(self.caller, solicitation),
            "Only the organisation that owns this call (or platform support) can change it.",
        )
        return solicitation

    @staticmethod
    def _apply_fields(solicitation, payload: dict) -> None:
        for name in _TEXT_FIELDS:
            if name in payload:
                setattr(solicitation, name, payload[name] or "")
        for name in _JSON_LIST_FIELDS:
            if name in payload:
                setattr(solicitation, name, payload[name] or [])
        for name in _DATE_FIELDS:
            if name in payload:
                setattr(solicitation, name, _parse_date(payload[name]))
        for name in _INT_FIELDS:
            if name in payload:
                setattr(solicitation, name, _int_or_none(payload[name]))
        solicitation.currency = (solicitation.currency or "").upper()

    # =========================================================================
    # Responses
    # =========================================================================

    def get_responses_for_solicitation(self, solicitation_id: int) -> list[SolicitationResponse]:
        """Every submitted response for an owner/operator; the caller's own otherwise."""
        solicitation = self.get_solicitation_by_id(solicitation_id)
        if solicitation is None:
            return []
        qs = solicitation.responses.select_related("llo_entity", "submitted_by", "solicitation")
        if access.can_manage(self.caller, solicitation):
            qs = qs.filter(~Q(status="draft") | Q(submitted_by_id=self.caller.user_pk))
        elif self.caller.user_pk is not None:
            qs = qs.filter(submitted_by_id=self.caller.user_pk)
        else:
            return []
        return list(qs.order_by("submission_date", "pk"))

    def get_response_by_id(self, response_id: int) -> SolicitationResponse | None:
        # A directory round's submissions are read and reviewed here by its
        # owner (`access.can_read_response`); nothing edits or awards them.
        response = by_public_id(
            SolicitationResponse.objects.select_related(
                "solicitation", "solicitation__owner_org", "llo_entity", "submitted_by"
            ),
            response_id,
        )
        if response is None or not access.can_read_response(self.caller, response):
            return None
        return response

    def get_my_response(self, solicitation_id: int) -> SolicitationResponse | None:
        """The caller's draft if they have one, else their latest response."""
        if self.caller.user_pk is None:
            return None
        solicitation = self.get_solicitation_by_id(solicitation_id)
        if solicitation is None:
            return None
        mine = solicitation.responses.filter(submitted_by_id=self.caller.user_pk)
        return mine.filter(status="draft").order_by("-pk").first() or mine.order_by("-pk").first()

    def get_my_applications(self) -> list[SolicitationResponse]:
        """Every response from the caller's side, on calls and directory rounds alike.

        What the caller submitted (drafts included), and what was submitted
        for any organisation they belong to by grant -- whoever filled in the
        form, here or on a round's Google Form. Newest call first.
        """
        if self.caller.user_pk is None:
            return []
        orgs = [org.pk for org in access.member_orgs(self.caller)]
        mine = Q(submitted_by_id=self.caller.user_pk)
        ours = Q(llo_entity_id__in=orgs, synthetic=False) & ~Q(status="draft")
        return list(
            SolicitationResponse.objects.filter(mine | ours)
            .select_related("solicitation", "solicitation__owner_org", "llo_entity")
            .order_by("-solicitation__application_deadline", "-submission_date", "-pk")
        )

    def amend_response(self, response_id: int, data: dict, *, require_reach: bool = False) -> SolicitationResponse:
        """Change a submitted response while its call is open (`access.can_amend_response`).

        On a directory round only `service_areas`: its answers came from the
        Google Form and the next import from the sheet writes them again (it
        never touches the areas). On a call, the answers and the areas. Never
        who it is from, its status, or its plans. ``require_reach``: every place
        must be rated for how easy it is to reach (a page asks this).
        """
        response = self._response_or_missing(response_id)
        access.require(
            access.can_amend_response(self.caller, response),
            "Only the organisation that sent this response can change it, and only while its call is open.",
        )
        solicitation = response.solicitation
        areas_fields = {"service_areas", "service_area_reach"}
        allowed = areas_fields if access.is_directory_round(solicitation) else {"responses", *areas_fields}
        refused = sorted(set(data) - allowed)
        if refused:
            raise ValidationError({name: "cannot be changed on a submitted response" for name in refused})
        changed = []
        if "responses" in data:
            response.responses = data["responses"] or {}
            changed.append("responses")
        if "service_areas" in data:
            if service_areas.area_mode(solicitation) == service_areas.AREA_MODE_PLANS:
                raise ValidationError({"service_areas": "this call offers its own study areas"})
            value = service_areas.normalise(data["service_areas"], field="service_areas", country_only=True)
            service_areas.check_response_areas(solicitation, value)
            response.service_areas = value
            changed.append("service_areas")
        if "service_areas" in data or "service_area_reach" in data:
            sent = data.get("service_area_reach", response.service_area_reach)
            response.service_area_reach = reach.clean(
                sent, response.service_areas, required=False, field="service_areas"
            )
            changed.append("service_area_reach")
        if require_reach:
            _require_reach_to_submit(response)
        if not access.is_directory_round(solicitation):
            _require_areas_to_submit(response)
        if changed:
            # Only what changed: a round's `imported_at` still says when the sheet was last read.
            response.save(update_fields=changed)
        return response

    def create_response(
        self,
        solicitation_id: int,
        llo_entity_id: str | int | None = None,
        data: dict | None = None,
        *,
        on_behalf: bool = False,
        require_reach: bool = False,
    ) -> SolicitationResponse:
        """Respond to a call, as the caller and the organisation they name.

        One response per (call, user): saving a draft again, or submitting one,
        edits it in place, and once it is submitted another is refused. Refused
        once the call stops accepting responses.

        `on_behalf=True` is for an owner or operator entering a firm's response
        (seeding, a paper submission): it has no respondent user, may name any
        organisation, and ignores the deadline. Such a response may be marked
        `synthetic` (invented, for a demonstration) -- only then, only on an
        unlisted call, and only here: the mark is never changed afterwards.

        `require_reach`: to submit, every place named must be rated for how easy
        it is to reach (`reach`). The respond page asks this; a draft never does.
        """
        data = dict(data or {})
        synthetic = bool(data.pop("synthetic", False))
        if synthetic and not on_behalf:
            raise ValidationError(
                {"synthetic": "Only the call's owner, entering a response for a firm, may mark it synthetic."}
            )
        solicitation = self.get_solicitation_by_id(solicitation_id)
        if solicitation is None:
            raise Solicitation.DoesNotExist(f"Solicitation {solicitation_id} not found")
        if synthetic:
            if solicitation.listed or access.is_directory_round(solicitation):
                raise ValidationError({"synthetic": "A synthetic response may be entered only on an unlisted call."})
        if on_behalf:
            access.require(
                access.can_manage(self.caller, solicitation),
                "Only the organisation that owns this call can enter a response on a firm's behalf.",
            )
        else:
            access.require(self.caller.is_authenticated, "Sign in to respond.")
            access.require(
                bool(solicitation.can_accept_responses),
                "This call is not accepting responses"
                + (" — its deadline has passed." if solicitation.deadline_passed else "."),
            )

        status = data.get("status") or "submitted"
        if status not in _RESPONDENT_STATUSES:
            raise ValidationError({"status": f"{status!r} must be one of {list(_RESPONDENT_STATUSES)}"})

        for attempt in range(2):
            try:
                with transaction.atomic():
                    response = None
                    if not on_behalf:
                        # Serialise this caller's submissions to the call: a first
                        # submit has no draft row to lock, and the one-draft
                        # constraint does not cover submitted rows.
                        Solicitation.objects.select_for_update().filter(pk=solicitation.pk).first()
                        self._refuse_second_response(solicitation)
                        response = self._find_draft(solicitation)
                    if response is None:
                        response = SolicitationResponse(
                            solicitation=solicitation, submitted_by=None if on_behalf else self.user, status="draft"
                        )
                    self._apply_respondent_fields(response, data, llo_entity_id, on_behalf=on_behalf)
                    if on_behalf:
                        if "ai_proposed_scores" in data:
                            response.ai_proposed_scores = data["ai_proposed_scores"] or {}
                        if data.get("org_id"):
                            response.org_id = str(data["org_id"])
                        if synthetic:
                            response.synthetic = True
                    if status == "submitted":
                        _require_areas_to_submit(response)
                        if require_reach:
                            _require_reach_to_submit(response)
                    response.status = status
                    if status == "submitted" or data.get("submission_date"):
                        response.submission_date = _parse_datetime(data.get("submission_date")) or timezone.now()
                    response.save()
                break
            except IntegrityError:
                # Another request made this person's draft between our look and
                # our insert (`uniq_draft_per_respondent`): look again, and save
                # into that draft instead.
                if on_behalf or attempt:
                    raise

        if status == "submitted" and not on_behalf:
            self._notify_submitted(response)
        return response

    def _find_draft(self, solicitation) -> SolicitationResponse | None:
        """The caller's draft on this call, locked for the save."""
        return (
            solicitation.responses.select_for_update()
            .filter(submitted_by_id=self.caller.user_pk, status="draft")
            .order_by("-pk")
            .first()
        )

    def _refuse_second_response(self, solicitation, *, exclude_pk=None) -> None:
        """One response per person per call: once theirs is submitted, no other."""
        sent = solicitation.responses.filter(submitted_by_id=self.caller.user_pk).exclude(status="draft")
        if exclude_pk is not None:
            sent = sent.exclude(pk=exclude_pk)
        if sent.exists():
            raise ValidationError(
                {"status": "You have already responded to this call; a call takes one response from each person."}
            )

    def update_response(self, response_id: int, data: dict) -> SolicitationResponse:
        """Merge `data` into a response.

        The respondent edits their own draft (answers, names, plans, and
        `status: submitted` to send it). An owner or operator moves a submitted
        response along (`under_review`, `rejected`) and may attach
        `ai_proposed_scores`. Awarding is `award_response`, never this.
        """
        response = self._response_or_missing(response_id)
        data = dict(data)
        if access.can_edit_response(self.caller, response):
            status = data.get("status", response.status)
            if status not in _RESPONDENT_STATUSES:
                raise ValidationError({"status": f"{status!r} must be one of {list(_RESPONDENT_STATUSES)}"})
            if status == "submitted":
                access.require(
                    bool(response.solicitation.can_accept_responses),
                    "This call is not accepting responses any more.",
                )
                self._refuse_second_response(response.solicitation, exclude_pk=response.pk)
            self._apply_respondent_fields(response, data, data.get("llo_entity_id"), on_behalf=False)
            if status == "submitted":
                _require_areas_to_submit(response)
            response.status = status
            if status == "submitted":
                response.submission_date = timezone.now()
            response.save()
            if status == "submitted":
                self._notify_submitted(response)
            return response

        access.require(
            access.can_manage(self.caller, response.solicitation) and response.status != "draft",
            "Only the respondent can change this response.",
        )
        if "status" in data and data["status"] != response.status:
            access.require(
                access.can_review(self.caller, response), "You cannot move your own organisation's response along."
            )
            if response.is_awarded:
                # Un-awarding would let a second award allocate the fund and
                # email the awardee again, with the first allocation still made.
                raise ValidationError({"status": "This response has been awarded; its status can no longer change."})
            if data["status"] not in _OWNER_RESPONSE_STATUSES:
                allowed = list(_OWNER_RESPONSE_STATUSES)
                raise ValidationError({"status": f"{data['status']!r} must be one of {allowed} (award separately)"})
            response.status = data["status"]
        if "ai_proposed_scores" in data:
            response.ai_proposed_scores = data["ai_proposed_scores"] or {}
        response.save()
        return response

    def _response_or_missing(self, response_id) -> SolicitationResponse:
        response = self.get_response_by_id(response_id)
        if response is None:
            raise SolicitationResponse.DoesNotExist(f"Response {response_id} not found")
        return response

    def _apply_respondent_fields(self, response, data: dict, llo_entity_key, *, on_behalf: bool) -> None:
        for name in _RESPONDENT_FIELDS:
            if name in data:
                value = data[name]
                if name == "responses":
                    value = value or {}
                elif name in ("selected_plan_ids", "selected_plan_names"):
                    value = list(value or [])
                elif name == "service_areas":
                    value = service_areas.normalise(value, field="service_areas", country_only=True)
                    service_areas.check_response_areas(response.solicitation, value)
                elif name == "service_area_reach":
                    value = reach.clean(value, response.service_areas, required=False, field="service_areas")
                else:
                    value = (value or "").strip()
                setattr(response, name, value)
        if "service_areas" in data and "service_area_reach" not in data:
            # New areas: keep only the ratings for places still asked about.
            response.service_area_reach = reach.clean(
                response.service_area_reach, response.service_areas, required=False, field="service_areas"
            )
        if self.user is not None and not on_behalf:
            response.submitted_by_email = response.submitted_by_email or (self.user.email or "")
            response.submitted_by_name = response.submitted_by_name or (
                getattr(self.user, "name", "") or self.user.username
            )

        # Whichever the caller names now -- a registered organisation or a typed
        # name -- replaces the other, so a draft switched from one to the other
        # never keeps the old organisation underneath the new name.
        sent_name = (data.get("llo_entity_name") or "").strip()
        sent_org_name = (data.get("org_name") or "").strip()
        org_key = data.get("llo_entity", llo_entity_key)
        if org_key in (None, "", "individual"):
            typed = sent_org_name or sent_name
            if typed:
                response.llo_entity = None
                response.llo_entity_name = sent_name or typed
            return
        org = access.resolve_org(org_key)
        if org is None:
            # A name nobody has registered: keep it as typed; the directory
            # import's exact matching can attach it later.
            response.llo_entity = None
            response.llo_entity_name = sent_name
            response.org_name = sent_org_name or str(org_key)
            return
        if not on_behalf:
            access.require(
                self.caller.is_member(org),
                f"You can respond only for an organisation you belong to, and you are not a member of {org.name}.",
            )
        response.llo_entity = org
        response.llo_entity_name = sent_name or org.name
        response.org_name = sent_org_name or org.name

    def award_response(
        self,
        response_id: int,
        reward_budget: int,
        org_id: str = "",
        award_stage: str = "verification",
        *,
        fund_id: int | None = None,
        allocate_fund: bool = True,
        demonstration: bool = False,
    ) -> SolicitationResponse:
        """Award a response: record the decision and tell the awardee.

        The check and the write happen under a row lock; the award email and
        the fund allocation follow once the transaction commits.
        `awardee_notified` is set only if the award email was handed to the
        mail path (labs email enabled and an address to send to). Allocates
        from `fund_id`, or the call's own fund when `allocate_fund`; a failed
        allocation is logged and never undoes the award. `program_id` on the
        allocation is the call's, and may be None.

        `demonstration=True` makes it a demonstration award (`access.can_demonstrate`):
        flagged on the response, no email to anyone, no fund allocated (a
        `fund_id` is refused).
        """
        response = self._response_or_missing(response_id)
        solicitation = response.solicitation
        if demonstration:
            if fund_id:
                raise ValidationError({"fund_id": "A demonstration award allocates no fund; leave fund_id out."})
            access.require(
                access.can_award(self.caller, response, demonstration=True),
                "A demonstration award needs a synthetic response (entered by the call's owner and marked "
                "synthetic when created) on an unlisted call, awarded by someone who manages the call.",
            )
        elif getattr(response, "synthetic", False):
            access.require(
                False,
                "This response is synthetic: it can only be given a demonstration award (demonstration=true).",
            )
        else:
            access.require(
                access.can_award(self.caller, response),
                "Only the organisation that owns this call (or platform support) can award it, "
                "and never a response from your own side.",
            )
        new_budget = _int_or_none(reward_budget)
        with transaction.atomic():
            # Check and write under a row lock, so two concurrent awards (a
            # double-click) cannot both pass the AlreadyAwarded check.
            response = SolicitationResponse.objects.select_for_update().get(pk=response.pk)
            response.solicitation = solicitation
            # The one re-award allowed is the staged upgrade: a verification contract
            # that went well becomes the full engagement (a new allocation for it).
            upgrading = response.is_awarded and response.award_stage == "verification" and award_stage == "full"
            if response.is_awarded and not upgrading:
                raise AlreadyAwarded(
                    "This response has already been awarded"
                    + (f" ({response.awarded_at:%d %b %Y})" if response.awarded_at else "")
                    + "; awarding it again would allocate the fund and email the awardee twice."
                )
            response.status = "awarded"
            # An upgrade keeps what it was not given (the upgrade form sends no
            # org id, and may send no budget).
            if new_budget is not None or not upgrading:
                response.reward_budget = new_budget
            response.org_id = str(org_id or response.org_id or "")
            response.award_stage = award_stage if award_stage in AWARD_STAGES else "verification"
            response.awarded_at = timezone.now()
            response.awardee_notified = False
            response.demonstration_award = bool(demonstration)
            response.save()
            if solicitation.status in ("active", "closed"):
                solicitation.status = "awarded"
                solicitation.save(update_fields=["status", "updated_at"])

            target_fund = fund_id or (solicitation.fund_id if allocate_fund else None)
            if upgrading and new_budget is None:
                target_fund = None  # no new budget, nothing new to allocate
            if demonstration:
                # No money and no mail for a demonstration: nobody real was selected.
                return response
            # Mail and money only once the award is committed: never a "you were
            # selected" email, or an allocation, for an award that rolled back.
            transaction.on_commit(lambda: self._after_award(response, solicitation, target_fund), robust=True)
        return response

    def _after_award(self, response, solicitation, target_fund) -> None:
        if self._notify_awarded(response):
            response.awardee_notified = True
            response.save(update_fields=["awardee_notified"])
        if target_fund:
            self._allocate(target_fund, solicitation, response)

    def _allocate(self, fund_id, solicitation, response) -> None:
        if not self.access_token:
            logger.warning("award of response %s: no Connect token, fund %s not allocated", response.pk, fund_id)
            return
        try:
            from connect_labs.funder_dashboard.data_access import FunderDashboardDataAccess

            FunderDashboardDataAccess(access_token=self.access_token).add_allocation(
                fund_id=fund_id,
                allocation={
                    "program_id": solicitation.program_id,
                    "program_name": solicitation.program_name,
                    "amount": response.reward_budget,
                    "type": "award",
                    "solicitation_id": solicitation.public_id,
                    "response_id": response.pk,
                    "org_id": response.org_id,
                    "org_name": response.display_name,
                    "notes": f"Award from {solicitation.title}",
                },
            )
        except Exception:
            logger.exception("Failed to allocate fund %s for awarded response %s", fund_id, response.pk)

    # =========================================================================
    # Reviews
    # =========================================================================

    def get_reviews_for_response(self, response_id: int) -> list[SolicitationReview]:
        """Reviews are the owner's working notes: only those who may review read them."""
        response = self.get_response_by_id(response_id)
        if response is None or not access.can_read_reviews(self.caller, response.solicitation):
            return []
        return list(response.reviews.select_related("reviewer", "based_on").order_by("review_date", "pk"))

    def get_review_by_id(self, review_id: int) -> SolicitationReview | None:
        review = by_public_id(
            SolicitationReview.objects.select_related("response", "response__solicitation", "reviewer"), review_id
        )
        if review is None or not access.can_read_reviews(self.caller, review.response.solicitation):
            return None
        return review

    def get_my_review(self, response_id: int, kind: str = REVIEW_HUMAN) -> SolicitationReview | None:
        response = self.get_response_by_id(response_id)
        if response is None or self.caller.user_pk is None:
            return None
        return response.reviews.filter(reviewer_id=self.caller.user_pk, kind=kind).first()

    def create_review(self, response_id: int, data: dict) -> SolicitationReview:
        """Score a response. One review of each kind per reviewer: a second call updates the first.

        `kind` is "human" unless the data says "ai": an AI pass run under a
        person's account is kept apart from that person's own review.
        """
        response = self._response_or_missing(response_id)
        demonstration = bool(data.get("demonstration"))
        access.require(
            access.can_review(self.caller, response, demonstration=demonstration),
            (
                (
                    "A demonstration review needs a synthetic response (entered by the call's owner and marked "
                    "synthetic when created) on an unlisted call, reviewed by someone who manages the call."
                )
                if demonstration
                else (
                    "Only the organisation that owns this call (or platform support) can review it, "
                    "and never a response from your own side."
                )
            ),
        )
        kind = REVIEW_AI if data.get("kind") == REVIEW_AI else REVIEW_HUMAN
        if (
            kind == REVIEW_HUMAN
            and data.get("stance") == "disagrees"
            and not access.is_directory_round(response.solicitation)
            and not any(str(data.get(name) or "").strip() for name in ("notes", "concerns"))
            and not data.get("claims")
        ):
            # Overriding the AI on an owned call is a decision someone will be asked about.
            raise ValidationError({"notes": "Say why you disagree with the review you started from."})
        review = response.reviews.filter(reviewer_id=self.caller.user_pk, kind=kind).first() if self.user else None
        # An AI pass on newer criteria keeps the earlier one as history rather
        # than writing over it; a re-run on the same criteria replaces it.
        incoming = str(
            (data.get("provenance") or {}).get("rubric_version") or response.solicitation.rubric_version or ""
        )
        if review is not None and kind == REVIEW_AI and review.rubric_version and review.rubric_version != incoming:
            review.superseded_at = timezone.now()
            review.save(update_fields=["superseded_at"])
            review = None
        if review is None:
            review = SolicitationReview(response=response, reviewer=self.user, kind=kind)
        self._apply_review_fields(review, dict(data), response)
        review.demonstration = demonstration
        review.save()
        if response.status == "submitted":
            response.status = "under_review"
            response.save(update_fields=["status", "imported_at"])
        return review

    def update_review(self, review_id: int, data: dict) -> SolicitationReview:
        review = self.get_review_by_id(review_id)
        if review is None:
            raise SolicitationReview.DoesNotExist(f"Review {review_id} not found")
        access.require(
            access.can_review(self.caller, review.response, demonstration=review.demonstration)
            and (review.reviewer_id == self.caller.user_pk or self.caller.is_operator),
            "Only the reviewer (or platform support) can change this review.",
        )
        self._apply_review_fields(review, dict(data), review.response)
        review.save()
        return review

    def delete_review(self, review_id: int) -> int:
        """Delete a review; returns the response it was on. Only its reviewer, or platform support.

        Reviews built on it (agreeing with it, adding to it) keep their own
        content and lose the link: `based_on` is SET_NULL.
        """
        review = self.get_review_by_id(review_id)
        if review is None:
            raise SolicitationReview.DoesNotExist(f"Review {review_id} not found")
        access.require(
            access.can_review(self.caller, review.response, demonstration=review.demonstration)
            and (review.reviewer_id == self.caller.user_pk or self.caller.is_operator),
            "Only the reviewer (or platform support) can delete this review.",
        )
        response_id = review.response_id
        review.delete()
        return response_id

    def get_round_versions(self, slug: str) -> tuple[Solicitation, list[RubricVersion]]:
        """A round and every version of its criteria, oldest first. Owner only."""
        round_ = self._readable_round(slug)
        return round_, list(round_.rubric_versions.all())

    def archive_round_version(
        self, slug: str, version: str, reviews: list, criteria: list | None = None, basis: str = ""
    ) -> dict:
        """Put an earlier criteria version, and the AI reviews scored on it, back into the round's history.

        For history kept outside labs (a round whose criteria were replaced
        before labs kept versions). `criteria` is needed the first time a
        version is archived. Each review is {response_id, criteria_scores,
        outcome, claims, flags, ask_next, notes, provenance, review_date}; it is
        stored as a superseded AI review, scored on that version's weights, and
        replaces one already archived for the same response and version.
        """
        round_ = self._readable_round(slug, write=True)
        if version == round_.rubric_version:
            raise ValidationError(
                {"version": f"{version} is the round's current criteria; archive earlier ones only."}
            )
        record = round_.rubric_versions.filter(version=version).first()
        if record is None:
            if not criteria:
                raise ValidationError({"criteria": f"{version} is not in the round's history yet: send its criteria."})
            record = RubricVersion.objects.create(
                solicitation=round_,
                version=version,
                criteria=_clean_criteria(criteria),
                basis=basis or "",
                created_by=self.user,
            )
        written = 0
        responses = {r.pk: r for r in round_.responses.all()}
        for raw in reviews or []:
            response = responses.get(_int_or_none(raw.get("response_id")))
            if response is None:
                raise ValidationError({"reviews": f"Response {raw.get('response_id')} is not in {slug}."})
            SolicitationReview.all_versions.filter(
                response=response,
                kind=REVIEW_AI,
                reviewer=self.user,
                superseded_at__isnull=False,
                provenance__rubric_version=version,
            ).delete()
            review = SolicitationReview(response=response, reviewer=self.user, kind=REVIEW_AI)
            data = {k: raw[k] for k in raw if k not in ("response_id", "kind", "based_on", "stance")}
            data["provenance"] = {**(raw.get("provenance") or {}), "rubric_version": version}
            self._apply_review_fields(review, data, response, criteria=record.criteria)
            review.superseded_at = timezone.now()
            review.save()
            written += 1
        return {"version": version, "reviews": written}

    def delete_round_version(self, slug: str, version: str) -> dict:
        """Delete an earlier criteria version and every review scored on it. Never the current one."""
        round_ = self._readable_round(slug, write=True)
        if version == round_.rubric_version:
            raise ValidationError({"version": f"{version} is the round's current criteria and cannot be deleted."})
        record = round_.rubric_versions.filter(version=version).first()
        reviews = SolicitationReview.all_versions.filter(
            response__solicitation=round_, provenance__rubric_version=version
        )
        if record is None and not reviews.exists():
            raise RubricVersion.DoesNotExist(f"{slug} has no criteria version {version}.")
        by_people = reviews.exclude(kind=REVIEW_AI).count()
        count = reviews.count()
        reviews.delete()
        if record is not None:
            record.delete()
        return {"version": version, "reviews_deleted": count, "by_people": by_people}

    def _readable_round(self, slug: str, write: bool = False) -> Solicitation:
        """A directory round, or (to read) an owned call the caller manages, by slug.

        An owned call reads through the same review tools as a round, but only by
        its managers (`access.can_open_review`); to anyone else it is missing, never
        "forbidden", so its existence is not given away. Writing criteria versions
        stays a directory round's: an owned call's criteria are set on the call.
        """
        round_ = Solicitation.objects.select_related("owner_org").filter(slug=slug).first()
        if round_ is not None and not access.is_directory_round(round_):
            if write or not access.can_open_review(self.caller, round_):
                round_ = None
            else:
                return round_
        if round_ is None:
            raise Solicitation.DoesNotExist(f"No marketplace round with slug {slug!r}")
        allowed = access.can_set_round_criteria if write else access.can_read_round_responses
        access.require(allowed(self.caller, round_), "Only members of the organisation that ran this round.")
        return round_

    def _apply_review_fields(self, review, data: dict, response, criteria: list | None = None) -> None:
        for name in ("recommendation", "notes", "tags", "strengths", "concerns", "ask_next"):
            if name in data:
                setattr(review, name, data[name] or "")
        for name, choices in (("outcome", OUTCOMES), ("stance", STANCES)):
            if name in data:
                value = data[name] or ""
                if value and value not in dict(choices):
                    raise ValidationError({name: f"{value!r} must be one of {list(dict(choices))}"})
                setattr(review, name, value)
        if "criteria_scores" in data:
            review.criteria_scores = data["criteria_scores"] or {}
        if "criteria_notes" in data:
            review.criteria_notes = data["criteria_notes"] or {}
        if "flags" in data:
            flags = data["flags"] or []
            written = [
                str(f).strip() for f in (flags.split(",") if isinstance(flags, str) else flags) if str(f).strip()
            ]
            unknown = [f for f in written if vocabulary.flag_key(f) is None]
            if unknown:
                raise ValidationError(
                    {"flags": f"{unknown} are not flags. Use one of: {', '.join(vocabulary.FLAGS)}."}
                )
            review.flags = list(dict.fromkeys(vocabulary.flag_key(f) for f in written))
        if "provenance" in data:
            review.provenance = data["provenance"] or {}
        if "claims" in data:
            from connect_labs.solicitations import evidence, past_calls

            solicitation = response.solicitation
            questions = (
                past_calls.form_questions(solicitation)
                if access.is_directory_round(solicitation)
                else solicitation.questions or []
            )
            review.claims = evidence.resolve(
                data["claims"],
                evidence.answers_of(response, questions),
                [c.get("id") for c in (criteria if criteria is not None else solicitation.evaluation_criteria) or []],
            )
            # The claims are the review's statements; the flat fields repeat them.
            if review.claims:
                for name, value in evidence.flatten(review.claims).items():
                    setattr(review, name, value)
        if "based_on" in data:
            # Only a review of the same response, and never itself.
            source = _int_or_none(data["based_on"])
            if source is None:
                review.based_on = None
            else:
                review.based_on = response.reviews.exclude(pk=review.pk).filter(pk=source).first()
                if review.based_on is None:
                    raise ValidationError({"based_on": f"Review {source} is not a review of this response."})
        if "review_date" in data:
            review.review_date = _parse_datetime(data["review_date"]) or timezone.now()
        if data.get("reviewer_username"):
            review.reviewer_name = str(data["reviewer_username"])[:200]
        elif not review.reviewer_name and self.user is not None:
            review.reviewer_name = self.user.username
        # Scores mean something only against the criteria they were given on,
        # and a round's criteria are replaced in place: stamp the version unless
        # the caller named one (an AI pass records its own).
        version = response.solicitation.rubric_version
        if "criteria_scores" in data and version and not (data.get("provenance") or {}).get("rubric_version"):
            review.provenance = {**(review.provenance or {}), "rubric_version": version}
        computed = weighted_score(
            review.criteria_scores, criteria if criteria is not None else response.solicitation.evaluation_criteria
        )
        if computed is not None:
            review.score = computed
        elif "score" in data:
            review.score = _int_or_none(data["score"])

    # =========================================================================
    # Email
    # =========================================================================

    def _notify_submitted(self, response) -> None:
        solicitation = response.solicitation
        self._send(
            f"We received your response to {solicitation.title}",
            (
                f"Thank you for responding to {solicitation.title}"
                + (f" from {solicitation.owner_name}" if solicitation.owner_name else "")
                + ".\n\nYour response has been submitted. The organisation reviews the responses "
                "and will contact you about the outcome."
            ),
            # The signed-in account only: the address typed on the form is a
            # contact for the owner, and could be anyone's.
            [response.submitted_by.email if response.submitted_by_id else ""],
            about=solicitation,
            org=response.llo_entity,
        )
        self._send(
            f"New response to {solicitation.title}",
            f"{response.display_name or 'An organisation'} has responded to {solicitation.title}.",
            [solicitation.contact_email],
            about=solicitation,
            org=solicitation.owner_org,
        )

    def _notify_awarded(self, response) -> bool:
        solicitation = response.solicitation
        amount = ""
        if response.reward_budget:
            amount = f" The award is {response.reward_budget:,}" + (
                f" {solicitation.currency}." if solicitation.currency else "."
            )
        return self._send(
            f"Your response to {solicitation.title} has been selected",
            (
                f"{solicitation.owner_name or 'The organisation'} has selected your response to "
                f"{solicitation.title}.{amount}\n\nThey will contact you about next steps."
                + (f" Questions: {solicitation.contact_email}" if solicitation.contact_email else "")
            ),
            [response.account_email],
            about=solicitation,
            org=response.llo_entity,
        )

    @staticmethod
    def _send(subject: str, message: str, recipients, *, about=None, org=None) -> bool:
        """True when the mail was queued. Recorded against the call either way
        (`communications`), so a call's correspondence is whole and each row
        reaches its final delivery state."""
        recipients = [r for r in (recipients or []) if r and "@" in r]
        if not recipients:
            return False
        try:
            from connect_labs.communications.service import send_automatic

            return send_automatic(
                "solicitations.notice", about=about, to=recipients, subject=subject, body=message, org=org
            )
        except Exception:
            logger.exception("Could not send solicitation email %r", subject)
            return False
