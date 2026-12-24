"""Files sent with a form: what a question takes, what is stored, and under which name."""

import pytest

from .. import contract, files
from .oracle.features import FILES
from .oracle.forms import ask, form
from .test_form import fill as run


def _file(name, content=None, size=None):
    content = FILES["house.png"] if content is None else content
    return files.File(name, len(content) if size is None else size, content[:1024], content)


def _upload(media, extra=""):
    return ask("/data/f", "upload").replace("<upload ", f'<upload mediatype="{media}" {extra} ')


FORM = form("<f/><g/><seen/>", "/data/f | binary |\n/data/g | binary |\n/data/seen | | calculate=\"/data/f != ''\"",
            _upload("image/*") + ask("/data/g", "upload"))  # fmt: skip


def test_the_form_names_the_file_by_a_new_id_and_the_file_goes_with_it():
    f = run(FORM, {"f": {"file": "mine"}}, files={"mine": _file("My Holiday.PNG")})
    ((name, stored),) = f.attachments().items()
    assert contract.UUID_RE.match(name) and name.endswith(".png")
    assert f.root.child("f").text == name and f.root.child("seen").text == "1"
    assert stored.body == FILES["house.png"] and stored.content_type == "image/png"


def _refused(answers, **sent):
    with pytest.raises(contract.ContractError) as refused:
        run(FORM, answers, files=sent)
    return refused.value.errors


@pytest.mark.parametrize("file,why", [
    (_file("a.gif"), "jpg, jpeg, png"),
    (_file("a"), "type"),
    (_file("png"), "type"),
    (_file("a.png", b"<script>alert(1)</script>"), "content"),
    (_file("a.png", b""), "empty"),
    (_file("a.png", size=files.MAX_FILE + 1), "4 MB"),
])  # fmt: skip
def test_a_file_the_question_does_not_take_is_refused(file, why):
    assert why in _refused({"f": {"file": "x"}}, x=file)["f"]


def test_every_file_answers_one_question():
    assert "no file" in _refused({"f": {"file": "x"}})["f"]
    assert "another question" in _refused({"f": {"file": "x"}, "g": {"file": "x"}}, x=_file("a.png"))["g"]
    assert "no answer" in _refused({}, x=_file("a.png"))["x"]
    for odd in ("x", {"file": "x", "as": "y"}, {"file": 3}, ["x"], True):
        assert "f" in _refused({"f": odd})


def test_a_check_takes_an_answer_before_its_file_is_sent():
    c = contract.compile_xform(FORM)
    f = run(FORM, {}, files=None)
    out = f.check({"f": {"file": "x"}})
    assert out["errors"] == {} and out["questions"]["f"]["value"] == "x"
    assert c.describe()["questions"][0]["takes"] == ["jpg", "jpeg", "png"]


def test_what_a_question_takes_is_hqs_own_list():
    assert files.accepted("image/*", signature=True)[-1] == "pdf"
    assert "mp4" in files.accepted("video/*") and "mp4" not in files.accepted("audio/*")
    assert set(files.accepted("image/*,video/*")) == {*files.EXTENSIONS["image/*"], *files.EXTENSIONS["video/*"]}
    assert set(files.accepted("")) == set(files._TYPES)


def test_an_uploaded_page_is_stored_as_text():
    assert _file("a.html", b"<html>").content_type == "text/plain"
