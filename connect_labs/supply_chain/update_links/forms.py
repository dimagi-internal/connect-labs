"""Forms for update links: the one a programme member issues a link with, and
the small ones behind the link itself.

**The public forms offer only what the link covers.** Every picker is a
`ModelChoiceField` over the link's own scope (`service.scope_for`), so a row
outside it is not merely hidden -- a POST naming its id fails validation as
"not one of the available choices". `service.submit` then checks again, because
a queryset is one refactor away from being widened.

**Units are "packs or single units", never typed.** The unit comes off the
product's own ladder (`service._unit`). A supplier typing "ctn" where the
ledger says "carton" would split one balance into two that never add up.
"""

from decimal import Decimal

from crispy_forms.helper import FormHelper
from crispy_forms.layout import Column, Layout, Row
from django import forms
from django.core.validators import FileExtensionValidator, URLValidator
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from connect_labs.labs.models import LabsOrg
from connect_labs.supply_chain.forms import DATE, INPUT, SEARCHABLE, SELECT
from connect_labs.supply_chain.models import AwardApproval, Consignment, Contract, Item, Payment, Shipment, SupplyPoint
from connect_labs.supply_chain.update_links.models import COVERAGE_LISTED, COVERAGE_ORGANISATION
from connect_labs.supply_chain.update_links.operations import DEFAULT_EXPIRY_DAYS, MAX_EXPIRY_DAYS
from connect_labs.supply_chain.update_links.service import CONFIRMABLE, SUPPLIER_SHIPMENT_STATUSES
from connect_labs.supply_chain.values import abbreviate_product, day_text, money_digits, quantity_digits, unit_noun

__all__ = [
    "UpdateLinkIssueForm",
    "ConfirmOrderForm",
    "ConfirmPaymentForm",
    "RecordShipmentForm",
    "UpdateShipmentForm",
    "RecordReceiptForm",
    "ReceiveStockForm",
    "RecordStockCountForm",
    "RecordReleaseForm",
    "RecordAnswerForm",
    "ConfirmHandoutForm",
    "ConfirmReceivedForm",
    "ConfirmBagForm",
    "PUBLIC_FORMS",
]

QUANTITY_INPUT = {**INPUT, "step": "any", "inputmode": "decimal", "min": "0"}

UNIT_BASIS = [
    ("pack", _("Packs (cartons, boxes)")),
    ("base", _("Single units")),
]

# Dates that are almost always today, so the field starts there.
TODAY_FIELDS = {"received_on", "counted_on", "occurred_on", "dispatched_on", "confirmed_on", "handed_out_on"}


def _tidy(helper_owner, *rows):
    helper = FormHelper(helper_owner)
    helper.form_tag = False
    helper.disable_csrf = True
    helper.layout = Layout(*rows)
    return helper


def _pair(a, b):
    return Row(Column(a), Column(b), css_class="grid md:grid-cols-2 gap-x-6")


def _triple(a, b, c):
    return Row(Column(a), Column(b), Column(c), css_class="grid md:grid-cols-3 gap-x-6")


# ---- issuing a link (a programme member's screen) ---------------------------


