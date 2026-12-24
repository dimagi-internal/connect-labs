"""What the package asks of CommCare HQ, and nothing else: `Source`.

A host implements `Source` once, for one signed-in user on one released build. Labs' is
``commcare_screens/client.py`` (``HQClient``), over HQ's own web APIs:

=================  ==================================================================
``cases``          ``phone/restore/``: the user's own cases
``owners``         ``phone/restore/``: whose cases those are
``outside``        ``phone/restore/``: lookup tables, places, groups
``search``         ``phone/search/``: remote search and saved queries
``form_search``    ``phone/search/<app>/``, ``phone/case_fixture/<app>/``: a form's own search step
``claim``          ``phone/claim-case/``
``submit``         ``receiver/secure/<app>/``: the only way to write
the build's files  ``apps/download/<build>/``
=================  ==================================================================

The host decides who the user is. Nothing here takes a user, project or build from a caller.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Protocol

from .files import File
from .search import SearchSource


class Cases(Protocol):
    """Who the user is, and the cases their restore holds. A case is a dict: ``case_id``,
    ``case_type``, ``case_name``, ``owner_id``, ``properties``, ``index``, ``closed``."""

    user_id: str
    username: str

    def case(self, case_id: str) -> dict | None: ...

    def find(self, case_id=None, case_type=None, closed=None, owner_id=None, index=None) -> list[dict]:
        """Those that match everything given, always in the same order. ``index``: ``(identifier or
        None, the case it points at)``."""
        ...

    def lend(self, cases: list[dict]) -> None:
        """Count these as the user's from now on: cases about to be claimed for them."""
        ...


@dataclass
class Submitted:
    accepted: bool
    message: str = ""


class Source(SearchSource, Protocol):
    """Everything the package reads or writes, for one user on one released build."""

    #: Identifies the build (the contract cache key). A build never changes.
    build_key: str

    def suite_xml(self) -> bytes: ...

    def xform(self, location: str) -> bytes: ...

    def strings(self, language: str) -> dict[str, str]:
        """The app's own texts, by id."""
        ...

    def cases(self) -> Cases: ...

    def user_data(self) -> dict[str, str]: ...

    def outside(self, address: str) -> ET.Element | None:
        """What restore sends the user's device under an address (``jr://fixture/item-list:towns``)."""
        ...

    def fetch(self, address: str, params: list[tuple[str, str]]) -> str | None:
        """What a web address the form's design names answers, or None when it gives no answer. A host
        that calls no such address raises `errors.InvalidInput`."""
        ...

    def form_search(self, project: str, route: str, app: str, params: dict[str, list[str]]) -> ET.Element:
        """The search a form opens from, as HQ's ``phone/<route>/`` answers it: ``<results>`` of cases."""
        ...

    def claim(self, case_ids: list[str]) -> None:
        """Make cases found by a search the user's, as Web Apps does when one is opened."""
        ...

    def submit(self, xml: bytes, attachments: dict[str, File]) -> Submitted: ...
