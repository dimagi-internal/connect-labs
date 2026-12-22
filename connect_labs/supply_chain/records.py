"""LabsRecord type constants for the supply domain.

Tiers, and how each is scoped (see the design doc, sections 4, 17 and 18):

  reference    -> program_id        commodities, items, suppliers
  procurement  -> program_id        tenders, outreach, quotes, awards, purchases
  fulfilment   -> program_id        contracts, shipments, receipts, invoices, documents
  network      -> program_id        supply points (carrying opportunity_id in data)
  stock        -> program_id        movements, counts, distributions

Everything below the contract is programme-scoped and carries opportunity_id
as a DATA field rather than a record scope. Two reasons. A network manager
needs both "this opportunity's workers" and "the whole programme's network"
from one operation plus a filter; and LabsRecordAPIClient treats a real
opportunity_id as a hard scope, so a record written while one opportunity was
selected would go invisible the moment another was -- the trap the
procurement tier already hit (see data_access._routing_opportunity_id).
"""

EXPERIMENT_PREFIX = "supply"

# ---- reference: reused across a programme's tenders ---------------------
# Organisations are NOT here: they are `labs.LabsOrg`, one labs-wide table,
# not a per-scope LabsRecord. The `supply_party` type constant that used to
# sit in this list was read by nothing at all once the model moved.
COMMODITY_TYPE = "supply_commodity"
ITEM_TYPE = "supply_item"
SUPPLIER_TYPE = "supply_supplier"

# ---- procurement: source to award -------------------------------------
ROUND_TYPE = "supply_round"
OUTREACH_TYPE = "supply_outreach"
QUOTE_TYPE = "supply_quote"
AWARD_TYPE = "supply_award"
PURCHASE_TYPE = "supply_purchase"

# ---- fulfilment: contract to receipt ----------------------------------
CONTRACT_TYPE = "supply_contract"
SHIPMENT_TYPE = "supply_shipment"
RECEIPT_TYPE = "supply_receipt"
INVOICE_TYPE = "supply_invoice"
DOCUMENT_TYPE = "supply_document"

# ---- network: where stock can rest ------------------------------------
SUPPLY_POINT_TYPE = "supply_point"

# ---- stock: the append-only ledger and what is reported over it -------
MOVEMENT_TYPE = "supply_movement"
STOCK_COUNT_TYPE = "supply_stock_count"
DISTRIBUTION_TYPE = "supply_distribution"

REFERENCE_TYPES = (COMMODITY_TYPE, ITEM_TYPE, SUPPLIER_TYPE)
PROCUREMENT_TYPES = (ROUND_TYPE, OUTREACH_TYPE, QUOTE_TYPE, AWARD_TYPE, PURCHASE_TYPE)
FULFILMENT_TYPES = (CONTRACT_TYPE, SHIPMENT_TYPE, RECEIPT_TYPE, INVOICE_TYPE, DOCUMENT_TYPE)
NETWORK_TYPES = (SUPPLY_POINT_TYPE,)
STOCK_TYPES = (MOVEMENT_TYPE, STOCK_COUNT_TYPE, DISTRIBUTION_TYPE)


# ---- vocabularies shared by schemas, proxies and services -------------
#
# Declared here rather than in operations.py because three layers need the
# same list and a drifting copy is a silent bug: a schema that accepts a
# value no service handles, or a service branching on a value no schema
# permits.

# Who imports, which is a fact about THE PURCHASE and not about the
# organisation: the same body is the buyer of record on one contract and not
# on the next, and import duty and VAT follow the contract. `PARTY_KINDS`
# used to sit beside this saying the opposite -- that an organisation IS a
# partner_org or an agency, everywhere, for ever -- and it was read by one
# schema that then threw the value away. Gone.
BUYER_OF_RECORD = ("programme_org", "partner_org", "agency")

