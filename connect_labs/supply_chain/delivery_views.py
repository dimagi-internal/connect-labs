"""Deliveries: every trip from a supplier to a store and on to each partner, with its photos (`deliveries.py`)."""

from __future__ import annotations

from datetime import date

from django.http import Http404
from django.urls import reverse

from connect_labs.supply_chain import deliveries
from connect_labs.supply_chain.api_views import _access, has_program_context
from connect_labs.supply_chain.form_views import OperationFormView
from connect_labs.supply_chain.fulfilment.forms import DocumentForm
from connect_labs.supply_chain.procurement.views import _Base


class DeliveriesView(_Base):
    """Who has their goods, who is waiting, what arrived short, and the photos that show it."""

    template_name = "supply_chain/deliveries.html"

    def get_context_data(self, **kwargs):
        from connect_labs.labs.models import LabsOrg
        from connect_labs.supply_chain.stock.services.issues import partner_by_point

        context = super().get_context_data(**kwargs)
        context["has_program_context"] = has_program_context(self.request)
        if not context["has_program_context"]:
            return context
        today = getattr(self.request, "supply_as_of", None) or date.today()
        points = {p["id"]: p for p in self.op("supply_point_list", include_inactive=True)}
        items = {i["id"]: i for i in self.op("item_list")}
        suppliers = {s["id"]: s["name"] for s in self.op("supplier_list")}
        contracts = {
            c["id"]: {**c, "supplier_name": suppliers.get(c["supplier_id"], "")} for c in self.op("contract_list")
        }
        documents = self.op("document_list")
        owner = partner_by_point(_access(self.request).program_id)
        names = dict(LabsOrg.objects.filter(pk__in={o for o in owner.values() if o}).values_list("pk", "name"))
        partner_of = {point: names.get(org) for point, org in owner.items() if org}

        supplier = deliveries.supplier_legs(
            self.op("shipment_list"), self.op("receipt_list"), contracts, points, items, documents, today
        )
        partner = deliveries.partner_legs(self.op("consignment_list"), points, partner_of, items, documents, today)
        context.update(supplier_legs=supplier, partner_legs=partner, roll=deliveries.roll_up(supplier, partner))
        return context


class ConsignmentPhotoView(OperationFormView):
    """A photo of a delivery to one of our places: the cartons leaving, or the cartons counted in."""

    operation = "document_attach"
    form_class = DocumentForm
    title = "Add a photo of this delivery"
    submit_label = "Add"
    footnote = "Over 12 MB, store it elsewhere and give a link."

    def consignment(self):
        found = _access(self.request).get_consignment(int(self.kwargs["consignment_id"]))
        if found is None:
            raise Http404(f"no delivery {self.kwargs['consignment_id']} in this program")
        return found

    def get_initial(self):
        return {**super().get_initial(), "kind": "photo"}

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        c = self.consignment()
        context["intro"] = (
            f"From {c.from_supply_point.name} to {c.to_supply_point.name}, sent {c.dispatched_on}. "
            "Use the title to say what the photo shows."
        )
        return context

    def fixed(self, **kwargs):
        return {"data": {"consignment_id": self.consignment().pk}}

    def breadcrumb(self, **kwargs):
        return [{"label": "Deliveries", "href": reverse("supply_chain:deliveries")}, {"label": self.title}]

    def cancel_href(self, **kwargs):
        return reverse("supply_chain:deliveries")

    def redirect_to(self, result):
        return reverse("supply_chain:deliveries")
