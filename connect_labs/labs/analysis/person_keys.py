"""Match people across visit forms without sending their name or phone number anywhere.

Two pipeline transforms, `person_name_key` and `person_phone_key`. Each tidies the value the way
the KC location reports do, then returns a keyed hash of it, so a page can tell that two forms
name the same mother but never receives who she is. The hash is made in SQL, so the raw value does
not leave the database and is not written to the computed visit cache.

The salt is derived from SECRET_KEY for this one purpose. It is there so that a key cannot be
looked up by hashing every possible phone number. It is in the SQL Labs runs, so every place that
shows that SQL to someone goes through `hide_salt` first: SQL copied from a preview still matches a
person within its own result, but its keys are not the keys a page receives.
"""

import hashlib
import re

from django.utils.crypto import salted_hmac

KEY_LENGTH = 24
HIDDEN_SALT = "salt-hidden"
_NO_NAME = ("", "none", "nan")


def _salt() -> str:
    return salted_hmac("labs.analysis.person_keys.v1", "salt", algorithm="sha256").hexdigest()


def hide_salt(shown):
    """The same SQL text, or dict or list of it, with the salt replaced by a placeholder."""
    if isinstance(shown, str):
        return shown.replace(_salt(), HIDDEN_SALT)
    if isinstance(shown, dict):
        return {k: hide_salt(v) for k, v in shown.items()}
    if isinstance(shown, (list, tuple)):
        return type(shown)(hide_salt(v) for v in shown)
    return shown


def _key(kind: str, tidy: str) -> str:
    return hashlib.sha256(f"{_salt()}:{kind}:{tidy}".encode()).hexdigest()[:KEY_LENGTH]


def person_name_key(x):
    """Letters and spaces only, lower case. No usable name: None."""
    tidy = re.sub(r"[^a-z ]", "", str(x if x is not None else "").lower()).strip(" ")
    return None if tidy in _NO_NAME else _key("name", tidy)


def person_phone_key(x):
    """The last nine digits, so +256..., 0... and the bare number agree. No digits: None."""
    tidy = re.sub(r"[^0-9]", "", str(x if x is not None else ""))[-9:]
    return _key("phone", tidy) if tidy else None


def person_key_sql(transform, value_expr: str) -> str | None:
    """The SQL for one of the two transforms above, or None for any other transform."""
    if transform is person_name_key:
        kind = "name"
        tidy = f"btrim(regexp_replace(lower(({value_expr})::text), '[^a-z ]', '', 'g'))"
        missing = ", ".join(f"'{v}'" for v in _NO_NAME)
    elif transform is person_phone_key:
        kind = "phone"
        tidy = f"right(regexp_replace(({value_expr})::text, '[^0-9]', '', 'g'), 9)"
        missing = "''"
    else:
        return None
    hashed = f"left(encode(sha256(convert_to('{_salt()}:{kind}:' || {tidy}, 'UTF8')), 'hex'), {KEY_LENGTH})"
    return f"CASE WHEN {tidy} NOT IN ({missing}) THEN {hashed} END"