# How an order is bought, chosen per partner and per order (Sophie's RUTF feedback, "How buying
# works for us"). `programme_buys`: we buy and ship to the partner. `partner_buys`: the partner buys
# on our negotiated quote and invoices us. The Overview reads this key (overview.BUYING_MODEL_LABELS).
BUYING_MODELS = ("programme_buys", "partner_buys")
# What an order is bought as when nobody says: follows who the buyer of record is.
BUYING_MODEL_FOR_BUYER = {"programme_org": "programme_buys", "partner_org": "partner_buys"}

# Who told us. Required on every fulfilment, network and stock record
# (design doc section 17.3) -- a fact we did not witness is a claim.
SOURCES = (
    "we_recorded",
    "partner_reported",
    "supplier_reported",
    # A freight forwarder or clearing agent's word: neither the supplier nor
    # a partner, and it was being filed as one or the other.
    "forwarder_reported",
    "commcare_form",
    "connect_visit",
    "document",
)

SUPPLY_POINT_KINDS = (
    "central_store",
    "regional_store",
    "facility",
    "user_held",
    "supplier_site",
    "in_transit",
    "customs",
)

# Signs are fixed here, not at each call site: a movement kind that is
# counted the wrong way tender silently doubles or zeroes a balance, and
# "which kinds add" is exactly the sort of knowledge that gets re-derived
# differently in two places.
MOVEMENT_KINDS = (
    "receipt",
    "issue",
    "transfer",
    "distribution",
    "consumption",
    "adjustment",
    "loss",
    "expiry",
    "return",
)

# An adjustment is the only kind whose quantity may be negative: it is how a
# stock count's variance gets into the ledger (design doc section 20).
SIGNED_MOVEMENT_KINDS = ("adjustment",)

# A worker's reported RECEIPT is kept beside the counts so the gap between it
# and what the store recorded is visible (design 2026-09-28 3.4). It is not
# a statement of what is on hand, so every on-hand reader filters to
# ON_HAND_COUNT_KINDS.
STOCK_COUNT_KINDS = ("self_reported", "physical_count", "override", "reported_receipt")
ON_HAND_COUNT_KINDS = ("self_reported", "physical_count", "override")

SHIPMENT_STATUSES = (
    "planned",
    "dispatched",
    "in_transit",
    "at_customs",
    "cleared",
    "delivered",
    "lost",
)

# Dispatched but not yet received. These are the statuses position() counts as
# in_transit and REFUSES to count as on hand (design doc section 19.1).
IN_TRANSIT_STATUSES = ("dispatched", "in_transit", "at_customs", "cleared")


def _field(shipment, name):
    return shipment.get(name) if isinstance(shipment, dict) else getattr(shipment, name, None)


def latest_moving_shipment(shipments):
    """The newest shipment under way (by dispatch day, then id), dict or model; None if none is.

    The one place the order page's header status and the overview's order row
    read where an order's goods are, so the two cannot disagree ("at customs"
    on one, "in transit" on the other).
    """
    moving = [
        s for s in shipments or [] if _field(s, "status") in IN_TRANSIT_STATUSES or _field(s, "status") == "lost"
    ]
    if not moving:
        return None
    return max(moving, key=lambda s: (str(_field(s, "dispatched_on") or ""), _field(s, "pk") or _field(s, "id") or 0))


HELD_ON_US_WORDS = "held, waiting on us"


def shipment_whereabouts(status, held_on_us=False) -> str:
    """ "at customs — held, waiting on us": a moving shipment's status in words, and a hold on us beside it."""
    words = str(status or "").replace("_", " ")
    return f"{words} — {HELD_ON_US_WORDS}" if held_on_us else words


# Stock sent from one of our places to another and not yet arrived. A
# consignment is `dispatched` from the moment it leaves until it is received;
# there is no third state, because goods lost on the way are received short
# and the shortfall is written off as a `loss` naming the consignment.
CONSIGNMENT_STATUSES = ("dispatched", "received")

