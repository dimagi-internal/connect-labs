"""The application coach streams LLM markdown into the respond page. marked does
not sanitize, so its HTML must pass through DOMPurify before innerHTML, and error
strings must go in as text. (A JS-side behaviour: pinned here at the source.)"""

import re
from pathlib import Path

from django.conf import settings

TEMPLATE = Path(settings.APPS_DIR) / "templates" / "solicitations" / "respond.html"


def _source():
    return TEMPLATE.read_text()


def test_dompurify_loads_before_the_coach_script():
    src = _source()
    purify = src.index("dompurify@3.1.6/dist/purify.min.js")
    assert purify < src.index("marked@12.0.0/marked.min.js")
    assert purify < src.index("DOMPurify.sanitize(")


def test_no_unsanitized_html_reaches_innerhtml():
    src = _source()
    # marked output is never assigned straight to innerHTML ...
    assert not re.search(r"innerHTML\s*=\s*\(?\s*typeof marked", src)
    assert not re.search(r"innerHTML\s*=[^;]*marked\.parse", src)
    # ... and no server/network error text is concatenated into markup.
    assert not re.search(r"innerHTML\s*=[^;]*evt\.error", src)
    assert not re.search(r"innerHTML\s*=[^;]*err\.message", src)
    assert "el.innerHTML = DOMPurify.sanitize(html);" in src
