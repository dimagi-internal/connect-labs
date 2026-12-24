"""What the direct path refuses, and why."""

FORM_NOT_DIRECT = "FORM_NOT_DIRECT"
CONTRACT_CHANGED = "CONTRACT_CHANGED"
CASE_NOT_YOURS = "CASE_NOT_YOURS"
FORM_UNKNOWN = "FORM_UNKNOWN"
FORM_HIDDEN = "FORM_HIDDEN"
NOT_DECLARED = "NOT_DECLARED"


class InvalidInput(ValueError):
    """A request this path refuses; ``code`` is the API's error code, or "" for a plain bad request (HTTP 400)."""

    def __init__(self, message: str, error_code: str = ""):
        super().__init__(message)
        self.message = message
        self.code = error_code


class SourceError(RuntimeError):
    """The build or the case data couldn't be read (HTTP 502-ish; never the browser's fault)."""
