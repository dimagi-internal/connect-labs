"""`--random-order-seed=N`: every test still runs, files stay whole, and the seed repeats the order."""

pytest_plugins = ["pytester"]

_ISOLATED = ("-p", "no:django", "-p", "no:cacheprovider", "-p", "no:logfire", "-v")


def _order(scratch_plugins, *args):
    result = scratch_plugins("connect_labs.testing.random_order").runpytest_subprocess(*args, *_ISOLATED)
    return [line.split(" ")[0] for line in result.outlines if line.endswith("%]")], result


def _files(pytester):
    for n in range(8):
        pytester.makepyfile(
            **{
                f"test_m{n}": (
                    "def test_a(): pass\ndef test_b(): pass\n"
                    "class TestC:\n    def test_c(self): pass\n    def test_d(self): pass\n"
                )
            }
        )


def _runs_of(names):
    return [name for i, name in enumerate(names) if i == 0 or names[i - 1] != name]


def test_a_seed_gives_another_order_and_the_same_one_every_time(scratch_plugins, pytester):
    _files(pytester)
    plain, _ = _order(scratch_plugins)
    first, result = _order(scratch_plugins, "--random-order-seed=7")
    again, _ = _order(scratch_plugins, "--random-order-seed=7")
    other, _ = _order(scratch_plugins, "--random-order-seed=8")
    assert len(plain) == 32 and sorted(first) == sorted(other) == sorted(plain)
    assert first == again
    assert len({tuple(plain), tuple(first), tuple(other)}) == 3
    result.stdout.fnmatch_lines(["random order: rerun it with --random-order-seed=7"])
    # A file is finished before the next one starts, and so is a class.
    assert len(_runs_of([t.split("::")[0] for t in first])) == 8
    in_a_class = _runs_of([t.rsplit("::", 1)[0] if "TestC" in t else t for t in first])
    assert len(in_a_class) == len(set(in_a_class))


def test_it_works_across_xdist_workers(scratch_plugins, pytester):
    _files(pytester)
    result = scratch_plugins("connect_labs.testing.random_order").runpytest_subprocess(
        "-n", "2", "--random-order-seed=7", *_ISOLATED
    )
    result.assert_outcomes(passed=32)
