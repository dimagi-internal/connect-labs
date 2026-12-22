"""The ERROR-line counters (infra/labs-observe-pipeline.yml) match the lines each tier writes.

A metric filter whose pattern fits no line fails silently: its metric stays empty, which reads as
"no errors". canopy-web's and the worker's both did, because every tier logs in its own shape.
"""

import fnmatch
import logging
import pathlib
import re

import yaml
from celery.app.defaults import DEFAULT_PROCESS_LOG_FMT
from django.conf import settings

TEMPLATE = pathlib.Path(__file__).resolve().parents[3] / "infra" / "labs-observe-pipeline.yml"


class _Loader(yaml.SafeLoader):
    """CloudFormation's short tags (!Ref, !Sub, ...) read as None."""


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _filter(resource):
    return yaml.load(TEMPLATE.read_text(), Loader=_Loader)["Resources"][resource]["Properties"]


def _line(fmt, level):
    record = logging.LogRecord("connect_labs.pulse", level, "x.py", 1, "it broke", None, None)
    record.processName = "ForkPoolWorker-4"
    return logging.Formatter(fmt).format(record)


def test_the_worker_counter_matches_celerys_error_lines():
    # Celery's own format is in force: setting another one means changing the filter with it.
    assert not hasattr(settings, "CELERY_WORKER_LOG_FORMAT")

    head = re.fullmatch(r'\[head="(.+)", \.\.\.\]', _filter("WorkerErrorLines")["FilterPattern"]).group(1)

    def counted(level):
        # CloudWatch reads a bracketed run as one field, without its brackets.
        field = re.match(r"\[([^\]]*)\]", _line(DEFAULT_PROCESS_LOG_FMT, level)).group(1)
        return fnmatch.fnmatchcase(field, head)

    assert counted(logging.ERROR)
    assert not counted(logging.INFO)
    assert not counted(logging.WARNING)


def test_the_web_counter_matches_the_verbose_formatter():
    assert _filter("WebErrorLines")["FilterPattern"] == '[level="ERROR", date, time, logger, ...]'

    level, _date, _time, logger, *_ = _line(settings.LOGGING["formatters"]["verbose"]["format"], logging.ERROR).split()

    assert (level, logger) == ("ERROR", "connect_labs.pulse")


def test_the_json_tiers_are_counted_by_their_own_field_names():
    assert _filter("CanopyWebErrorLines")["FilterPattern"] == '{ $.severity = "ERROR" && $.logger = * }'
    assert _filter("AceWebErrorLines")["FilterPattern"] == '{ $.level = "ERROR" && $.name = * }'
