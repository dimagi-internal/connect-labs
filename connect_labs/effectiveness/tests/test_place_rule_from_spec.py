"""The KC risk-by-place rule is read from the vendored model (kc/spec.json ``place_rule``), not kept in Labs."""

from connect_labs.effectiveness import engine, place_risk


def test_the_vendored_spec_states_the_rule():
    rule = engine.spec("kc").get("place_rule")
    assert rule, "kc/spec.json has no place_rule: re-vendor connect-cea-models (#17 or later)"
    assert rule["model_sets"] == {"UGA": 0.096}
    assert rule["multiple"] == 4.0 and rule["per"] == 1000


def test_labs_reads_its_constants_from_the_spec():
    rule = engine.spec("kc")["place_rule"]
    assert place_risk.KC_RISK_MULTIPLE == rule["multiple"]
    assert place_risk.MODEL_SETS["kc"] == rule["model_sets"]
    assert place_risk.PLACE_RISK["kc"].reference == rule["reference"] == 32.5
    assert place_risk.PLACE_RISK["kc"].input == rule["input"]


def test_a_spec_without_the_rule_falls_back_to_the_owners_rule(monkeypatch):
    monkeypatch.setattr(engine, "spec", lambda model: {})
    rule = place_risk._kc_rule()
    assert rule["model_sets"] == {"UGA": 0.096} and rule["multiple"] == 4.0
