"""
Forms for solicitations.

These forms produce plain dicts (to_data_dict() / get_responses_dict()) for
SolicitationsDataAccess, which owns validation against the store and who may
do what.
"""

import json

from django import forms

from connect_labs.solicitations import service_areas, vocabulary
from connect_labs.solicitations.local_models import OUTCOMES, STANCES
from connect_labs.solicitations.validation import SOLICITATION_TYPE_CHOICES, STATUS_CHOICES

# =========================================================================
# Shared widget classes
# =========================================================================

_INPUT_CLASSES = "base-input"
# base-input hard-codes h-10 — force auto height so textareas honor their rows.
_TEXTAREA_CLASSES = "base-input !h-auto min-h-28 py-2 resize-y"
_SELECT_CLASSES = "base-dropdown"

# =========================================================================
# Choice Constants
# =========================================================================

# SOLICITATION_TYPE_CHOICES and STATUS_CHOICES are the canonical source in
# solicitations.validation; imported above so the form's ChoiceFields and the
# validator stay in lockstep.

AREA_MODE_CHOICES = [
    (service_areas.AREA_MODE_ANY, "Anywhere: respondents say where they would work"),
    (service_areas.AREA_MODE_WITHIN, "Only inside areas I choose"),
]


def _json_list(raw) -> list:
    """A JSON list from a hidden input, or [] for anything else."""
    try:
        value = json.loads(raw) if raw else []
    except (json.JSONDecodeError, TypeError):
        return []
    return value if isinstance(value, list) else []


# The respond form's "an organisation not listed here" choice.
NEW_ORG = "__new__"

RECOMMENDATION_CHOICES = [
    ("under_review", "Under Review"),
    ("approved", "Approved"),
    ("rejected", "Rejected"),
    ("needs_revision", "Needs Revision"),
]


# =========================================================================
# SolicitationForm
# =========================================================================


