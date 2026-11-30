"""The storage choice a person reads must describe what the code does with their rows."""

from connect_labs.hqdata.models import HQProject


def test_live_label_does_not_promise_an_expiry_nothing_performs():
    # Nothing expires a live project's forms and cases; only deleting the project purges them.
    # If a retention window is ever built for live projects, change this label with it.
    label = dict(HQProject.STORAGE_CHOICES)[HQProject.STORAGE_LIVE]
    assert "briefly" not in label
    assert "until the project is removed" in label
