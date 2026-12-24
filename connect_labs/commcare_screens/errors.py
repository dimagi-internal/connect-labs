"""A failed call to CommCare HQ, with the words a person is shown."""

from __future__ import annotations

from connect_labs.workspace_core.errors import SourceError

#: A form CommCare HQ never confirmed: it may have been saved.
SAVE_NOT_CONFIRMED = "SAVE_NOT_CONFIRMED"
NO_RELEASED_BUILD = "NO_RELEASED_BUILD"
#: HQ knows the person but won't let them use its mobile addresses in this project.
NOT_ALLOWED_BY_HQ = "NOT_ALLOWED_BY_HQ"

PLAIN = {
    SAVE_NOT_CONFIRMED: (
        "CommCare HQ didn't confirm this, so it may already be saved. Look for it before you send it again."
    ),
    NO_RELEASED_BUILD: "CommCare HQ has no released build of this app, so it can't be run yet.",
    NOT_ALLOWED_BY_HQ: (
        "CommCare HQ didn't let this account in. Its role in the project needs the “Mobile App Access” permission, "
        "which a project admin can give it."
    ),
}


class HQError(SourceError):
    """CommCare HQ refused, failed or couldn't be reached. Its message is always safe to show and to log: never
    HQ's own words, which can quote people's names. ``status`` is None when HQ gave no answer."""

    def __init__(self, message: str = "", *, status: int | None = None, code: str = ""):
        if status == 403 and not code:
            code = NOT_ALLOWED_BY_HQ
        self.status = status
        self.code = code
        super().__init__(message or PLAIN.get(code) or self._from_status(status))

    @staticmethod
    def _from_status(status: int | None) -> str:
        if status is None:
            return "Couldn't reach CommCare HQ. Check your connection and try again."
        if status >= 500:
            return f"CommCare HQ had a problem (HTTP {status}). Please try again in a moment."
        if status == 401:
            return "CommCare HQ didn't accept this sign-in (HTTP 401)."
        return f"CommCare HQ refused the request (HTTP {status})."

    @property
    def retryable(self) -> bool:
        return self.code != SAVE_NOT_CONFIRMED and (self.status is None or self.status >= 500)
