"""The Data page's own API, as whoever's browser session this is: no MCP token needed.

``LabsPage`` answers the calls the harness makes of ``LabsMCP`` (``query``, ``call`` of
``data_describe`` / ``data_query``), so ground truth can come from either. The session is a
Playwright storage state (``driver.SESSION_FILE``, or ``LABS_EVAL_SESSION``).
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from .suite import LABS

_CSRF = re.compile(r'csrf: "([^"]+)"')
_PATHS = {"data_describe": "describe/", "data_query": "query/", "data_explain": "explain/"}


class PageError(RuntimeError):
    pass


@dataclass
class Answer:
    status: int
    data: dict
    seconds: float

    @property
    def ok(self) -> bool:
        return self.status == 200


class LabsPage:
    def __init__(self, session_file: Path, url: str = LABS, timeout: float = 100.0):
        host = url.split("//", 1)[1]
        try:
            cookies = json.loads(Path(session_file).read_text()).get("cookies", [])
        except OSError as e:
            raise PageError(f"no labs session at {session_file}") from e
        jar = {c["name"]: c["value"] for c in cookies if c.get("domain", "").lstrip(".") == host}
        self._http = httpx.Client(base_url=url, timeout=timeout, follow_redirects=True, cookies=jar)
        page = self._http.get("/labs/data/")
        token = _CSRF.search(page.text)
        if page.status_code != 200 or "/labs/data" not in str(page.url) or not token:
            raise PageError("the labs session has expired: sign in again")
        self._headers = {"X-CSRFToken": token.group(1), "Referer": f"{url}/labs/data/"}
        options = re.search(r'id="labsdata-options"[^>]*>(.*?)</script>', page.text, re.S)
        self.opportunity_ids = (
            {int(o["id"]) for o in json.loads(options.group(1))["opportunities"]} if options else set()
        )

    def post(self, path: str, body: dict) -> Answer:
        started = time.monotonic()
        r = self._http.post(f"/labs/data/api/{path}", json=body, headers=self._headers)
        seconds = round(time.monotonic() - started, 2)
        try:
            data = r.json()
        except ValueError:
            data = {"error": f"http_{r.status_code}", "message": "not JSON"}
        return Answer(r.status_code, data, seconds)

    def call(self, name: str, arguments: dict | None = None) -> dict:
        got = self.post(_PATHS[name], arguments or {})
        if not got.ok:
            raise PageError(f"{name}: {got.data.get('error')}: {got.data.get('message')}")
        return got.data

    def query(self, sql: str, opportunity_ids: list[int], max_rows: int = 1000, workflow: dict | None = None) -> dict:
        chosen = {"workflow": workflow} if workflow else {"opportunity_ids": opportunity_ids}
        return self.call("data_query", {**chosen, "sql": sql, "max_rows": max_rows})
