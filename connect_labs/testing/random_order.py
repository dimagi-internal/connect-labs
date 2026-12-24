"""``pytest --random-order-seed=N``: run the suite in another order.

A test that passes only after (or only before) another one is broken on the day
a file is added, a shard is rebalanced or a colleague runs it alone. CI runs the
suite in a new order every night, seeded by the run id, so that dependence shows
up there.

Files are shuffled, then the classes and functions inside each file, then the
tests inside each class. A file's tests stay together, so a module- or
class-scoped fixture is still built once. pytest-django's own grouping (database
tests before transactional ones) is applied after this and still holds. Every
xdist worker computes the same order from the same seed, which xdist requires.

The seed is printed in the header; the same seed and the same selection of tests
(``--shard`` included) give the same order again.
"""

import random
from itertools import groupby

import pytest


def pytest_addoption(parser):
    parser.addoption(
        "--random-order-seed",
        type=int,
        default=None,
        help="Shuffle the tests, reproducibly: files, then what is in each file.",
    )


def pytest_report_header(config):
    seed = config.getoption("--random-order-seed")
    if seed is not None:
        return f"random order: rerun it with --random-order-seed={seed}"


def shuffled(items, seed: int, levels) -> list:
    """``items`` with the groups of each level (a key function) shuffled, outermost first."""
    rng = random.Random(seed)

    def shuffle(members, keys):
        if not keys:
            return members
        groups = [list(group) for _, group in groupby(members, key=keys[0])]
        rng.shuffle(groups)
        return [item for group in groups for item in shuffle(group, keys[1:])]

    return shuffle(list(items), list(levels))


def _file(item):
    return item.nodeid.split("::", 1)[0]


def _class_or_function(item):
    return item.nodeid.split("::")[1]


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_collection_modifyitems(config, items):
    # A wrapper runs before every other plugin's reordering, so theirs has the last word.
    seed = config.getoption("--random-order-seed")
    if seed is not None:
        items[:] = shuffled(items, seed, [_file, _class_or_function, lambda item: item.nodeid])
    return (yield)