# Stock that is not where the records say it is. "missing" and "taken" are
# kept apart because a carton somebody knowingly moved is a different
# conversation from one nobody can account for; `taken_by` names who, when known.
# "expiring" is a WARNING, not a loss: the batch is still in date (use it first, or move it), so nothing
# comes off stock. Only a batch past its expiry date is "expired", and only that is taken off the shelf.
STOCK_ISSUE_KINDS = ("missing", "taken", "damaged", "expired", "expiring", "other")
# open -> being followed up -> resolved, and a resolved issue says how it ended.
STOCK_ISSUE_STATUSES = ("open", "following_up", "resolved")
STOCK_ISSUE_OUTCOMES = ("recovered", "replaced", "written_off")
# The ledger kind each issue is posted as when it leaves the shelf.
STOCK_ISSUE_MOVEMENT_KIND = {"expired": "expiry", "expiring": "expiry"}

# What keeps stock safe at a storage point. Several can apply at once.
SECURITY_MEASURES = ("locked_room", "locked_box", "separate_shelf", "facility_agreement", "none")

# Quality tests (models.QualityTest): a supervisor's or store keeper's own test, recorded in Supply.
#   batch             a sample from a batch in store, tested where it is kept (the LLO's own store test)
#   dispenser_sample  a sample a field worker brought back from a dispenser, tested at the store
#   storage           a look at how the stock is kept: shade, off the floor, sealed, no leaks, in date
QUALITY_TEST_KINDS = ("batch", "dispenser_sample", "storage")
# pass: every requirement the product sets was measured and met. fail: one was not met. incomplete: nothing
# failed but a requirement was not measured, or the product sets none to test against.
QUALITY_TEST_RESULTS = ("pass", "fail", "incomplete")
# What a storage check looks at. Each is answered yes (as it should be) or no.
STORAGE_CHECKS = ("shaded", "off_the_floor", "sealed", "no_leaks", "in_date", "labelled")
STORAGE_CHECK_WORDS = {
    "shaded": "Kept out of the sun",
    "off_the_floor": "Off the floor",
    "sealed": "Caps sealed",
    "no_leaks": "No leaks",
    "in_date": "In date",
    "labelled": "Labelled with batch and expiry",
}
# Where a test's repeat readings ("trial 1, 2, 3" of a double dilution) are averaged to, when the reading
# is not given outright: the product's specification judges the average, not any one trial.
TRIALS_AVERAGE_FIELD = "double_dilution_avg_mg_l"

CONTRACT_STATUSES = (
    "draft",
    "placed",
    "confirmed",
    "part_received",
    "received",
    "closed",
    "cancelled",
)

# Who the invoice is from. `from_supplier`: the supplier bills the buyer. `from_partner`: under the
# "partner buys on our quote" model, the partner who paid the supplier bills us to be reimbursed
# (Sophie's RUTF feedback). A reimbursement is a second money chain, not a second bill from the
# supplier, so the three-way match and the price check read `from_supplier` invoices only.
INVOICE_DIRECTIONS = ("from_supplier", "from_partner")

INVOICE_STATUSES = ("received", "queried", "approved", "part_paid", "paid", "rejected")

# The documents that certify what is in a consignment, as opposed to the ones
# that move it through a port. `shipment_without_certificate` and the order
# page's shipment documents column both read this, so they cannot disagree.
CERTIFICATE_KINDS = ("certificate_of_analysis", "certificate_of_conformity")

DOCUMENT_KINDS = (
    "purchase_order",
    "order_confirmation",
    "quotation",
    "pro_forma_invoice",
    "certificate_of_analysis",
    "certificate_of_conformity",
    "duty_exemption",
    "dispatch_note",
    "goods_received_note",
    "invoice",
    "proof_of_payment",
    "proof_of_delivery",
    "specification_sheet",
    "photo",
    "stock_report",
    # Import clearance. What a consignment needs to leave the port, and what
    # a clearing agent or customs will ask for -- each owed by somebody, which
    # is what `Shipment.required_documents` records.
    "airway_bill",
    "bill_of_lading",
    "packing_list",
    "commercial_invoice",
    "import_permit",
    "customs_declaration",
    # A national regulator's product registration (NAFDAC in Nigeria).
    "product_registration",
    "other",
)