class SolicitationForm(forms.Form):
    """
    Form for creating/editing a solicitation.

    Produces a dict via to_data_dict() suitable for passing to
    SolicitationsDataAccess.create_solicitation / update_solicitation.
    """

    title = forms.CharField(
        max_length=255,
        required=True,
        label="Solicitation Title",
        widget=forms.TextInput(attrs={"placeholder": "Enter solicitation title...", "class": _INPUT_CLASSES}),
    )

    description = forms.CharField(
        required=True,
        label="Description",
        widget=forms.Textarea(
            attrs={
                "rows": 6,
                "placeholder": "Describe the solicitation, its objectives, and requirements...",
                "class": f"{_TEXTAREA_CLASSES} h-auto min-h-40",
            }
        ),
    )

    scope_of_work = forms.CharField(
        required=False,
        label="Scope of Work",
        widget=forms.Textarea(
            attrs={
                "rows": 4,
                "placeholder": "Define the scope of work...",
                "class": f"{_TEXTAREA_CLASSES} h-auto min-h-28",
            }
        ),
    )

    solicitation_type = forms.ChoiceField(
        choices=SOLICITATION_TYPE_CHOICES,
        required=True,
        label="Type",
        widget=forms.Select(attrs={"class": _SELECT_CLASSES}),
    )

    status = forms.ChoiceField(
        choices=STATUS_CHOICES,
        required=True,
        label="Status",
        widget=forms.Select(attrs={"class": _SELECT_CLASSES}),
    )

    is_public = forms.BooleanField(
        required=False,
        initial=True,
        label="Publicly Listed",
        help_text="Make this solicitation visible in public listings",
    )

    application_deadline = forms.DateField(
        required=False,
        label="Application Deadline",
        widget=forms.DateInput(attrs={"type": "date", "class": _INPUT_CLASSES}),
    )

    expected_start_date = forms.DateField(
        required=False,
        label="Expected Start Date",
        widget=forms.DateInput(attrs={"type": "date", "class": _INPUT_CLASSES}),
    )

    expected_end_date = forms.DateField(
        required=False,
        label="Expected End Date",
        widget=forms.DateInput(attrs={"type": "date", "class": _INPUT_CLASSES}),
    )

    estimated_scale = forms.CharField(
        required=False,
        label="Estimated Scale",
        widget=forms.TextInput(attrs={"placeholder": "e.g. 1000 beneficiaries", "class": _INPUT_CLASSES}),
    )

    contact_email = forms.EmailField(
        required=False,
        label="Contact Email",
        widget=forms.EmailInput(attrs={"placeholder": "contact@example.com", "class": _INPUT_CLASSES}),
    )

    questions_json = forms.CharField(
        required=False,
        widget=forms.HiddenInput(),
    )

    evaluation_criteria_json = forms.CharField(
        required=False,
        widget=forms.HiddenInput(),
    )

    plans_json = forms.CharField(
        required=False,
        widget=forms.HiddenInput(),
    )

    source_program_id = forms.IntegerField(
        required=False,
        widget=forms.HiddenInput(),
    )

    source_group_id = forms.IntegerField(
        required=False,
        widget=forms.HiddenInput(),
    )

    source_plan_ids_json = forms.CharField(
        required=False,
        widget=forms.HiddenInput(),
    )

    # Where the work happens, on a call that has no micro-plan attached: anywhere
    # (respondents pick any areas), or only inside the areas picked on the map.
    area_mode = forms.ChoiceField(
        choices=AREA_MODE_CHOICES,
        required=False,
        label="Where the work happens",
        widget=forms.RadioSelect(),
    )

    # Descriptors from the map (static/labs/area_picker.js); data_access resolves them.
    service_area_limits = forms.CharField(
        required=False,
        widget=forms.HiddenInput(),
    )

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("area_mode") == service_areas.AREA_MODE_WITHIN and not _json_list(
            cleaned.get("service_area_limits")
        ):
            self.add_error(
                "service_area_limits", "Pick at least one area the work must be inside, or choose Anywhere."
            )
        return cleaned

    def to_data_dict(self) -> dict:
        """Convert cleaned form data to a dict for the data access layer.

        Edits MERGE (data_access), so only what this POST actually carried is
        returned: a field absent from the submission is left out rather than
        sent as empty, and an empty ``questions_json`` /
        ``evaluation_criteria_json`` (the editor's script never ran) is "not
        sent", never "no questions". ``is_public`` is a checkbox, whose absence
        means unchecked, so it is always sent. Dates are ISO strings or None;
        plans and source refs appear only when given.
        """
        data = self.cleaned_data.copy()
        sent = set(self.data.keys()) if self.is_bound else set(data)

        for date_field in ("application_deadline", "expected_start_date", "expected_end_date"):
            value = data.get(date_field)
            data[date_field] = value.isoformat() if value else None

        for raw_key, key in (("questions_json", "questions"), ("evaluation_criteria_json", "evaluation_criteria")):
            raw = data.pop(raw_key, "")
            if raw:
                try:
                    data[key] = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    pass

        # Plans snapshot + origin refs (create-from-microplan): only when present.
        raw_plans = data.pop("plans_json", "")
        source_program_id = data.pop("source_program_id", None)
        source_group_id = data.pop("source_group_id", None)
        raw_source_plan_ids = data.pop("source_plan_ids_json", "")

        if raw_plans:
            try:
                parsed_plans = json.loads(raw_plans)
            except (json.JSONDecodeError, TypeError):
                parsed_plans = []
            if parsed_plans:
                data["plans"] = parsed_plans
        if source_program_id is not None:
            data["source_program_id"] = source_program_id
        if source_group_id is not None:
            data["source_group_id"] = source_group_id
        if raw_source_plan_ids:
            try:
                parsed_ids = json.loads(raw_source_plan_ids)
            except (json.JSONDecodeError, TypeError):
                parsed_ids = []
            if parsed_ids:
                data["source_plan_ids"] = parsed_ids

        # Where the work happens: sent only when the form showed the choice (a
        # call with a micro-plan attached never does).
        area_mode = data.pop("area_mode", "")
        raw_limits = data.pop("service_area_limits", "")

        plain_fields = {name for name in self.fields if not name.endswith("_json") and not name.startswith("source_")}
        for name in plain_fields - {"is_public"}:
            if name not in sent:
                data.pop(name, None)

        if area_mode == service_areas.AREA_MODE_ANY:
            data["service_area_limits"] = []
        elif area_mode == service_areas.AREA_MODE_WITHIN:
            data["service_area_limits"] = _json_list(raw_limits)
        return data


# =========================================================================
# SolicitationResponseForm
# =========================================================================


