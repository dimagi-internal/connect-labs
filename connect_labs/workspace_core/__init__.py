"""Forms and cases for custom screens: read a user's cases and submit real CommCare forms through
CommCare HQ's own web APIs, without Formplayer.

The rules
* ``direct.py``: what a screen may ask: the app's forms, one form's questions, a user's cases, checking
  answers, submitting.
* ``screen.py``: what one screen names in its own code, and holding it to that.
* ``search.py``: finding cases on HQ when there are too many to download, and running saved queries.
* ``caseload.py``: keeping a large caseload up to date from what changed.

The form engine
* ``contract.py``: compiles a released XForm into a `Contract`: what may be submitted.
* ``form.py``: runs a contract over answers and gives the submission.
* ``suite.py``: what the app asks before a form opens: a case, a search, a computed id.
* ``casedb.py``, ``values.py``, ``files.py``: cases, typed values and files as a form sees them.
* ``xpath.py``, ``xpath_lib.py``: CommCare's XPath.

The host
* ``source.py``: `Source`, everything the package asks of HQ. Labs' is ``commcare_screens/client.py``.
* ``cases.py``, ``errors.py``: the shape of a case, and what is refused.

The package imports nothing from Django, HQ or labs. Its tests compare it with commcare-core, the code
behind Web Apps and the mobile app: ``tests/oracle/README.md``.

The form engine and its tests come from Dimagi's CommCare HQ code, under the licence in ``LICENSE``.
"""