class _ContractChoices(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        what = abbreviate_product(obj.item.name if obj.item_id else obj.commodity.name)
        return f"{obj.reference or f'Order {obj.pk}'} — {obj.supplier.name}, {what} ({obj.status.replace('_', ' ')})"


class _ApprovalChoices(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        what = abbreviate_product(obj.award.quote.item.name if obj.award.quote.item_id else obj.award.commodity.name)
        return f"{obj.approver_org.name} ({obj.role}) — the award to {obj.award.supplier.name}, {what}"


class _PointChoices(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.name} ({obj.kind.replace('_', ' ')})"


class UpdateLinkIssueForm(forms.Form):
    org = forms.ModelChoiceField(
        label=_("Organisation"),
        queryset=LabsOrg.objects.none(),
        widget=forms.Select(attrs=SEARCHABLE),
        help_text=_(
            "Whoever will use the link — EHA, a local partner. Everything they record is marked as "
            "reported by this organisation."
        ),
    )
    coverage = forms.ChoiceField(
        label=_("What it covers"),
        choices=[
            (COVERAGE_LISTED, _("Only the orders, RUTF stock locations and approvals ticked below")),
            (
                COVERAGE_ORGANISATION,
                _("Everything involving this organisation in this program, including new orders"),
            ),
        ],
        initial=COVERAGE_LISTED,
        # Not choosing is choosing the narrow one: a link only widens when
        # somebody asked it to.
        required=False,
        widget=forms.RadioSelect,
        help_text=_(
            "Everything means: orders it supplies, buys, or receives at a store it runs; the stores it "
            "runs; approvals asked of it — worked out afresh each time the link is opened, so an order "
            "created next month is covered without a new link. It can still only take its own part: "
            "dispatch what it supplies, record what it receives."
        ),
    )
    contracts = _ContractChoices(
        label=_("Orders it covers"),
        queryset=Contract.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=_(
            "They can confirm these orders and their payments, and record dispatches and receipts against "
            "them. No other order — not even another one with the same supplier."
        ),
    )
    supply_points = _PointChoices(
        label=_("RUTF stock locations it covers"),
        queryset=SupplyPoint.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=_(
            "Where they can receive goods, count stock and release it. A release goes from one of these "
            "to another, so include the collecting LLO's store if they hand stock over."
        ),
    )
    approvals = _ApprovalChoices(
        label=_("Approvals it can answer"),
        queryset=AwardApproval.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=_(
            "For an approver — a technical partner confirming a product, a funder approving its use. "
            "Only approvals asked of this organisation are accepted; it answers them itself."
        ),
    )
    expires_in_days = forms.IntegerField(
        label=_("Stops working after (days)"),
        min_value=1,
        max_value=MAX_EXPIRY_DAYS,
        initial=DEFAULT_EXPIRY_DAYS,
        widget=forms.NumberInput(attrs={**INPUT, "min": 1, "max": MAX_EXPIRY_DAYS}),
        help_text=_("At most 90. You can revoke it sooner at any time."),
    )
    label = forms.CharField(
        label=_("What to call it"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={**INPUT, "placeholder": _("e.g. EHA — co-pack orders, 2026")}),
    )
    connect_username = forms.CharField(
        label=_("Sent to (PersonalID username)"),
        required=False,
        max_length=150,
        widget=forms.TextInput(attrs={**INPUT, "autocomplete": "off"}),
        help_text=_(
            "When the link goes to one person — an FLW, a store keeper — their PersonalID username. "
            "What they record is attributed to them, and a listed link for a worker also covers that worker's own "
            "stock (a link that follows the organisation does not). This is who it was sent to, not proof of "
            "who opened it: anyone holding the link can use it."
        ),
    )

    require_verification = forms.BooleanField(
        label=_("Make them prove it's them"),
        required=False,
        help_text=_(
            "Before the page shows anything, a code is sent to that PersonalID user's Connect chat and they "
            "must type it in. It proves they can read that chat; without this the link works for anyone "
            "holding it. Needs the PersonalID username above and a chatbot to send the code through."
        ),
    )
    send_via_bot = forms.ChoiceField(
        label=_("Send it through PersonalID"),
        required=False,
        choices=[("", _("Don't send — I'll pass it on myself"))],
        help_text=_(
            "Sends the link to that PersonalID user's Connect chat, through the chatbot you choose, as you. "
            "Needs their PersonalID username above, your Open Chat Studio connection, and their consent to "
            "messages from that chatbot."
        ),
    )

    def __init__(self, *args, access=None, **kwargs):
        self.access = access
        super().__init__(*args, **kwargs)
        self._offer_bots(access)
        self.fields["org"].queryset = LabsOrg.objects.real().order_by("name")
        self.fields["org"].empty_label = _("Select an organisation…")
        program_id = getattr(access, "program_id", None) if access else None
        if program_id:
            self.fields["contracts"].queryset = (
                Contract.objects.filter(program_id=program_id)
                .exclude(status__in=("closed", "cancelled"))
                .select_related("supplier__org__supplier_profile", "item", "commodity")
                .order_by("-created_at")
            )
            self.fields["supply_points"].queryset = SupplyPoint.objects.filter(
                program_id=program_id, status="active"
            ).exclude(kind="user_held")
            self.fields["approvals"].queryset = (
                AwardApproval.objects.filter(award__tender__program_id=program_id, status="requested")
                .select_related(
                    "approver_org", "award__supplier__org__supplier_profile", "award__quote__item", "award__commodity"
                )
                .order_by("-requested_on")
            )
        self.helper = _tidy(
            self,
            _pair("org", "label"),
            "connect_username",
            "require_verification",
            *(["send_via_bot"] if "send_via_bot" in self.fields else []),
            "coverage",
            "contracts",
            "supply_points",
            "approvals",
            "expires_in_days",
        )

    def _offer_bots(self, access):
        """Offer the chatbots the issuer can send through -- or no choice at all.

        With no usable Open Chat Studio connection there is nothing to pick, so the field is
        removed rather than rendered as an empty dropdown, and the username's help says how to
        get the option.
        """
        from connect_labs.supply_chain.update_links import delivery

        user = getattr(access, "user", None) if access else None
        bots = delivery.available_bots(user) if getattr(user, "pk", None) else None
        if not bots:
            del self.fields["send_via_bot"]
            self.fields["connect_username"].help_text = _(
                "{} To send the link from here, connect Open Chat Studio first (Labs → Open Chat Studio); "
                "until then, pass the link on yourself."
            ).format(self.fields["connect_username"].help_text)
            return
        field = self.fields["send_via_bot"]
        field.choices = [("", _("Don't send — I'll pass it on myself"))] + [
            (b["id"], b["name"] or b["id"]) for b in bots
        ]
        field.initial = delivery.default_bot() if any(b["id"] == delivery.default_bot() for b in bots) else ""

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("require_verification") and not cleaned.get("connect_username"):
            raise forms.ValidationError(_("To require verification, enter the PersonalID username it is for."))
        if cleaned.get("require_verification"):
            from connect_labs.supply_chain.update_links import delivery

            if not (cleaned.get("send_via_bot") or delivery.default_bot()):
                raise forms.ValidationError(
                    _(
                        "To require verification, pick the chatbot the code is sent through — which needs "
                        "your Open Chat Studio connection."
                    )
                )
        if cleaned.get("send_via_bot") and not cleaned.get("connect_username"):
            raise forms.ValidationError(_("To send it through PersonalID, enter the PersonalID username it is for."))
        if cleaned.get("coverage") == COVERAGE_ORGANISATION:
            if cleaned.get("contracts") or cleaned.get("supply_points") or cleaned.get("approvals"):
                raise forms.ValidationError(
                    _(
                        "A link that covers everything involving the organisation names nothing itself — "
                        "untick the orders, RUTF stock locations and approvals, or choose “Only the ones ticked”."
                    )
                )
            return cleaned
        if (
            not cleaned.get("contracts")
            and not cleaned.get("supply_points")
            and not cleaned.get("approvals")
            and not cleaned.get("connect_username")
        ):
            raise forms.ValidationError(
                _("Pick at least one order, RUTF stock location or approval — a link has to cover something.")
            )
        return cleaned

    def payload(self) -> dict:
        data = {
            "org_id": self.cleaned_data["org"].pk,
            "coverage": self.cleaned_data.get("coverage") or COVERAGE_LISTED,
            "contract_ids": [c.pk for c in self.cleaned_data.get("contracts") or []],
            "supply_point_ids": [p.pk for p in self.cleaned_data.get("supply_points") or []],
            "approval_ids": [a.pk for a in self.cleaned_data.get("approvals") or []],
            "expires_in_days": self.cleaned_data["expires_in_days"],
        }
        if self.cleaned_data.get("label"):
            data["label"] = self.cleaned_data["label"]
        if self.cleaned_data.get("connect_username"):
            data["connect_username"] = self.cleaned_data["connect_username"].strip()
        if self.cleaned_data.get("send_via_bot"):
            data["send_via_bot"] = self.cleaned_data["send_via_bot"]
        if self.cleaned_data.get("require_verification"):
            data["require_verification"] = True
        return data


# ---- behind the link --------------------------------------------------------


class _OrderChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        what = abbreviate_product(obj.item.name if obj.item_id else obj.commodity.name)
        # The one quantity rule: "120 units", never "120 unit".
        quantity = (
            f", {quantity_digits(obj.quantity)} {unit_noun(obj.quantity_unit, obj.quantity)}"
            if obj.quantity is not None
            else ""
        )
        return f"{obj.reference or f'Order {obj.pk}'} — {what}{quantity}"


class _PointChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return obj.name


class _ItemChoice(forms.ModelChoiceField):
    # The name a supplier knows it by. The SKU was a slug of our own making
    # ("kpw-orszinc-copack") that pushed the name out of the field.
    def label_from_instance(self, obj):
        return obj.name


class _ShipmentChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        reference = obj.reference or f"dispatch {obj.pk}"
        return f"{reference} — {obj.contract.reference or f'order {obj.contract_id}'} ({obj.status.replace('_', ' ')})"


class _PaymentChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        order = obj.invoice.contract.reference or f"order {obj.invoice.contract_id}"
        # Money and dates as every other screen writes them: "USD 18,000.00
        # paid 18 Sep 2026", not "18000 USD paid 2026-09-18".
        return f"{obj.currency} {money_digits(obj.amount)} paid {day_text(obj.paid_on)} — {order}"


class _AnswerChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        what = abbreviate_product(obj.award.quote.item.name if obj.award.quote.item_id else obj.award.commodity.name)
        return f"{what} — the award to {obj.award.supplier.name} (asked {day_text(obj.requested_on)})"


class PublicForm(forms.Form):
    """One action on the link's page. Knows its own scope and its own prefix.

    The prefix is the action name, so seven forms can share one page and one
    POST names exactly which of them it is.
    """

    action = ""
    title = ""
    intro = ""
    submit_label = _("Save")
    # A form for the organisation an approval was asked of, rather than for a
    # supplier. A link shows the forms for what it covers and no others.
    for_approvers = False
    # Only the organisation sending the goods takes this action: confirming,
    # dispatching, moving a dispatch along. Not offered on a receiving
    # partner's link at all.
    for_suppliers = False
    # Only an organisation receiving goods takes this action. On a link that
    # follows its organisation, not offered to one that receives nothing.
    for_receivers = False
    # Only where the link covers an order somebody pays for. A donation or a
    # purchase paid out of a setup fee has no payment to confirm, and a link
    # over only those listed "confirm a payment was received" as unavailable
    # "right now" -- as if one might come (the dispenser import).
    for_priced = False
    # What the banner calls the record this action made: "Recorded: dispatch ...".
    done_noun = ""
    # Shown only when there is something to act on. A handout to confirm is not
    # something every link could ever do, so "not available right now" would
    # read as an instruction on every supplier's page.
    only_when_available = False

    def __init__(self, *args, scope=None, **kwargs):
        kwargs.setdefault("prefix", self.action)
        super().__init__(*args, **kwargs)
        self.scope = scope
        self.limit_to_scope(scope)
        if "unit_basis" in self.fields:
            self.fields["unit_basis"].choices = _unit_choices(scope)
        for name, field in self.fields.items():
            if isinstance(field, forms.ModelChoiceField):
                field.empty_label = _("Choose…")
                # One option is no choice at all: pick it, rather than make a
                # supplier open a dropdown to find the only thing in it.
                if scope is not None and not self.is_bound:
                    only = list(field.queryset[:2])
                    if len(only) == 1:
                        self.initial.setdefault(name, only[0].pk)
            elif name in TODAY_FIELDS and not self.is_bound:
                self.initial.setdefault(name, timezone.localdate())
        self.helper = _tidy(self, *self.rows())

    def limit_to_scope(self, scope):
        """Point every picker at the link's rows. Empty without a scope."""

    def rows(self):
        return list(self.fields)

    def is_available(self) -> bool:
        """Whether this action has anything to act on for this link."""
        return True

    def payload(self) -> dict:
        return dict(self.cleaned_data)


def _quantity(label, required=True, allow_zero=False):
    return forms.DecimalField(
        label=label,
        required=required,
        # Positive unless zero is a real observation (a count of nothing is a
        # stockout). A negative movement is refused by the ledger's own
        # constraint, and that refusal should be a field error, not a 500.
        min_value=Decimal("0") if allow_zero else Decimal("0.0001"),
        max_digits=18,
        decimal_places=4,
        widget=forms.NumberInput(attrs=QUANTITY_INPUT),
    )


def _plural(unit):
    return unit if unit.endswith("s") else f"{unit}s"


def _unit_choices(scope):
    """ "Counted in", in the product's own units when the link covers one kind.

    "Packs (cartons, boxes)" asked a distributor receiving test kits to
    translate kits into our vocabulary; when every product on the link packs
    the same way, the options say kits and tests.
    """
    items = getattr(scope, "items", None)
    ladders = set()
    if items is not None:
        ladders = {(i.pack_unit, i.base_unit, i.base_per_pack) for i in items if i.pack_unit and i.base_unit}
    if len(ladders) != 1:
        return UNIT_BASIS
    pack, base, per = ladders.pop()
    pack_label = f"{_plural(pack).capitalize()} ({per} {_plural(base)} each)" if per else _plural(pack).capitalize()
    return [("pack", pack_label), ("base", _plural(base).capitalize())]


def _unit_basis():
    return forms.ChoiceField(
        label=_("Counted in"), choices=UNIT_BASIS, initial="pack", widget=forms.Select(attrs=SELECT)
    )


class ConfirmOrderForm(PublicForm):
    action = "confirm_order"
    title = _("Confirm an order")
    intro = _("Tell the program team you have accepted this order and will supply it.")
    submit_label = _("Confirm this order")
    for_suppliers = True
    done_noun = _("order confirmation")

    contract = _OrderChoice(label=_("Order"), queryset=Contract.objects.none(), widget=forms.Select(attrs=SELECT))
    # The day it was accepted, which is not always the day it is recorded here.
    # Optional: an older page, or a script, posts without it and means today.
    confirmed_on = forms.DateField(label=_("Confirmed on"), required=False, widget=forms.DateInput(attrs=DATE))

    def limit_to_scope(self, scope):
        if scope is not None:
            self.fields["contract"].queryset = scope.supplied.filter(status__in=CONFIRMABLE)

    def rows(self):
        return ["contract", "confirmed_on"]

    def is_available(self):
        return self.fields["contract"].queryset.exists()


class ConfirmPaymentForm(PublicForm):
    action = "confirm_payment"
    title = _("Confirm a payment was received")
    intro = _("Tell the program team a payment they recorded has reached you.")
    submit_label = _("Confirm payment received")
    for_priced = True
    done_noun = _("payment confirmation")

    payment = _PaymentChoice(label=_("Payment"), queryset=Payment.objects.none(), widget=forms.Select(attrs=SELECT))
    received_on = forms.DateField(label=_("Received on"), widget=forms.DateInput(attrs=DATE))

    def limit_to_scope(self, scope):
        if scope is not None:
            # Only payments not yet confirmed: one already confirmed offered
            # again reads as if the confirmation had not been recorded.
            self.fields["payment"].queryset = scope.payments.filter(confirmed_by_payee_on__isnull=True)

    def rows(self):
        return ["payment", "received_on"]

    def is_available(self):
        return self.fields["payment"].queryset.exists()


class RecordShipmentForm(PublicForm):
    action = "record_shipment"
    title = _("Record a dispatch")
    intro = _("Goods that have left you for this order. They count as in transit until someone receives them.")
    submit_label = _("Record dispatch")
    for_suppliers = True
    done_noun = _("dispatch")

    contract = _OrderChoice(label=_("Order"), queryset=Contract.objects.none(), widget=forms.Select(attrs=SELECT))
    status = forms.ChoiceField(
        label=_("Where it is now"),
        choices=[(s, s.replace("_", " ").capitalize()) for s in SUPPLIER_SHIPMENT_STATUSES],
        initial="dispatched",
        widget=forms.Select(attrs=SELECT),
    )
    reference = forms.CharField(
        label=_("Waybill or dispatch note number"), required=False, max_length=64, widget=forms.TextInput(attrs=INPUT)
    )
    carrier = forms.CharField(label=_("Carrier"), required=False, max_length=255, widget=forms.TextInput(attrs=INPUT))
    dispatched_on = forms.DateField(label=_("Dispatched on"), required=False, widget=forms.DateInput(attrs=DATE))
    expected_on = forms.DateField(label=_("Expected to arrive"), required=False, widget=forms.DateInput(attrs=DATE))
    quantity = _quantity(_("Quantity"))
    unit_basis = _unit_basis()
    batch = forms.CharField(
        label=_("Batch or lot"), required=False, max_length=64, widget=forms.TextInput(attrs=INPUT)
    )
    expiry = forms.DateField(label=_("Expiry"), required=False, widget=forms.DateInput(attrs=DATE))

    def limit_to_scope(self, scope):
        if scope is not None:
            self.fields["contract"].queryset = scope.supplied.exclude(status__in=("closed", "cancelled"))

    def rows(self):
        # The order on a row of its own: its name is the longest thing on the
        # form, and half a row cut it to "Kaduna Pharma Works ORS/zi".
        return [
            "contract",
            "status",
            _pair("reference", "carrier"),
            _pair("dispatched_on", "expected_on"),
            _pair("quantity", "unit_basis"),
            _pair("batch", "expiry"),
        ]

    def is_available(self):
        return self.fields["contract"].queryset.exists()


class UpdateShipmentForm(PublicForm):
    action = "update_shipment"
    title = _("Move a dispatch along")
    intro = _("Where a consignment has got to — at customs, cleared, delivered.")
    submit_label = _("Update dispatch")
    for_suppliers = True
    done_noun = _("dispatch update")

    shipment = _ShipmentChoice(
        label=_("Dispatch"), queryset=Shipment.objects.none(), widget=forms.Select(attrs=SELECT)
    )
    status = forms.ChoiceField(
        label=_("Now"),
        choices=[(s, s.replace("_", " ").capitalize()) for s in SUPPLIER_SHIPMENT_STATUSES],
        widget=forms.Select(attrs=SELECT),
    )
    expected_on = forms.DateField(label=_("Expected to arrive"), required=False, widget=forms.DateInput(attrs=DATE))

    def limit_to_scope(self, scope):
        if scope is not None:
            self.fields["shipment"].queryset = scope.shipments.filter(contract__in=scope.supplied).exclude(
                status__in=("delivered", "lost")
            )

    def rows(self):
        return [_triple("shipment", "status", "expected_on")]

    def is_available(self):
        return self.fields["shipment"].queryset.exists()


ANSWER_FILE_EXTENSIONS = ["pdf", "png", "jpg", "jpeg"]
# The document store's own ceiling (fulfilment.repository.MAX_UPLOAD_BYTES),
# said here so an oversized file is refused on the form, not after it is read.
ANSWER_FILE_MAX_BYTES = 12 * 1024 * 1024


def _signature():
    """The sign-off. The link says which organisation; only the person holding the phone can say who."""
    return forms.CharField(
        label=_("Received and checked by"),
        max_length=120,
        widget=forms.TextInput(attrs={**INPUT, "autocomplete": "name", "placeholder": _("Your full name")}),
        help_text=_("Your name goes on the record as the person who signed for this delivery."),
    )


def _delivery_photo():
    """Opened and checked as a picture, so the type kept is the file's own and not what the browser called it."""
    return forms.ImageField(
        label=_("Photo of the delivery (optional)"),
        required=False,
        validators=[FileExtensionValidator(["png", "jpg", "jpeg"])],
        # Shown back before it is signed for, by static/supply_chain/photo_preview.js.
        widget=forms.FileInput(attrs={"class": "text-sm", "accept": "image/jpeg,image/png", "data-photo-preview": ""}),
    )


class _SignedDelivery(PublicForm):
    """Goods counted in and signed for by a named person, with a photo if they took one."""

    def clean(self):
        cleaned = super().clean()
        photo = cleaned.get("photo")
        if photo and photo.size > ANSWER_FILE_MAX_BYTES:
            self.add_error("photo", _("This photo is too large. Send a smaller one."))
        return cleaned

    def payload(self) -> dict:
        import base64

        data = {k: v for k, v in self.cleaned_data.items() if k != "photo"}
        photo = self.cleaned_data.get("photo")
        if photo:
            data["photo_filename"] = photo.name
            data["photo_content_type"] = photo.content_type
            data["photo_content_base64"] = base64.b64encode(photo.read()).decode()
        return data


class RecordReceiptForm(_SignedDelivery):
    action = "record_receipt"
    title = _("Record goods received")
    intro = _(
        "Goods that arrived and were checked. What you accept becomes stock at that store; what you "
        "reject is kept on the record with the reason, and never counts as stock."
    )
    submit_label = _("Sign for this delivery")
    for_receivers = True
    done_noun = _("receipt")

    contract = _OrderChoice(label=_("Order"), queryset=Contract.objects.none(), widget=forms.Select(attrs=SELECT))
    supply_point = _PointChoice(
        label=_("Received at"), queryset=SupplyPoint.objects.none(), widget=forms.Select(attrs=SELECT)
    )
    # Optional: goods can arrive that nobody recorded dispatching. When they do
    # match a dispatch, naming it is what stops that consignment reading "in
    # transit" beside the stock it became, and going overdue the day after.
    shipment = _ShipmentChoice(
        label=_("From the dispatch"),
        queryset=Shipment.objects.none(),
        required=False,
        empty_label=_("Not a recorded dispatch"),
        widget=forms.Select(attrs=SELECT),
    )
    received_on = forms.DateField(label=_("Received on"), widget=forms.DateInput(attrs=DATE))
    reference = forms.CharField(
        label=_("Goods received note number"), required=False, max_length=64, widget=forms.TextInput(attrs=INPUT)
    )
    quantity_accepted = _quantity(_("Accepted"), allow_zero=True)
    quantity_rejected = _quantity(_("Rejected"), required=False, allow_zero=True)
    unit_basis = _unit_basis()
    rejection_reason = forms.CharField(
        label=_("Why any were rejected"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={**INPUT, "placeholder": _("e.g. crushed cartons")}),
    )
    batch = forms.CharField(
        label=_("Batch or lot"), required=False, max_length=64, widget=forms.TextInput(attrs=INPUT)
    )
    expiry = forms.DateField(label=_("Expiry"), required=False, widget=forms.DateInput(attrs=DATE))
    received_by = _signature()
    photo = _delivery_photo()

    def limit_to_scope(self, scope):
        if scope is not None:
            self.fields["contract"].queryset = scope.received.exclude(status__in=("closed", "cancelled"))
            self.fields["supply_point"].queryset = scope.supply_points
            self.fields["shipment"].queryset = scope.shipments.filter(contract__in=scope.received).exclude(
                status__in=("delivered", "lost")
            )

    def rows(self):
        return [
            # The order and the dispatch each take a full row: their labels
            # carry a reference AND a name, and half a row cut the name off.
            "contract",
            "shipment",
            _triple("supply_point", "received_on", "reference"),
            _triple("quantity_accepted", "quantity_rejected", "unit_basis"),
            "rejection_reason",
            _pair("batch", "expiry"),
            "photo",
            "received_by",
        ]

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("quantity_rejected") and not (cleaned.get("rejection_reason") or "").strip():
            self.add_error("rejection_reason", _("Say why, so the rejection can be followed up."))
        return cleaned

    def is_available(self):
        return self.fields["contract"].queryset.exists() and self.fields["supply_point"].queryset.exists()


def arriving(scope):
    """Stock on its way from another of the programme's stores to one this link covers."""
    return Consignment.objects.filter(
        program_id=scope.link.program_id, status="dispatched", to_supply_point__in=scope.supply_points
    ).select_related("from_supply_point", "to_supply_point", "commodity", "item")


class _ConsignmentChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        what = abbreviate_product(obj.item.name if obj.item_id else obj.commodity.name)
        amount = f"{quantity_digits(obj.quantity)} {unit_noun(obj.quantity_unit, obj.quantity)}"
        batch = f", batch {obj.batch}" if obj.batch else ""
        return (
            f"{amount} of {what}{batch}, from {obj.from_supply_point.name} to {obj.to_supply_point.name} "
            f"(sent {day_text(obj.dispatched_on)})"
        )


class ReceiveStockForm(_SignedDelivery):
    """The other end of a trip between two stores: the partner counts it in and signs, with no labs login."""

    action = "receive_stock"
    title = _("Sign for stock from another store")
    intro = _(
        "Stock on its way to you. What you count in becomes stock at your store. Anything missing is recorded "
        "as lost on the way, with your reason."
    )
    submit_label = _("Sign for this delivery")
    done_noun = _("delivery")
    only_when_available = True

    consignment = _ConsignmentChoice(
        label=_("Delivery"), queryset=Consignment.objects.none(), widget=forms.Select(attrs=SELECT)
    )
    received_on = forms.DateField(label=_("Received on"), widget=forms.DateInput(attrs=DATE))
    quantity_received = _quantity(_("Quantity that arrived"), allow_zero=True)
    shortfall_reason = forms.CharField(
        label=_("Why any was missing"),
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={**INPUT, "placeholder": _("e.g. one carton wet")}),
    )
    photo = _delivery_photo()
    received_by = _signature()

    def limit_to_scope(self, scope):
        if scope is not None:
            self.fields["consignment"].queryset = arriving(scope)

    def rows(self):
        return [
            "consignment",
            _pair("quantity_received", "received_on"),
            "shortfall_reason",
            "photo",
            "received_by",
        ]

    def clean(self):
        cleaned = super().clean()
        sent, received = cleaned.get("consignment"), cleaned.get("quantity_received")
        if sent is None:
            return cleaned
        if received is not None:
            carried = f"{quantity_digits(sent.quantity)} {unit_noun(sent.quantity_unit, sent.quantity)}"
            if received > sent.quantity:
                self.add_error(
                    "quantity_received", _("Only %(carried)s were sent. Check the count.") % {"carried": carried}
                )
            elif received < sent.quantity and not (cleaned.get("shortfall_reason") or "").strip():
                self.add_error(
                    "shortfall_reason",
                    _("%(carried)s were sent. Say why any are missing, so it can be followed up.")
                    % {"carried": carried},
                )
        if cleaned.get("received_on") and cleaned["received_on"] < sent.dispatched_on:
            self.add_error("received_on", _("This is before the delivery left."))
        return cleaned

    def is_available(self):
        return self.fields["consignment"].queryset.exists()


class RecordStockCountForm(PublicForm):
    action = "record_stock_count"
    title = _("Record a stock count")
    intro = _(
        "What is physically on the shelf. It is kept beside what the records say, so any difference "
        "shows up rather than one figure quietly replacing the other."
    )
    submit_label = _("Record count")
    done_noun = _("stock count")

    supply_point = _PointChoice(
        label=_("Where"), queryset=SupplyPoint.objects.none(), widget=forms.Select(attrs=SELECT)
    )
    item = _ItemChoice(label=_("Product"), queryset=Item.objects.none(), widget=forms.Select(attrs=SELECT))
    counted_on = forms.DateField(label=_("Counted on"), widget=forms.DateInput(attrs=DATE))
    quantity = _quantity(_("Quantity on hand"), allow_zero=True)
    unit_basis = _unit_basis()
    batch = forms.CharField(
        label=_("Batch or lot"), required=False, max_length=64, widget=forms.TextInput(attrs=INPUT)
    )

    def limit_to_scope(self, scope):
        if scope is not None:
            self.fields["supply_point"].queryset = scope.supply_points
            self.fields["item"].queryset = scope.items

    def rows(self):
        return [_pair("supply_point", "item"), _triple("counted_on", "quantity", "unit_basis"), "batch"]

    def is_available(self):
        return self.fields["supply_point"].queryset.exists() and self.fields["item"].queryset.exists()


class RecordReleaseForm(PublicForm):
    action = "record_release"
    title = _("Record a release")
    intro = _("Stock handed over from one place to another — sent out to a site, or collected from your warehouse.")
    submit_label = _("Record release")
    done_noun = _("release")

    from_supply_point = _PointChoice(
        label=_("From"), queryset=SupplyPoint.objects.none(), widget=forms.Select(attrs=SELECT)
    )
    to_supply_point = _PointChoice(
        label=_("To"), queryset=SupplyPoint.objects.none(), widget=forms.Select(attrs=SELECT)
    )
    item = _ItemChoice(label=_("Product"), queryset=Item.objects.none(), widget=forms.Select(attrs=SELECT))
    occurred_on = forms.DateField(label=_("Released on"), widget=forms.DateInput(attrs=DATE))
    quantity = _quantity(_("Quantity"))
    unit_basis = _unit_basis()
    batch = forms.CharField(
        label=_("Batch or lot"), required=False, max_length=64, widget=forms.TextInput(attrs=INPUT)
    )
    reference = forms.CharField(
        label=_("Release note number"), required=False, max_length=64, widget=forms.TextInput(attrs=INPUT)
    )

    def limit_to_scope(self, scope):
        if scope is not None:
            self.fields["from_supply_point"].queryset = scope.supply_points
            self.fields["to_supply_point"].queryset = scope.supply_points
            self.fields["item"].queryset = scope.items

    def rows(self):
        return [
            _pair("from_supply_point", "to_supply_point"),
            "item",
            _triple("occurred_on", "quantity", "unit_basis"),
            _pair("batch", "reference"),
        ]

    def clean(self):
        cleaned = super().clean()
        source, destination = cleaned.get("from_supply_point"), cleaned.get("to_supply_point")
        if source is not None and source == destination:
            self.add_error("to_supply_point", _("Pick somewhere other than where it came from."))
        return cleaned

    def is_available(self):
        return self.fields["from_supply_point"].queryset.count() >= 2 and self.fields["item"].queryset.exists()


class RecordAnswerForm(PublicForm):
    action = "record_answer"
    title = _("Record your answer")
    intro = _(
        "Approve or decline what the program asked you to confirm. Your answer is recorded as yours, "
        "and until you have given it no order can be placed against the award."
    )
    submit_label = _("Record my answer")
    for_approvers = True
    done_noun = _("answer")

    approval = _AnswerChoice(
        label=_("What you were asked"), queryset=AwardApproval.objects.none(), widget=forms.Select(attrs=SELECT)
    )
    status = forms.ChoiceField(
        label=_("Your answer"),
        choices=[("approved", _("Approve")), ("declined", _("Decline"))],
        widget=forms.Select(attrs=SELECT),
    )
    note = forms.CharField(
        label=_("Note"),
        required=False,
        max_length=1000,
        widget=forms.Textarea(attrs={**INPUT, "rows": 2, "class": "base-input !h-auto min-h-16 py-2"}),
    )
    # The signed confirmation itself, uploaded from the approver's own
    # machine: most approvers have a signed PDF on their desk and nowhere to
    # host it. A document or an image only -- this page needs no login.
    document_file = forms.FileField(
        label=_("Your signed confirmation (optional)"),
        required=False,
        validators=[FileExtensionValidator(ANSWER_FILE_EXTENSIONS)],
        widget=forms.ClearableFileInput(
            attrs={"class": "text-sm", "accept": ",".join(f".{e}" for e in ANSWER_FILE_EXTENSIONS)}
        ),
        help_text=_("A PDF or a photo of the signed letter."),
    )
    # What document_attach will take: http(s) only, and no longer than
    # Document.external_url holds.
    document_url = forms.URLField(
        label=_("…or a link to it"),
        required=False,
        max_length=1024,
        validators=[URLValidator(schemes=["http", "https"])],
        widget=forms.URLInput(attrs={**INPUT, "placeholder": "https://"}),
    )

    def limit_to_scope(self, scope):
        if scope is not None and scope.approvals is not None:
            self.fields["approval"].queryset = scope.approvals.filter(status="requested")

    def rows(self):
        return [_pair("approval", "status"), "note", "document_file", "document_url"]

    def clean(self):
        cleaned = super().clean()
        upload = cleaned.get("document_file")
        if upload and cleaned.get("document_url"):
            self.add_error("document_url", _("Upload the confirmation or link to it, not both."))
        if upload and upload.size > ANSWER_FILE_MAX_BYTES:
            self.add_error("document_file", _("This file is too large. Link to it instead."))
        return cleaned

    def payload(self) -> dict:
        import base64

        data = {k: v for k, v in self.cleaned_data.items() if k != "document_file"}
        upload = self.cleaned_data.get("document_file")
        if upload:
            # The bytes, not a Django file: the attach operation is the same
            # whoever calls it, and only a browser has an UploadedFile.
            data["document_filename"] = upload.name
            data["document_content_type"] = upload.content_type or "application/octet-stream"
            data["document_content_base64"] = base64.b64encode(upload.read()).decode()
        return data

    def is_available(self):
        return self.fields["approval"].queryset.exists()


def _handout_lines(scope, *, given):
    """Lines of handouts this link can speak to, as a queryset.

    `given=False`: lines still waiting for somebody to say what was handed out -- those leaving a store
    the link covers, or going to a place it covers. `given=True`: lines handed out to a place the link
    covers that nobody there has yet confirmed receiving. Always this programme's, and only its own
    places: a link never reaches a handout that neither starts nor ends in its scope.
    """
    from django.db.models import Q

    from connect_labs.supply_chain.models import DistributionLine

    lines = DistributionLine.objects.filter(distribution__program_id=scope.link.program_id).select_related(
        "distribution__supply_point", "to_supply_point"
    )
    points = scope.supply_points
    if given:
        return lines.filter(to_supply_point__in=points, quantity_given__gt=0, quantity_received__isnull=True)
    return lines.filter(
        Q(distribution__supply_point__in=points) | Q(to_supply_point__in=points),
        quantity_given__isnull=True,
        movement__isnull=True,
    )


class _HandoutLineChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        run = obj.distribution.reference or f"Handout {obj.distribution_id}"
        planned = (
            f", {quantity_digits(obj.quantity)} {unit_noun(obj.quantity_unit, obj.quantity)} planned"
            if obj.quantity
            else ""
        )
        if obj.quantity_given is not None:
            planned = (
                f", {quantity_digits(obj.quantity_given)} {unit_noun(obj.quantity_unit, obj.quantity_given)} given"
            )
        return f"{run} ({obj.distribution.distributed_on:%-d %b}): {obj.to_supply_point.name}{planned}"


class ConfirmHandoutForm(PublicForm):
    action = "confirm_handout"
    title = _("Confirm what you handed out")
    intro = _(
        "Say how much you actually gave to a place on a planned handout. If it matches the list, enter the "
        "planned amount; if you gave more or less, enter that. Stock moves by what you enter."
    )
    submit_label = _("Confirm handout")
    done_noun = _("handout")
    only_when_available = True

    line = _HandoutLineChoice(label=_("Place on the handout"), queryset=None, widget=forms.Select(attrs=SELECT))
    quantity_given = _quantity(_("Given"), allow_zero=True)
    handed_out_on = forms.DateField(label=_("Handed out on"), widget=forms.DateInput(attrs=DATE))
    other_places = forms.CharField(
        label=_("Other places on the same handout (optional)"),
        required=False,
        max_length=4000,
        help_text=_(
            "One place a line, with what you gave: “Wuse PHC - 12 cartons”. Only places on the same handout as "
            "the one above. A place you leave out stays planned."
        ),
        widget=forms.Textarea(attrs={**INPUT, "rows": 4, "class": "base-input !h-auto min-h-16 py-2"}),
    )

    def limit_to_scope(self, scope):
        from connect_labs.supply_chain.models import DistributionLine

        self.fields["line"].queryset = (
            _handout_lines(scope, given=False) if scope is not None else DistributionLine.objects.none()
        )

    def rows(self):
        return ["line", _pair("quantity_given", "handed_out_on"), "other_places"]

    def clean(self):
        """Read the other places against the same handout's waiting places, or say which line could not be."""
        cleaned = super().clean()
        line, text = cleaned.get("line"), (cleaned.get("other_places") or "").strip()
        cleaned["other_lines"] = []
        if line is None or not text:
            return cleaned
        from connect_labs.supply_chain.distribution import messages

        waiting = list(_handout_lines(self.scope, given=False).filter(distribution_id=line.distribution_id))
        waiting = [w for w in waiting if w.pk != line.pk]
        read = messages.read_message(text)
        planned = [
            {"line_id": w.pk, "name": w.to_supply_point.name, "quantity": w.quantity, "unit": w.quantity_unit}
            for w in waiting
        ]
        matched = messages.match_to_plan(read["entries"], planned)
        problems = [f"Could not read “{raw}”. Write it as: Place - amount." for raw in read["unread"]]
        problems += [
            f"“{extra['raw']}”: {extra['reason']}, or not a place left on this handout." for extra in matched["extras"]
        ]
        for row in matched["lines"]:
            if row["status"] == "unit_differs":
                problems.append(
                    f"“{row['heard_as']}”: the plan counts {row['name']} in {row['unit']}s. Check the unit."
                )
            elif row["given"] is not None:
                cleaned["other_lines"].append({"line_id": row["line_id"], "quantity_given": str(row["given"])})
        if problems:
            self.add_error("other_places", problems)
            cleaned["other_lines"] = []
        return cleaned

    def payload(self) -> dict:
        data = super().payload()
        data.pop("other_places", None)
        return data

    def is_available(self):
        return self.fields["line"].queryset.exists()


class ConfirmReceivedForm(PublicForm):
    action = "confirm_received"
    title = _("Confirm what you received")
    intro = _(
        "Say how much actually reached you from a handout. It is kept beside what the person handing out said they "
        "gave, so a difference between the two shows up and can be followed."
    )
    submit_label = _("Confirm received")
    done_noun = _("receipt of a handout")
    only_when_available = True

    line = _HandoutLineChoice(label=_("Handout"), queryset=None, widget=forms.Select(attrs=SELECT))
    quantity_received = _quantity(_("Received"), allow_zero=True)
    received_on = forms.DateField(label=_("Received on"), widget=forms.DateInput(attrs=DATE))

    def limit_to_scope(self, scope):
        from connect_labs.supply_chain.models import DistributionLine

        self.fields["line"].queryset = (
            _handout_lines(scope, given=True) if scope is not None else DistributionLine.objects.none()
        )

    def rows(self):
        return ["line", _pair("quantity_received", "received_on")]

    def is_available(self):
        # A person handed several products confirms them together (ConfirmBagForm), not one at a time.
        return not bag_lines(self.scope) and self.fields["line"].queryset.exists()


def bag_lines(scope) -> list:
    """Everything one worker was handed on one day and has not yet confirmed; the earliest such day first.

    Only on a link that covers one place, and only when that place got more than one product that day: a link over
    several places cannot say whose bag it is, and one product is the ordinary form.
    """
    if scope is None or len(scope.supply_points[:2]) != 1:
        return []
    waiting = list(
        _handout_lines(scope, given=True)
        .select_related("distribution__commodity", "distribution__supply_point", "to_supply_point")
        .order_by("distribution__distributed_on", "distribution__commodity__name", "pk")
    )
    if not waiting:
        return []
    first = waiting[0].distribution
    bag = [
        line
        for line in waiting
        if line.distribution.distributed_on == first.distributed_on
        and line.distribution.supply_point_id == first.supply_point_id
    ]
    return bag if len(bag) > 1 else []


class ConfirmBagForm(PublicForm):
    """What a field worker sees after a hand-out: each product with what was given, to accept or correct."""

    action = "confirm_bag"
    title = _("Confirm what you were given")
    intro = _("Count each item. If the number is right, leave it. If not, change it to what you have.")
    submit_label = _("Confirm")
    done_noun = _("hand-out")
    only_when_available = True

    received_on = forms.DateField(label=_("Received on"), widget=forms.DateInput(attrs=DATE))

    def limit_to_scope(self, scope):
        self.lines = bag_lines(scope)
        for line in self.lines:
            given = quantity_digits(line.quantity_given)
            field = _quantity(abbreviate_product(line.distribution.commodity.name), allow_zero=True)
            field.help_text = _("Given: %(amount)s") % {
                "amount": f"{given} {unit_noun(line.quantity_unit, line.quantity_given)}"
            }
            field.initial = given.replace(",", "")
            self.fields[f"got_{line.pk}"] = field
        self.order_fields([f"got_{line.pk}" for line in self.lines] + ["received_on"])

    def is_available(self):
        return bool(self.lines)

    def payload(self) -> dict:
        return {
            "received_on": self.cleaned_data["received_on"],
            "lines": [
                {"line_id": line.pk, "quantity_received": self.cleaned_data[f"got_{line.pk}"]} for line in self.lines
            ],
        }


# In the order they appear on the page: the order, the money, the goods moving,
# then what is on the shelf. An approver's answer first: an approver link
# covers nothing else.
PUBLIC_FORMS = {
    form.action: form
    for form in (
        RecordAnswerForm,
        ConfirmOrderForm,
        ConfirmPaymentForm,
        RecordShipmentForm,
        UpdateShipmentForm,
        RecordReceiptForm,
        ReceiveStockForm,
        RecordStockCountForm,
        RecordReleaseForm,
        ConfirmHandoutForm,
        ConfirmBagForm,
        ConfirmReceivedForm,
    )
}
