"""Link each level-3 boundary to the level-2 row the area picker shows above it.

The picker narrows a level's children by ``parent_boundary_id`` (exact, indexed),
so a level-3 row with no parent link is never offered when someone drills down
from a district: a whole layer is loaded and invisible. geoBoundaries publishes
each level standalone, so ``load_boundaries <ISO> --levels 3`` leaves the link
empty. ``link_admin_parents`` cannot fill it: it links levels 1 and 2 of the
targeting source only.

The parent is matched against the level-2 rows **the merged picker shows**. Where
a country's level 2 comes from more than one provider the picker keeps one per
name in ``LABS_PROVIDER_PREFERENCE`` order (geopode before geoBoundaries), so a
link to the other provider's twin would still be invisible. The level-2 source is
therefore the most-preferred one the country has, whatever source the child came
from. Containment uses the child's representative point; where no level-2
polygon contains it (borders of different vintages), the largest overlap wins.

``extra.parent_names`` is filled as well ({level1, level2}), which is what the
picker and search results print as "Region › District".

Idempotent: only rows without a link are touched unless ``--relink``.

    python manage.py link_level3_parents --iso KEN,ETH
    python manage.py link_level3_parents --iso KEN --dry-run
"""

from __future__ import annotations

from django.core.management.base import BaseCommand

from connect_labs.labs.admin_boundaries.models import AdminBoundary
from connect_labs.microplans.core.admin_boundaries import LABS_PROVIDER_PREFERENCE


def parent_source(sources: set[str]) -> str | None:
    """The level-2 provider the merged picker would show for a country."""
    for name in LABS_PROVIDER_PREFERENCE:
        if name in sources:
            return name
    return sorted(sources)[0] if sources else None


def _match(child, parents):
    point = child.geometry.point_on_surface
    hit = parents.filter(geometry__contains=point).first()
    if hit is not None:
        return hit, False
    best, best_area = None, 0.0
    for candidate in parents.filter(geometry__intersects=child.geometry):
        area = candidate.geometry.intersection(child.geometry).area
        if area > best_area:
            best, best_area = candidate, area
    return best, best is not None


class Command(BaseCommand):
    help = "Link level-3 boundaries to the level-2 row the area picker shows (geometry containment)."

    def add_arguments(self, parser):
        parser.add_argument("--iso", required=True, help="Comma-separated ISO-3 codes")
        parser.add_argument("--relink", action="store_true", help="Recompute links that are already set")
        parser.add_argument("--dry-run", action="store_true", help="Report what would change, write nothing")

    def handle(self, *args, **opts):
        codes = [c.strip().upper() for c in opts["iso"].split(",") if c.strip()]
        for iso in codes:
            self._link(iso, relink=opts["relink"], dry_run=opts["dry_run"])

    def _link(self, iso: str, *, relink: bool, dry_run: bool) -> None:
        sources = set(
            AdminBoundary.objects.filter(iso_code=iso, admin_level=2).values_list("source", flat=True).distinct()
        )
        src = parent_source(sources)
        if src is None:
            self.stdout.write(f"{iso}: no level-2 rows to link to; skipped")
            return
        parents = AdminBoundary.objects.filter(iso_code=iso, admin_level=2, source=src)
        level1 = dict(AdminBoundary.objects.filter(iso_code=iso, admin_level=1).values_list("boundary_id", "name"))
        children = AdminBoundary.objects.filter(iso_code=iso, admin_level=3)
        if not relink:
            children = children.filter(parent_boundary_id="")

        linked = by_overlap = 0
        unmatched: list[str] = []
        for child in children.iterator(chunk_size=200):
            parent, overlap = _match(child, parents)
            if parent is None:
                unmatched.append(child.name)
                continue
            linked += 1
            by_overlap += int(overlap)
            if dry_run:
                continue
            extra = dict(child.extra or {})
            names = {"level1": level1.get(parent.parent_boundary_id, ""), "level2": parent.name}
            extra["parent_names"] = {k: v for k, v in names.items() if v}
            child.parent_boundary_id = parent.boundary_id
            child.extra = extra
            child.save(update_fields=["parent_boundary_id", "extra"])

        verb = "would link" if dry_run else "linked"
        self.stdout.write(
            f"{iso}: {verb} {linked} level-3 rows to {src} level 2 ({by_overlap} by largest overlap); "
            f"{len(unmatched)} without a parent{': ' + ', '.join(unmatched[:10]) if unmatched else ''}"
        )