class SolicitationResponseForm(forms.Form):
    """
    Dynamic form built from solicitation questions.

    Constructor takes a ``questions`` list (from the solicitation record)
    and dynamically creates form fields based on each question's type.
    """

    def __init__(self, questions=None, plans=None, *args, org_choices=None, pick_areas=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.questions = questions or []
        self.plans = plans or []

        # Who is applying: an organisation the respondent belongs to, or a new
        # one named here. The owner reviews and awards an organisation, not the
        # account that happened to fill in the form.
        self.org_choices = list(org_choices or [])
        self.fields["org"] = forms.ChoiceField(
            label="Responding as",
            required=False,
            choices=[*self.org_choices, (NEW_ORG, "An organisation not listed here")],
            initial=self.org_choices[0][0] if self.org_choices else NEW_ORG,
            widget=forms.Select(attrs={"class": _SELECT_CLASSES}),
        )
        self.fields["new_org_name"] = forms.CharField(
            label="Organisation name",
            required=False,
            max_length=300,
            widget=forms.TextInput(attrs={"class": _INPUT_CLASSES, "placeholder": "e.g. Sahel Field Research"}),
        )
        self.fields["new_org_email"] = forms.EmailField(
            label="Organisation contact email",
            required=False,
            widget=forms.EmailInput(attrs={"class": _INPUT_CLASSES, "placeholder": "contact@yourorganisation.org"}),
        )

        if self.plans:
            self.fields["select_plans"] = forms.MultipleChoiceField(
                label="Which areas can you cover?",
                required=False,
                choices=[(str(p["plan_id"]), p["name"]) for p in self.plans],
                widget=forms.CheckboxSelectMultiple(),
            )
        elif pick_areas:
            # Where they would work, as admin areas picked on the map
            # (static/labs/area_picker.js); data_access resolves and checks them.
            self.fields["service_areas"] = forms.CharField(required=False, widget=forms.HiddenInput())

        for question in self.questions:
            q_id = question.get("id", "")
            q_text = question.get("text", "")
            q_type = question.get("type", "text")
            q_required = question.get("required", False)
            q_options = question.get("options", [])

            field_name = f"question_{q_id}"

            if q_type == "textarea":
                field = forms.CharField(
                    label=q_text,
                    required=q_required,
                    widget=forms.Textarea(attrs={"rows": 10, "class": _TEXTAREA_CLASSES}),
                )
            elif q_type == "number":
                field = forms.IntegerField(
                    label=q_text,
                    required=q_required,
                    widget=forms.NumberInput(attrs={"class": _INPUT_CLASSES}),
                )
            elif q_type == "multiple_choice":
                choices = [(opt, opt) for opt in q_options]
                # A short list reads best as radio buttons, the way a Google
                # Form shows it; "display" says which a question wants.
                widget = (
                    forms.RadioSelect()
                    # A grid row is always radios: the table draws one per cell.
                    if question.get("display") == "radio" or question.get("grid")
                    else forms.Select(attrs={"class": _SELECT_CLASSES})
                )
                field = forms.ChoiceField(label=q_text, required=q_required, choices=choices, widget=widget)
            elif q_type == "checkboxes":
                field = forms.MultipleChoiceField(
                    label=q_text,
                    required=q_required,
                    choices=[(opt, opt) for opt in q_options],
                    widget=forms.CheckboxSelectMultiple(),
                )
            else:
                # Default: text / short_text / unknown types — use textarea
                # for substantive answers (single-line inputs truncate responses).
                # rows=10 so even a long (8+ line) drafted answer is fully visible
                # without clipping mid-word at the bottom edge.
                field = forms.CharField(
                    label=q_text,
                    required=q_required,
                    widget=forms.Textarea(attrs={"rows": 10, "class": _TEXTAREA_CLASSES}),
                )

            self.fields[field_name] = field

    def clean(self):
        cleaned = super().clean()
        # A one-per-column grid is a ranking: no two rows may share a column.
        # The form's script stops it in the browser; this stops a crafted post.
        taken: dict[tuple[str, str], str] = {}
        for question in self.questions:
            grid = question.get("grid") or {}
            if not grid.get("one_per_column"):
                continue
            field_name = f"question_{question.get('id', '')}"
            value = cleaned.get(field_name)
            if not value:
                continue
            key = (grid.get("id", ""), value)
            if key in taken:
                self.add_error(
                    field_name,
                    f"“{value}” is already picked for {taken[key]}; each choice can go to one row only.",
                )
            else:
                taken[key] = grid.get("row", "") or "another row"
        return cleaned

    def check_rankings_complete(self) -> None:
        """A required ranking (grid.required) must use every column -- on SUBMIT.

        A draft may leave a ranking half done, so the view calls this only when
        the response is submitted, beside its other submit-only checks.
        """
        cleaned = getattr(self, "cleaned_data", {}) or {}
        picked: dict[str, set] = {}
        rankings: dict[str, tuple[str, dict]] = {}
        for question in self.questions:
            grid = question.get("grid") or {}
            if not (grid.get("one_per_column") and grid.get("required")):
                continue
            grid_id = grid.get("id", "")
            field_name = f"question_{question.get('id', '')}"
            rankings.setdefault(grid_id, (field_name, grid))
            if cleaned.get(field_name):
                picked.setdefault(grid_id, set()).add(cleaned[field_name])
        for grid_id, (first_field, grid) in rankings.items():
            missing = [c for c in grid.get("columns") or [] if c not in picked.get(grid_id, set())]
            if missing:
                self.add_error(first_field, f"Pick a row for each of: {', '.join(missing)}.")

    def responding_org(self) -> tuple[str | None, str, str]:
        """(org slug or None, new organisation name, its contact email) from the cleaned form.

        Naming one is required to SUBMIT, not to save a draft; the view checks.
        """
        choice = self.cleaned_data.get("org") or NEW_ORG
        if choice != NEW_ORG:
            return choice, "", ""
        return (
            None,
            (self.cleaned_data.get("new_org_name") or "").strip(),
            self.cleaned_data.get("new_org_email") or "",
        )

    def get_responses_dict(self) -> dict:
        """Return a ``{question_id: answer}`` dict from the cleaned data."""
        responses = {}
        for question in self.questions:
            q_id = question.get("id", "")
            field_name = f"question_{q_id}"
            if field_name in self.cleaned_data:
                value = self.cleaned_data[field_name]
                # Include the value even if empty (it was explicitly submitted)
                responses[q_id] = value
        return responses

    def get_selected_plans(self, solicitation_plans) -> tuple:
        """Return (selected_plan_ids: list[int], selected_plan_names: list[str]).

        Resolves the posted plan ids against the solicitation's snapshot so the
        stored names are authoritative (not client-supplied)."""
        raw = self.cleaned_data.get("select_plans", []) if hasattr(self, "cleaned_data") else []
        chosen = {int(x) for x in raw}
        ids, names = [], []
        for p in solicitation_plans:
            if p["plan_id"] in chosen:
                ids.append(p["plan_id"])
                names.append(p["name"])
        return ids, names


# =========================================================================
# ReviewForm
# =========================================================================


class ReviewForm(forms.Form):
    """
    Form for reviewing a solicitation response.

    Accepts an optional ``evaluation_criteria`` list to dynamically add
    per-criterion score fields (1-10) alongside the overall review fields.
    """

    score = forms.IntegerField(
        label="Score (1-100)",
        min_value=1,
        max_value=100,
        required=True,
        widget=forms.NumberInput(attrs={"class": _INPUT_CLASSES, "placeholder": "1-100"}),
    )

    recommendation = forms.ChoiceField(
        label="Recommendation",
        choices=RECOMMENDATION_CHOICES,
        required=True,
        widget=forms.Select(attrs={"class": _SELECT_CLASSES}),
    )

    notes = forms.CharField(
        label="Review Notes",
        required=False,
        widget=forms.Textarea(attrs={"rows": 4, "class": _TEXTAREA_CLASSES}),
    )

    tags = forms.CharField(
        label="Tags",
        required=False,
        help_text="Comma-separated tags",
        widget=forms.TextInput(attrs={"class": _INPUT_CLASSES, "placeholder": "e.g. quality, scalable"}),
    )

    reward_budget = forms.IntegerField(
        label="Award Budget",
        required=False,
        help_text="Budget to award this grantee",
        widget=forms.NumberInput(attrs={"placeholder": "e.g. 500000", "class": _INPUT_CLASSES}),
    )

    def __init__(self, evaluation_criteria=None, *args, for_round=False, with_basis=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.evaluation_criteria = evaluation_criteria or []
        self.for_round = for_round
        self.with_basis = with_basis
        for criterion in self.evaluation_criteria:
            field_name = f"criteria_score_{criterion['id']}"
            self.fields[field_name] = forms.IntegerField(
                label=criterion["name"],
                min_value=1,
                max_value=10,
                required=False,
                widget=forms.NumberInput(attrs={"class": _INPUT_CLASSES, "placeholder": "1-10"}),
            )
        if for_round:
            self._round_fields()
        elif with_basis:
            self._basis_fields()

    def _round_fields(self):
        """A marketplace round is decided outside labs: an outcome, not a recommendation or an award.

        The score is the weighted criteria when there are criteria, so it is
        asked for only when there are none.
        """
        del self.fields["recommendation"]
        del self.fields["reward_budget"]
        if self.evaluation_criteria:
            del self.fields["score"]
        else:
            self.fields["score"].required = False
        self.fields["outcome"] = forms.ChoiceField(
            label="Outcome",
            choices=[("", "Choose…"), *OUTCOMES],
            required=True,
            widget=forms.Select(attrs={"class": _SELECT_CLASSES}),
        )
        self.fields["ask_next"] = forms.CharField(
            label="Ask them",
            help_text="What to ask before deciding",
            required=False,
            widget=forms.Textarea(attrs={"rows": 3, "class": _TEXTAREA_CLASSES}),
        )
        # The review's statements -- reasons per criterion, strengths, concerns --
        # each with the passages it cites, edited beside the response by
        # static/solicitations/review_evidence.js.
        self.fields["claims_json"] = forms.CharField(required=False, widget=forms.HiddenInput())
        self.fields["flags"] = forms.MultipleChoiceField(
            label="Flags",
            required=False,
            help_text="Things to check before relying on this response. A flag costs no points by itself.",
            choices=[(key, meaning["label"]) for key, meaning in vocabulary.FLAGS.items()],
            widget=forms.CheckboxSelectMultiple,
        )
        self.fields["based_on"] = forms.IntegerField(required=False, widget=forms.HiddenInput())
        self.fields["stance"] = forms.ChoiceField(
            label="Compared with the review you started from",
            choices=[("", "—"), *STANCES],
            required=False,
            widget=forms.Select(attrs={"class": _SELECT_CLASSES}),
        )

    def _basis_fields(self):
        """An owned call's review may start from another (usually the AI's): agree with it, or override it.

        The review stays blind and keeps its recommendation; it also records the
        outcome the Review tab counts, which review it started from, and the stance.
        """
        self.fields["outcome"] = forms.ChoiceField(
            label="Outcome",
            choices=[("", "Choose…"), *OUTCOMES],
            required=False,
            widget=forms.Select(attrs={"class": _SELECT_CLASSES}),
        )
        self.fields["based_on"] = forms.IntegerField(required=False, widget=forms.HiddenInput())
        self.fields["stance"] = forms.ChoiceField(
            label="Compared with the review you started from",
            choices=[("", "—"), ("agrees", "Agrees"), ("disagrees", "Overrides it"), ("amended", "Amended it")],
            required=False,
            widget=forms.Select(attrs={"class": _SELECT_CLASSES}),
        )
        self.fields["notes"].label = "Review notes (your reason, when you override)"

    def clean(self):
        cleaned = super().clean()
        if (self.for_round or self.with_basis) and cleaned.get("stance") == "disagrees" and cleaned.get("based_on"):
            reasons = [str(cleaned.get("notes") or "").strip()]
            if self.for_round:
                reasons += [str(c.get("text") or "") for c in cleaned.get("claims_json") or []]
            if not any(r.strip() for r in reasons):
                self.add_error(
                    "notes", "Say why you disagree with the review you started from: it is kept with your review."
                )
        return cleaned

    def clean_claims_json(self):
        raw = self.cleaned_data.get("claims_json") or "[]"
        try:
            claims = json.loads(raw)
        except ValueError as e:
            raise forms.ValidationError("The review's statements could not be read.") from e
        if not isinstance(claims, list):
            raise forms.ValidationError("The review's statements could not be read.")
        # A statement left empty is one the reviewer started and abandoned.
        return [c for c in claims if isinstance(c, dict) and str(c.get("text") or "").strip()]

    def get_criteria_scores(self) -> dict:
        """Return a ``{criterion_id: score}`` dict from the cleaned criteria fields."""
        scores = {}
        for criterion in self.evaluation_criteria:
            field_name = f"criteria_score_{criterion['id']}"
            if field_name in self.cleaned_data and self.cleaned_data[field_name] is not None:
                scores[criterion["id"]] = self.cleaned_data[field_name]
        return scores
