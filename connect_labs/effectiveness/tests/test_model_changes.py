"""scripts/cea_models_changes.py: what a re-vendor changes, in the sync PR's words."""

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "cea_models_changes.py"
_spec = importlib.util.spec_from_file_location("cea_models_changes", SCRIPT)
changes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(changes)


def _spec_with(**inputs):
    return {
        "version": "x",
        "inputs": [{"key": k, "label": k.title(), "value": v, "type": "t", "where": "w"} for k, v in inputs.items()],
    }


def test_an_input_that_moves_is_named_with_both_values():
    lines = changes.input_changes(_spec_with(later=2.0, cost=10.0), _spec_with(later=1.5, cost=10.0))
    assert lines == ["- **Later** (`later`): 2 → **1.5**."]


def test_an_added_and_a_removed_input_are_said():
    lines = changes.input_changes(_spec_with(a=1.0), _spec_with(b=2.0))
    assert any("(`b`): new, 2" in line for line in lines) and any("(`a`): removed (was 1)" in line for line in lines)


def test_headline_moves_give_the_median_and_the_biggest():
    old = {"countries": {"NG": {"name": "Nigeria", "mbw": {"x": 26.2}}, "KE": {"name": "Kenya", "mbw": {"x": 10.0}}}}
    new = {"countries": {"NG": {"name": "Nigeria", "mbw": {"x": 15.5}}, "KE": {"name": "Kenya", "mbw": {"x": 10.0}}}}
    lines = changes.result_changes(old, new, "mbw")
    assert lines[0] == "- Headline multiple moves in 1 countries; median change -41%."
    assert lines[1] == "  - Nigeria: 26.2x → 15.5x (-41%)"
    assert changes.result_changes(old, old, "mbw") == []
