"""The CHC RoofTop WA Picker's one slow job: read every round of one LLO and work out the squares.

Run on the Celery worker because a whole opportunity's visits take longer than a web request may
(WA Revisit found the same on program 217). It runs as the person who asked, with their own Connect
token, so it reads exactly the opportunities Connect lets them read. Progress goes to the page through
``set_task_progress`` (``current_stage`` of ``total_stages``: two reads per round, then the squares).
"""

from __future__ import annotations

import logging

from config import celery_app
from connect_labs.utils.celery import set_task_progress

logger = logging.getLogger(__name__)

RING_DECIMALS = 7


def _ring(boundary) -> list | None:
    try:
        return [
            [round(float(p[0]), RING_DECIMALS), round(float(p[1]), RING_DECIMALS)] for p in boundary["coordinates"][0]
        ]
    except (TypeError, KeyError, IndexError, ValueError):
        return None


def page_payload(rounds: list[dict], built: dict) -> dict:
    """What the page draws: the rounds read and every square, neighbours as indexes into ``squares``."""
    squares = built["squares"]
    index = {s["key"]: i for i, s in enumerate(squares)}
    out = []
    for s in squares:
        out.append(
            {
                "key": s["key"],
                "slug": s["slug"],
                "ward": s["ward"],
                "ward_key": s["ward_key"],
                "lga": s["lga"],
                "state": s["state"],
                "group": s["group"],
                "lon": s["lon"],
                "lat": s["lat"],
                "ring": _ring(s.get("boundary")),
                "buildings": s["buildings"],
                "hsd": s["hsd"],
                "ncf": s["ncf"],
                "inaccessible": s["inaccessible"],
                "status": s["status"],
                "rounds": s["rounds"],
                "nbr": s["nbr"],
                "nb": [index[k] for k in s["neighbours"]],
            }
        )
    return {
        "rounds": [
            {
                k: r.get(k)
                for k in ("opportunity_id", "label", "name", "uploaded", "work_areas", "visits", "hsd", "ncf")
            }
            for r in rounds
        ],
        "square_m": built["square_m"],
        "neighbour_m": built["neighbour_m"],
        "unplaced": built["unplaced"],
        "squares": out,
    }


@celery_app.task(bind=True)
def pull_rounds(
    self, user_id: int, rounds: list[dict], refresh: bool = False, uploads: list[str] | None = None
) -> dict:
    """``rounds``: ``[{"opportunity_id", "label", "name"}, ...]`` in round order. ``uploads``: ids of
    work-area files this person uploaded (``upload.store``), added after the rounds with no visits."""
    from django.contrib.auth import get_user_model

    from connect_labs.labs.analysis.pipeline import AnalysisPipeline
    from connect_labs.labs.connect_tokens import ConnectTokenError, get_valid_access_token
    from connect_labs.microplans.rooftop import fetch, select, upload

    uploads = list(uploads or [])
    total = 2 * len(rounds) + len(uploads) + 1
    stage = 0

    def progress(message: str) -> None:
        nonlocal stage
        stage += 1
        set_task_progress(self, message, current_stage=stage, total_stages=total, stage_name=message)

    set_task_progress(self, "Starting…", current_stage=0, total_stages=total)
    pipeline = None
    if rounds:
        user = get_user_model().objects.get(pk=user_id)
        try:
            access_token = get_valid_access_token(user)
        except ConnectTokenError as e:
            raise RuntimeError(f"Connect sign-in needed: {e}") from e
        pipeline = AnalysisPipeline(access_token=access_token)

    read = []
    for rnd in rounds:
        opp = int(rnd["opportunity_id"])
        label = rnd.get("label") or ""
        progress(f"{label}: reading work areas (opportunity {opp})…")
        work_areas = fetch.fetch_work_areas(opp, pipeline=pipeline)
        progress(f"{label}: reading visits (opportunity {opp})…")
        visits = fetch.fetch_visits(opp, pipeline=pipeline, refresh=refresh)
        counts = select.count_visits(visits)
        read.append(
            {
                **rnd,
                "opportunity_id": opp,
                "work_areas": work_areas,
                "visit_counts": counts,
            }
        )

    for n, upload_id in enumerate(uploads, start=1):
        parsed = upload.load(user_id, upload_id)
        if parsed is None:
            raise RuntimeError("An uploaded file has expired (files are kept for a day): add it again.")
        progress(f"Adding {parsed['name']}…")
        read.append(
            {
                "opportunity_id": None,
                "label": f"CSV {n}",
                "name": parsed["name"],
                "uploaded": True,
                "work_areas": parsed["work_areas"],
                "visit_counts": {},
            }
        )

    progress("Merging rounds and checking neighbours…")
    built = select.build_squares(read)
    summary = [
        {
            "opportunity_id": r["opportunity_id"],
            "label": r.get("label"),
            "name": r.get("name"),
            "uploaded": bool(r.get("uploaded")),
            "work_areas": len(r["work_areas"]),
            "visits": sum(c["hsd"] + c["ncf"] for c in r["visit_counts"].values()),
            "hsd": sum(c["hsd"] for c in r["visit_counts"].values()),
            "ncf": sum(c["ncf"] for c in r["visit_counts"].values()),
        }
        for r in read
    ]
    # Returning is what marks the task done: marking it done first (set_task_progress with
    # is_complete) briefly leaves the payload nested in progress meta, and the page reads
    # the result in that moment.
    return page_payload(summary, built)