# What each kind of document is CALLED, on every page that names one: the
# model's choices, the attach forms, the comparison's gap chips and actions,
# an order's landed table and what-we-owe list, the overview's quote gaps and
# the history. One map, so a document never goes by two names ("waiver
# document" on one page, "duty exemption" on the next).
DOCUMENT_KIND_LABELS = {kind: kind.replace("_", " ") for kind in DOCUMENT_KINDS}


def document_kind_label(kind) -> str:
    """A document kind as the pages name it: "duty_exemption" -> "duty exemption"."""
    kind = str(kind or "")
    return DOCUMENT_KIND_LABELS.get(kind) or kind.replace("_", " ")


def document_not_on_file(kind) -> str:
    """The chip a figure carries while the document it rests on is missing: "duty exemption not on file"."""
    return f"{document_kind_label(kind)} not on file"


def waived_duty(figure) -> str:
    """A nil duty that rests on a waiver, as every page shows it: "USD 0.00 (waiver)".

    The figure first (it is a figure, added into the landed cost), then what makes it
    nil; the document it rests on, when missing, is the one chip beside it
    (document_not_on_file). Never the bare word "waived" in place of the figure.
    """
    return f"{figure} (waiver)"


# What a document can be evidence FOR. Declared here, once, because three
# places need the same list: the model's foreign keys, the operation schema
# that accepts `<name>_id`, and the query that filters on it. It used to live
# in the repository with the schema restating it by hand, so a new target was
# two edits and a silent omission.
#
# Explicit foreign keys rather than a GenericForeignKey, even at this length.
# A document is not decoration here -- two derivations turn on one EXISTING
# (a claimed duty relief, a batch's conformity) -- so a row pointing at a
# deleted contract would silently un-evidence a figure. A generic relation
# gives up the database's help with exactly that, and gives up joining.
DOCUMENT_LINKS = (
    # sourcing: what a supplier sent, and what we sent them
    "quote",
    "tender",
    "award",
    # ordering and paying
    "contract",
    "shipment",
    "receipt",
    "invoice",
    "payment",
    # holding and handing out -- a worker's confirmation that stock arrived
    # is the same kind of fact as a goods received note, one step further on
    "distribution",
    "stock_count",
    # a photo or a screenshot of the message that shows stock missing, taken or damaged
    "stock_issue",
    # a photo of the cartons as they left or arrived, or the note signed for them
    "consignment",
    "supply_point",
    # the organisations and things themselves: a certification, a spec sheet, a
    # photograph of the product
    "supplier",
    "item",
    # a customs or clearing receipt, against the charge it evidences
    "charge",
    # the approver's letter or email, against the approval it records
    "approval",
)

# What it costs to land a consignment, paid to somebody other than the
# supplier: customs, a clearing agent, a haulier from the port, a warehouse.
# Who, other than the person deciding an award, has to agree to it: a
# technical partner confirming a product, a funder approving a use of funds,
# a regulator. And where that stands.
# What we owe a counterparty (models.Commitment): an answer to their
# question, or something we promised them.
COMMITMENT_KINDS = ("question", "promise")

APPROVAL_ROLES = ("technical", "funder", "regulatory")
APPROVAL_STATUSES = ("requested", "approved", "declined")

CHARGE_KINDS = ("customs_duty", "customs_fee", "clearing", "inland_freight", "storage", "other")

BASIS = ("included", "excluded", "not_specified")

# What the programme gives for the goods. `priced` is a purchase and the
# default. `in_kind` is a donation -- a donor still supplies, ships and is
# received from, but nobody pays for the goods. `bundled` is paid for out of
# something else, typically a partner's setup fee. Only a priced contract
# expects a unit price, an invoice or a landed cost.
CONSIDERATIONS = ("priced", "in_kind", "bundled")

# When a priced order is paid. `on_delivery` is the control three-way match
# was built for: pay for what arrived. `advance` is how a distributor who buys
# from manufacturers on our behalf is paid -- before any carton exists -- and
# paying it is the agreed terms, not a discrepancy.
PAYMENT_TERMS = ("on_delivery", "advance")

# Which level of a trade item is one full treatment course, if either is.
# Empty means "not a course, or nobody has said", and is the default.
ONE_COURSE_IS = ("", "base_unit", "pack")

