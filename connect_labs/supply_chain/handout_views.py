"""Hand-outs: every bag a store gave a field worker, with both sides of the handover (`handouts.py`)."""

from __future__ import annotations

from connect_labs.supply_chain import handouts
from connect_labs.supply_chain.api_views import _access, has_program_context
from connect_labs.supply_chain.procurement.views import _Base

# Enough for a campaign's worth of hand-outs. The operation's own ceiling is 1,000.
RUNS = 1000
# One store's hand-out of one day each. The rest are a click away: a long programme has a year of them.
SHOWN = 12


class HandoutsView(_Base):
    template_name = "supply_chain/handouts.html"

    def get_context_data(self, **kwargs):
        from connect_labs.labs.models import LabsOrg
        from connect_labs.supply_chain.stock.services.issues import partner_by_point

        context = super().get_context_data(**kwargs)
        context["has_program_context"] = has_program_context(self.request)
        if not context["has_program_context"]:
            return context
        as_of = getattr(self.request, "supply_as_of", None)
        points = {p["id"]: p for p in self.op("supply_point_list", include_inactive=True)}
        items = {str(i["id"]): i for i in self.op("item_list")}
        names = {c["slug"]: c["name"] for c in self.op("commodity_list")}
        # A trade item's own name carries its pack ("box of 100"); a worker is handed the product.
        names |= {pk: names.get(i.get("commodity_slug")) or i["name"] for pk, i in items.items()}
        owner = partner_by_point(_access(self.request).program_id)
        org_names = dict(LabsOrg.objects.filter(pk__in={o for o in owner.values() if o}).values_list("pk", "name"))

        runs = [
            r
            for r in self.op("distribution_list", limit=RUNS)
            if as_of is None or (r["distributed_on"] or "") <= as_of.isoformat()
        ]
        stores = {r["supply_point_id"] for r in runs}
        partners = sorted(
            {(owner[s], org_names[owner[s]]) for s in stores if owner.get(s) in org_names}, key=lambda p: p[1].lower()
        )
        chosen = self.request.GET.get("llo") or ""
        chosen = int(chosen) if chosen.isdigit() and int(chosen) in dict(partners) else None
        if chosen is not None:
            runs = [r for r in runs if owner.get(r["supply_point_id"]) == chosen]

        receivers = {line["to_supply_point_id"] for r in runs for line in r["lines"]}
        when = {"as_of": as_of.isoformat()} if as_of else {}
        stock = {
            product: [
                row
                for row in self.op("worker_stock", item_id=int(product), **when)["workers"]
                if row["supply_point_id"] in receivers
            ]
            for product in {str(line["item_id"]) for r in runs for line in r["lines"] if line.get("item_id")}
        }
        found = handouts.bags(runs, points, names, {s: org_names.get(o) for s, o in owner.items() if o})
        every = bool(self.request.GET.get("all"))
        context.update(
            totals=handouts.totals(runs, stock, names),
            bags=found if every else found[:SHOWN],
            hidden=0 if every else max(0, len(found) - SHOWN),
            partners=partners,
            chosen=chosen,
        )
        return context
