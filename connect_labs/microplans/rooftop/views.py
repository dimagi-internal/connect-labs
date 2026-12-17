"""The CHC RoofTop WA Picker's page, ``/microplans/rooftop/``, and its JSON and CSV endpoints.

One page does every step: pick the program, the LLO and its opportunities in round order; start the
pull (``start``) and follow its progress (``status``); read the squares (``result``); pick on the map;
download (``export``). A pull belongs to the person who started it: the task's owner is kept beside its
id, and every endpoint that names a task checks it. The same person asking for the same rounds again
within a day gets the pull already made, unless they ask for fresh data.
"""

from __future__ import annotations

import csv
import io
import json

from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.cache import cache
from django.http import Http404, HttpResponse, JsonResponse
from django.views import View
from django.views.generic import TemplateView

from connect_labs.labs.context import get_org_data
from connect_labs.microplans.rooftop import export, select, upload

PULL_SECONDS = 24 * 60 * 60
MAX_ROUNDS = 8
MAX_UPLOADS = 10


def _owner_key(task_id: str) -> str:
    return f"rooftop:task:{task_id}"


def _pull_key(user_id: int, opportunity_ids: list[int], upload_ids: list[str] = ()) -> str:
    return (
        "rooftop:pull:"
        + str(user_id)
        + ":"
        + "-".join(str(i) for i in opportunity_ids)
        + "".join(":" + u for u in upload_ids)
    )


def _program_opportunities(request, program_id: int) -> list[dict]:
    """The program's opportunities this person holds, from their session's Connect data."""
    return [o for o in get_org_data(request).get("opportunities", []) if o.get("program") == program_id]


def _owned_task(request, task_id: str) -> dict:
    meta = cache.get(_owner_key(task_id))
    if not meta or meta.get("user_id") != request.user.id:
        raise Http404("No such pull.")
    return meta


def _result_of(task_id: str):
    from celery.result import AsyncResult

    task = AsyncResult(task_id)
    if task.state != "SUCCESS":
        return None
    result = task.result
    if isinstance(result, dict) and "squares" not in result:
        result = result.get("result")  # set_task_progress(is_complete=True) nests it
    return result if isinstance(result, dict) and "squares" in result else None


class RooftopPageView(LoginRequiredMixin, TemplateView):
    template_name = "microplans/rooftop.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        org_data = get_org_data(self.request)
        labs_context = getattr(self.request, "labs_context", {}) or {}
        orgs = {o.get("slug"): o.get("name") for o in org_data.get("organizations", []) if o.get("slug")}
        context["page_data"] = {
            "programs": [{"id": p.get("id"), "name": p.get("name")} for p in org_data.get("programs", [])],
            "opportunities": [
                {
                    "id": o.get("id"),
                    "name": o.get("name"),
                    "program": o.get("program"),
                    "organization": o.get("organization") or "",
                    "organization_name": orgs.get(o.get("organization")) or o.get("organization") or "",
                }
                for o in org_data.get("opportunities", [])
                if o.get("program")
            ],
            "program_id": labs_context.get("program_id"),
            "defaults": {
                "min_visits": select.DEFAULT_MIN_VISITS,
                "child_found_per_ward": select.DEFAULT_CHILD_FOUND_PER_WARD,
                "ncf_per_ward": select.DEFAULT_NCF_PER_WARD,
                "expected_visits": select.EXPECTED_VISITS,
            },
        }
        context["mapbox_token"] = settings.MAPBOX_TOKEN or ""
        return context


class RooftopUploadView(LoginRequiredMixin, View):
    """POST a work-area CSV (``file``) → ``{"upload_id", "name", "rows", "work_areas", "skipped", "wards"}``."""

    def post(self, request):
        f = request.FILES.get("file")
        if f is None:
            return JsonResponse({"error": "Choose a CSV file."}, status=400)
        if f.size > upload.MAX_BYTES:
            return JsonResponse({"error": f"{f.name} is larger than 20 MB."}, status=400)
        try:
            parsed = upload.parse(f.read(), f.name)
        except upload.UploadError as e:
            return JsonResponse({"error": str(e)}, status=400)
        return JsonResponse(
            {
                "upload_id": upload.store(request.user.id, parsed),
                "name": parsed["name"],
                "rows": parsed["rows"],
                "work_areas": len(parsed["work_areas"]),
                "skipped": parsed["skipped"],
                "wards": parsed["wards"],
            }
        )