# A durable item is held and moved but never consumed -- a dispenser, a
# scale -- so consumption-rate figures are refused for it rather than
# computed from nothing.
STOCK_CLASSES = ("consumable", "durable")

# What a commodity is, by kind. The codes are stored on `Commodity.category`
# and on what a supplier says it offers (`SupplierOffering.category`), so a
# supplier's offer can be matched to a program's product by kind.
COMMODITY_CATEGORIES = (
    ("therapeutic_food", "Therapeutic food (treats severe malnutrition)"),
    ("supplementary_food", "Supplementary food (treats moderate)"),
    ("oral_rehydration", "Oral rehydration"),
    ("micronutrient", "Micronutrient"),
    ("antibiotic", "Antibiotic"),
    ("antimalarial", "Antimalarial"),
    ("anthelmintic", "Anthelmintic"),
    ("diagnostic", "Diagnostic"),
    ("equipment", "Equipment"),
    ("consumable", "Consumable"),
)

# Who may see an open tender on the supplier marketplace. `public`: anyone,
# signed in or not. `private`: only organisations invited to it.
TENDER_VISIBILITIES = ("public", "private")

# The colours an organisation's own tender listing may wear, from the same
# family the marketplace's cards use. A fixed palette, so every listing stays
# legible on the white cards and the deep-purple header.
LISTING_HUES = (
    ("#3843d0", "Indigo"),
    ("#1c7ed6", "Blue"),
    ("#0c8599", "Teal"),
    ("#5c940d", "Green"),
    ("#e8590c", "Orange"),
    ("#d9480f", "Rust"),
    ("#c2255c", "Raspberry"),
    ("#7048e8", "Violet"),
)

# How a bid gets the goods to the buyer: delivered to one of the tender's
# places, or collected by the buyer from the supplier.
DELIVERY_MODES = ("delivered", "pickup")

# Who typed a quote in: the program team (from an email, a call, a PDF), or the
# supplier itself on the marketplace. Different evidence, so it is kept.
QUOTE_ENTERED_BY = ("program", "supplier")

# How a supplier came to be one of a program's: added by the program team, or
# by bidding on one of its tenders from the marketplace.
SUPPLIER_ORIGINS = ("program", "self_registered")

# What a supplier is to us. `donor` is the one that supplies in kind: a donor
# NGO ships, is received from and is followed up with like any supplier, but
# is never paid for the goods. Stored free-text on `Supplier.type` (no
# migration needed to widen it); the schema and the form both read this list.
SUPPLIER_TYPES = ("manufacturer", "distributor", "trader", "donor")


# Which rung of an item's unit ladder its kit components describe. A co-pack's
# components are what ONE CO-PACK holds (its base unit: 2 sachets + 10
# tablets); a chlorine test kit's are what ONE KIT holds (its pack: 50 reagent
# tablets for 50 tests). Stated per item, because nothing in a component list
# says which, and reading it the wrong way tender is off by the pack size.
COMPONENTS_PER = ("base", "pack")


def infer_components_per(components, *, pack_unit, base_per_pack) -> str:
    """The level to assume for components stored before the level was stated.

    The rule, used only by migration 0017 for rows that pre-date the field:
    the components describe the PACK when the item has a pack unit, more than
    one base unit to the pack, and at least one component quantity is a whole
    multiple of that pack size -- 50 reagent tablets in a kit of 50 tests is
    one per test, and nothing a single test holds comes in fifty. Otherwise
    they describe the base unit, which is what every kit written before this
    (the co-packs) meant. A new item is asked; this only guesses for old ones.
    """
    from decimal import Decimal, InvalidOperation

    if not pack_unit or not base_per_pack or int(base_per_pack) <= 1:
        return "base"
    pack = Decimal(int(base_per_pack))
    for component in components or []:
        try:
            quantity = Decimal(str(component.get("quantity")))
        except (InvalidOperation, TypeError, ValueError):
            continue
        if quantity > 0 and quantity % pack == 0:
            return "pack"
    return "base"


