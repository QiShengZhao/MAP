"""engine/playbook.py：Playbook DSL 加载器/校验器。

样例剧本取自 docs/phase2/dev/agent.md §4.3，逐字段核对加载结果；
缺字段/枚举拼写错误的用例对应引擎不变量第 2 条（CI 会拦的那条）。
"""
import pytest

from agent.engine.contracts import ContractError
from agent.engine.playbook import (load_playbook_file, load_playbook_yaml,
                                 load_playbooks_dir, playbook_from_dict)

VALID_YAML = """
id: commerce.pricing.margin_recovery
version: 3
domain: commerce

trigger:
  signal: commerce.supplier_landed_cost
  condition: "margin < 0.2"

activation_lag: 0s
observation_window: 7d
attribution: holdout

candidate_actions:
  - tool: commerce.pricing.set
    version: 1
    param_space: { delta_pct: [-10, 15] }

expected_effect:
  signal: commerce.gross_margin
  direction: up
  min_delta: 0.02

guards:
  - "price_cents >= cost_cents * 1.1"
  - "abs(delta_pct) <= 20"

rollback:
  tool: commerce.pricing.set
  params: { price_cents: "$previous" }
"""


def test_loads_valid_playbook_matching_doc_example():
    pb = load_playbook_yaml(VALID_YAML)
    assert pb.id == "commerce.pricing.margin_recovery"
    assert pb.version == 3
    assert pb.domain == "commerce"
    assert pb.trigger.signal == "commerce.supplier_landed_cost"
    assert pb.activation_lag == "0s"
    assert pb.observation_window == "7d"
    assert pb.attribution == "holdout"
    assert len(pb.candidate_actions) == 1
    assert pb.candidate_actions[0].tool == "commerce.pricing.set"
    assert pb.candidate_actions[0].param_space == {"delta_pct": [-10, 15]}
    assert pb.expected_effect.signal == "commerce.gross_margin"
    assert pb.expected_effect.direction == "up"
    assert pb.expected_effect.min_delta == 0.02
    assert len(pb.guards) == 2
    assert pb.rollback.tool == "commerce.pricing.set"
    assert pb.rollback.params == {"price_cents": "$previous"}
    # settle_offset_seconds = activation_lag + observation_window
    assert pb.settle_offset_seconds == 7 * 86400


def test_check_guards_evaluates_against_variables():
    pb = load_playbook_yaml(VALID_YAML)
    ok_vars = {"price_cents": 1200, "cost_cents": 1000, "delta_pct": 10}
    assert pb.check_guards(ok_vars) == []
    bad_vars = {"price_cents": 900, "cost_cents": 1000, "delta_pct": 25}
    violated = pb.check_guards(bad_vars)
    assert len(violated) == 2


@pytest.mark.parametrize("missing_field", [
    "activation_lag", "observation_window", "attribution", "id", "version",
    "domain", "trigger", "candidate_actions", "expected_effect",
])
def test_missing_required_field_rejected(missing_field):
    """引擎不变量第 2 条：这三个时间/归因字段没有默认值，加载器必须拒绝。"""
    data = yaml_to_dict(VALID_YAML)
    del data[missing_field]
    with pytest.raises(ContractError, match=missing_field):
        playbook_from_dict(data)


def test_unknown_attribution_rejected():
    data = yaml_to_dict(VALID_YAML)
    data["attribution"] = "holdout2"  # 拼写错误
    with pytest.raises(ContractError, match="attribution"):
        playbook_from_dict(data)


def test_unknown_direction_rejected():
    data = yaml_to_dict(VALID_YAML)
    data["expected_effect"]["direction"] = "sideways"
    with pytest.raises(ContractError, match="direction"):
        playbook_from_dict(data)


def test_empty_candidate_actions_rejected():
    data = yaml_to_dict(VALID_YAML)
    data["candidate_actions"] = []
    with pytest.raises(ContractError, match="candidate_actions"):
        playbook_from_dict(data)


def test_non_string_guard_rejected():
    data = yaml_to_dict(VALID_YAML)
    data["guards"] = [123]
    with pytest.raises(ContractError, match="guards"):
        playbook_from_dict(data)


def test_non_mapping_document_rejected():
    with pytest.raises(ContractError, match="mapping"):
        load_playbook_yaml("- just\n- a\n- list\n")


def test_invalid_yaml_rejected():
    with pytest.raises(ContractError, match="invalid YAML"):
        load_playbook_yaml("id: [unclosed")


def test_load_playbooks_dir_missing_returns_empty(tmp_path):
    assert load_playbooks_dir(tmp_path / "does-not-exist") == ()


def test_load_playbooks_dir_reads_all_files(tmp_path):
    (tmp_path / "a.yaml").write_text(VALID_YAML, encoding="utf-8")
    second = VALID_YAML.replace(
        "commerce.pricing.margin_recovery", "commerce.pricing.other")
    (tmp_path / "b.yml").write_text(second, encoding="utf-8")
    pbs = load_playbooks_dir(tmp_path)
    assert len(pbs) == 2
    assert {pb.id for pb in pbs} == {
        "commerce.pricing.margin_recovery", "commerce.pricing.other"}


def test_load_playbook_file(tmp_path):
    f = tmp_path / "margin_recovery.yaml"
    f.write_text(VALID_YAML, encoding="utf-8")
    pb = load_playbook_file(f)
    assert pb.id == "commerce.pricing.margin_recovery"


def yaml_to_dict(text: str) -> dict:
    import yaml
    return yaml.safe_load(text)