class RooftopStartView(LoginRequiredMixin, View):
    """POST ``{"program_id", "rounds": [{"opportunity_id", "label"}], "uploads": [upload_id], "refresh"}``
    → ``{"task_id"}``. Rounds, uploaded files, or both."""

    def post(self, request):
        from connect_labs.microplans.rooftop.tasks import pull_rounds

        try:
            body = json.loads(request.body or b"{}")
            program_id = int(body.get("program_id"))
            rounds = [
                {"opportunity_id": int(r["opportunity_id"]), "label": str(r.get("label") or "")[:20]}
                for r in body.get("rounds") or []
            ]
            upload_ids = [str(u) for u in body.get("uploads") or []]
        except (TypeError, ValueError, KeyError):
            return JsonResponse({"error": "Pick a program and at least one opportunity."}, status=400)
        if len(rounds) > MAX_ROUNDS or not (rounds or upload_ids):
            return JsonResponse(
                {"error": f"Pick between 1 and {MAX_ROUNDS} opportunities, or add a work-area file."}, status=400
            )
        if len(upload_ids) > MAX_UPLOADS or len(set(upload_ids)) != len(upload_ids):
            return JsonResponse({"error": f"Add at most {MAX_UPLOADS} files, each once."}, status=400)
        if any(upload.load(request.user.id, u) is None for u in upload_ids):
            return JsonResponse({"error": "An uploaded file has expired: add it again."}, status=400)
        from connect_labs.microplans.access import workspace_simple_microplan_url

        if workspace_simple_microplan_url(program_id) is not None:
            return JsonResponse({"error": "This program makes its microplans in Simple Microplan only."}, status=400)
        ids = [r["opportunity_id"] for r in rounds]
        if len(set(ids)) != len(ids):
            return JsonResponse({"error": "An opportunity is listed twice."}, status=400)
        held = {o.get("id"): o for o in _program_opportunities(request, program_id)}
        missing = [i for i in ids if i not in held]
        if missing:
            return JsonResponse({"error": f"Not in this program, or not yours: {missing}"}, status=400)
        orgs = {held[i].get("organization") for i in ids}
        if len(orgs) > 1:
            return JsonResponse(
                {"error": "One analysis is for one LLO: these opportunities belong to several."}, status=400
            )
        for r in rounds:
            r["name"] = held[r["opportunity_id"]].get("name") or ""

        pull_key = _pull_key(request.user.id, ids, upload_ids)
        if not body.get("refresh"):
            earlier = cache.get(pull_key)
            if earlier and cache.get(_owner_key(earlier)):
                from celery.result import AsyncResult

                if AsyncResult(earlier).state not in ("FAILURE", "REVOKED"):
                    return JsonResponse({"task_id": earlier, "reused": True})
        task = pull_rounds.delay(request.user.id, rounds, bool(body.get("refresh")), uploads=upload_ids)
        cache.set(
            _owner_key(task.id), {"user_id": request.user.id, "program_id": program_id, "rounds": rounds}, PULL_SECONDS
        )
        cache.set(pull_key, task.id, PULL_SECONDS)
        return JsonResponse({"task_id": task.id, "reused": False})


class RooftopStatusView(LoginRequiredMixin, View):
    def get(self, request, task_id):
        from celery.result import AsyncResult

        from connect_labs.labs.analysis.sse_streaming import build_task_progress

        _owned_task(request, task_id)
        task = AsyncResult(task_id)
        progress = build_task_progress(task.state, task.info)
        progress.pop("result", None)  # the squares are read once, from ``result``
        return JsonResponse(progress)


class RooftopResultView(LoginRequiredMixin, View):
    def get(self, request, task_id):
        meta = _owned_task(request, task_id)
        result = _result_of(task_id)
        if result is None:
            return JsonResponse(
                {"error": "This pull has not finished, or has expired. Pull the data again."}, status=409
            )
        return JsonResponse({**result, "program_id": meta["program_id"]})


class RooftopExportView(LoginRequiredMixin, View):
    """POST ``{"keys": [...], "min_visits", "which": "connect"|"detail"}`` → CSV of the picked squares."""

    def post(self, request, task_id):
        _owned_task(request, task_id)
        result = _result_of(task_id)
        if result is None:
            return JsonResponse({"error": "This pull has expired. Pull the data again."}, status=409)
        try:
            body = json.loads(request.body or b"{}")
            keys = [str(k) for k in body.get("keys") or []]
            min_visits = int(body.get("min_visits", select.DEFAULT_MIN_VISITS))
        except (TypeError, ValueError):
            return JsonResponse({"error": "Bad request."}, status=400)
        if not keys:
            return JsonResponse({"error": "Nothing picked in the wards chosen."}, status=400)
        try:
            picked = export.picked_squares(result["squares"], keys)
        except export.PickError as e:
            return JsonResponse({"error": str(e)}, status=400)
        if body.get("which") == "detail":
            header, rows = export.detail_rows(picked, result["rounds"], min_visits)
            name = "rooftop_wa_pick_detail.csv"
        else:
            header, rows = export.connect_rows(picked)
            name = "rooftop_wa_pick_connect_upload.csv"
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=header)
        writer.writeheader()
        writer.writerows(rows)
        response = HttpResponse(buf.getvalue(), content_type="text/csv")
        response["Content-Disposition"] = f'attachment; filename="{name}"'
        return response