# Categories where a "course" is a thing: something dispensed to a patient
# over a number of days, so that sachets-per-day times days-per-course is a
# meaningful quantity. Equipment and consumables are not -- an infant scale
# is not administered over eight weeks -- so a missing ration table on one
# is not a gap, it is a category that has no such concept.
#
# Derived from the category rather than stored per commodity or guessed from
# the name: which categories have a course is a fact about the category. An
# UNSET category is still flagged, because a blank field is not evidence that
# a course does not apply, and staying quiet would hide a real gap on every
# commodity created before anyone filled it in.
_CATEGORIES_WITHOUT_A_COURSE = frozenset({"equipment", "consumable", "diagnostic"})


def course_applies_to_category(category) -> bool:
    """Whether a ration table is a meaningful thing for this category.

    Public because the catalogue page, the checks feed and the comparison all
    ask the same question, and a page that warns about a missing fact the
    feed does not consider missing is two answers to one question.
    """
    return (category or "") not in _CATEGORIES_WITHOUT_A_COURSE


# Incoterms 2020: who carries the freight, and who clears the import.
#
# The trade's own vocabulary for the two most expensive questions about a
# quote, and it was stored on every quote and contract while the landed cost
# ignored it. A supplier quoting DDP has stated that duties are theirs, as
# plainly as a buyer can be told; refusing to cost it because a separate
# `duties_basis` flag was left alone is a refusal this domain has no business
# making.
#
# Read from the SELLER's side, which is whose offer a quote is:
#   included -- the seller's price covers it
#   excluded -- the buyer pays it on top
#
# The split that matters most is DAP against DDP. They differ by import duty
# alone, that is routinely the largest single difference between two
# otherwise identical offers, and a buyer who reads them as the same thing
# has underpriced the cheaper one by exactly the duty. Ariel Foods quoting
# free-zone in the OES demo is this case, in the field.
#
# Deliberately NOT here: insurance. CIF and CIP oblige the seller to insure
# and the other nine do not, which is a real difference this table does not
# express -- because nothing in the domain costs insurance yet, and a column
# nothing reads is a claim nobody checks. Add it with its consumer.
INCOTERM_RESPONSIBILITY = {
    # Seller delivers to the named place AND clears the import. The only one.
    "DDP": ("included", "included"),
    # Seller pays carriage to the named place; the buyer clears the import.
    "DAP": ("included", "excluded"),
    "DPU": ("included", "excluded"),
    "CPT": ("included", "excluded"),
    "CIP": ("included", "excluded"),
    "CFR": ("included", "excluded"),
    "CIF": ("included", "excluded"),
    # The buyer takes over at origin and carries freight and import both.
    "EXW": ("excluded", "excluded"),
    "FCA": ("excluded", "excluded"),
    "FAS": ("excluded", "excluded"),
    "FOB": ("excluded", "excluded"),
}


def freight_and_duties_for_incoterm(incoterm) -> tuple[str | None, str | None]:
    """What an Incoterm says about freight and duties, or `(None, None)`.

    An Incoterm is written with the place it applies to -- "DAP Kano" -- so
    only the first word is the term. Anything outside the eleven is returned
    as no statement at all rather than guessed at: a term this function does
    not know is a term whose meaning it must not invent.
    """
    text = str(incoterm or "").strip()
    if not text:
        return (None, None)
    code = text.split()[0].upper().strip(".,")
    return INCOTERM_RESPONSIBILITY.get(code, (None, None))


# How import duties are handled for a procurement round: who imports, and who
# pays the duty. "" is "not settled", the default -- a tender that has not
# decided cannot have duty costed for it either way. Under the program's duty
# waiver (we import, duty-free) the duty is zero and nobody is asked for it;
# when we import and pay, the duty is our cost to estimate, never a supplier's
# question; delivered duty paid is the supplier's, as each quote states it.
DUTY_TERMS = ("", "buyer_waiver", "buyer_pays", "supplier_ddp")
DUTY_TERMS_LABELS = {
    "": "not chosen yet",
    "buyer_waiver": "we import under the duty waiver",
    "buyer_pays": "we import and pay the duty",
    "supplier_ddp": "the supplier delivers duty paid",
}
