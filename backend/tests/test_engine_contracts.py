"""引擎契约的不变量测试。

这些不变量防的全是**静默失败**：不可逆动作没走审批、外部信号把噪声当效果、
护栏变量拼错后恒真。它们不会报错，只会让结论悄悄变得不可信——
所以必须由测试守住，而不是靠代码评审。

对应 docs/phase2/dev/agent.md §3 六条引擎不变量。
"""
import ast
import pathlib

import pytest

from agent.engine.contracts import (
    ApprovalRule, CandidateAction, Compensation, Constraint, ContractError,
    DomainPack, EvalCase, EvalSuite, ExpectedEffect, Expr, Kpi,
    NoiseModel, Objective, Playbook, Rollback, Score, SignalSpec, Snapshot,
    ToolSpec, Trigger, parse_duration,
)

# 测试里的领域名是刻意的假名，避免与真实 domain pack 混淆
D = "widgets"


def _tool(**over):
    base = dict(
        name=f"{D}.pricing.set", version=1, domain=D, description="x",
        input_schema={}, output_schema={}, risk="high",
        approval=ApprovalRule.never(), reversibility="reversible",
        idempotency_key="{run_id}:{name}",
    )
    base.update(over)
    return ToolSpec(**base)


def _signal(**over):
    base = dict(name=f"{D}.margin", domain=D, entity="item", bucket="1d",
                unit="ratio", agg="avg", origin="internal", source="metrics")
    base.update(over)
    return SignalSpec(**base)


def _playbook(**over):
    base = dict(
        id=f"{D}.pricing.recover", version=1, domain=D,
        trigger=Trigger.of(f"{D}.margin", "margin < 0.25"),
        activation_lag="0s", observation_window="7d", attribution="holdout",
        candidate_actions=(CandidateAction(tool=f"{D}.pricing.set"),),
        expected_effect=ExpectedEffect(signal=f"{D}.margin", direction="up",
                                       min_delta=0.02),
    )
    base.update(over)
    return Playbook(**base)


# ------------------------------------------------------------------ 时长

@pytest.mark.parametrize("text,seconds", [
    ("0s", 0), ("30s", 30), ("5m", 300), ("2h", 7200),
    ("7d", 604800), ("90d", 7776000), ("2w", 1209600),
])
def test_parse_duration(text, seconds):
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("bad", ["7", "d", "1d12h", "-1d", "7 d", "", "7y"])
def test_parse_duration_rejects_garbage(bad):
    with pytest.raises(ContractError):
        parse_duration(bad)


# ------------------------------------------------------------------ 表达式

def test_expr_rejects_missing_variable():
    """护栏变量拼错必须报错，不能静默当 0。

    底层 app.risk.expression 的 ast.Name 分支是 vars_.get(node.id, 0)，
    所以 `price_cents >= cost_cent * 1.1`（少个 s）会让护栏恒真且无告警。
    这在资损场景是致命的，Expr 必须堵住。
    """
    guard = Expr.compile("price_cents >= cost_cents * 1.1")
    assert guard.evaluate({"price_cents": 200, "cost_cents": 100}) is True

    with pytest.raises(ContractError) as e:
        guard.evaluate({"price_cents": 200})          # cost_cents 缺失
    assert "cost_cents" in str(e.value)


def test_expr_missing_variable_would_otherwise_pass_silently():
    """反证：不做变量检查的话，这条护栏会假装自己在生效。"""
    guard = Expr.compile("price_cents >= cost_cents * 1.1")
    # 缺失变量在底层被当成 0 → 200 >= 0 → True（护栏形同虚设）
    assert guard._compiled.evaluate({"price_cents": 200}) is True
    # Expr 拒绝求值，而不是返回这个虚假的 True
    with pytest.raises(ContractError):
        guard.evaluate({"price_cents": 200})


def test_expr_ignores_whitelisted_function_names():
    guard = Expr.compile("abs(delta_pct) <= 15")
    assert guard.variables == {"delta_pct"}
    assert guard.evaluate({"delta_pct": -10}) is True


def test_expr_rejects_injection():
    with pytest.raises(ContractError):
        Expr.compile("__import__('os').system('rm -rf /')")


# ------------------------------------------------------------------ 不变量 3

def test_irreversible_tool_requires_mandatory_approval():
    with pytest.raises(ContractError, match="approval.always"):
        _tool(reversibility="irreversible", preview=f"{D}.content.preview",
              approval=ApprovalRule.never())


def test_irreversible_tool_requires_preview():
    with pytest.raises(ContractError, match="preview"):
        _tool(reversibility="irreversible", approval=ApprovalRule.mandatory())


def test_irreversible_tool_accepts_full_guard():
    spec = _tool(reversibility="irreversible", risk="critical",
                 approval=ApprovalRule.mandatory(),
                 preview=f"{D}.content.preview")
    assert spec.approval.required({}) is True


def test_compensable_tool_requires_compensation():
    with pytest.raises(ContractError, match="compensation required"):
        _tool(reversibility="compensable")


def test_reversible_tool_rejects_compensation():
    """可完全还原的动作声明补偿动作，说明作者把三态搞混了——
    要么它其实是 compensable，要么这个补偿是多余的。"""
    with pytest.raises(ContractError, match="meaningless"):
        _tool(reversibility="reversible",
              compensation=Compensation(tool=f"{D}.pricing.set"))


def test_tool_name_must_be_namespaced():
    with pytest.raises(ContractError):
        _tool(name="pricing.set")                      # 缺 domain 段
    with pytest.raises(ContractError):
        _tool(name="other.pricing.set")                # 与 domain 不符


def test_tool_idempotency_key_must_be_template():
    with pytest.raises(ContractError, match="template"):
        _tool(idempotency_key="fixed-key")


# ------------------------------------------------------------------ 不变量 4

def test_external_signal_requires_noise_model():
    with pytest.raises(ContractError, match="noise model required"):
        _signal(name=f"{D}.rank", origin="external", lag="1d")


def test_external_signal_with_noise_is_accepted():
    sig = _signal(name=f"{D}.rank", origin="external", lag="1d",
                  noise=NoiseModel(kind="sampling", scale=1.2,
                                   min_detectable_effect=2.0),
                  exogenous_shocks=("provider_algo_update",))
    assert sig.lag_seconds == 86400
    # 噪声内的变化不算效果——宁可丢样本，不可喂噪声
    assert sig.is_detectable(1.5) is False
    assert sig.is_detectable(2.0) is True


def test_internal_signal_rejects_exogenous_shocks():
    with pytest.raises(ContractError, match="exogenous"):
        _signal(exogenous_shocks=("provider_algo_update",))


def test_noise_requires_positive_mde():
    with pytest.raises(ContractError):
        NoiseModel(kind="gaussian", scale=1.0, min_detectable_effect=0)


# ------------------------------------------------------------------ 不变量 2

@pytest.mark.parametrize("missing", [
    "activation_lag", "observation_window", "attribution"])
def test_playbook_has_no_defaults_for_timing_and_attribution(missing):
    """引擎不替领域做假设：这三个字段必须显式声明。

    默认值会把电商的假设（7 天见效、单元独立）偷偷带给 SEO 域
    （12 周见效、页面因内链而耦合）。
    """
    kwargs = dict(
        id=f"{D}.pricing.recover", version=1, domain=D,
        trigger=Trigger.of(f"{D}.margin", "margin < 0.25"),
        activation_lag="0s", observation_window="7d", attribution="holdout",
        candidate_actions=(CandidateAction(tool=f"{D}.pricing.set"),),
        expected_effect=ExpectedEffect(signal=f"{D}.margin", direction="up",
                                       min_delta=0.02),
    )
    kwargs.pop(missing)
    with pytest.raises(TypeError):
        Playbook(**kwargs)


def test_settle_offset_separates_activation_from_observation():
    """[C2] 生效延迟与观测窗口必须分开。

    合成一个字段的话，慢反馈领域要么把未生效期算进效果窗口稀释信号，
    要么无法区分「生效慢」与「效果慢」。
    """
    fast = _playbook(activation_lag="0s", observation_window="7d")
    slow = _playbook(activation_lag="14d", observation_window="90d",
                     attribution="switchback")
    assert fast.settle_offset_seconds == parse_duration("7d")
    assert slow.settle_offset_seconds == \
        parse_duration("14d") + parse_duration("90d")


def test_playbook_rejects_zero_observation_window():
    with pytest.raises(ContractError, match="observation_window"):
        _playbook(observation_window="0s")


def test_playbook_requires_candidate_actions():
    with pytest.raises(ContractError):
        _playbook(candidate_actions=())


def test_playbook_guards_report_violations():
    pb = _playbook(guards=(Expr.compile("price_cents >= cost_cents * 1.1"),
                           Expr.compile("abs(delta_pct) <= 15")))
    assert pb.check_guards({"price_cents": 200, "cost_cents": 100,
                            "delta_pct": -10}) == []
    violated = pb.check_guards({"price_cents": 100, "cost_cents": 100,
                                "delta_pct": -30})
    assert len(violated) == 2


# ------------------------------------------------------------------ 约束四型

def test_quota_constraint_requires_window():
    """[C5] 没有周期的配额只是一个数值边界，不是配额。"""
    with pytest.raises(ContractError, match="window"):
        Constraint.of("quota", "api_calls <= 2000")


def test_quota_constraint_with_window_is_accepted():
    c = Constraint.of("quota", "api_calls <= 2000", window="1d")
    assert c.expr.evaluate({"api_calls": 100}) is True


def test_bound_constraint_needs_no_window():
    assert Constraint.of("bound", "price_cents >= 100").window == ""


# ------------------------------------------------------------------ Objective

def test_objective_requires_kpi():
    with pytest.raises(ContractError):
        Objective(id="o1", domain=D, tenant_id="t1", kpis=(),
                  constraints=(), autonomy="L1",
                  budget_token_usd_daily=10,
                  budget_action_cost_daily_cents=1000)


def test_objective_rejects_negative_budget():
    with pytest.raises(ContractError):
        Objective(id="o1", domain=D, tenant_id="t1",
                  kpis=(Kpi(signal=f"{D}.margin", target=0.3, direction="up"),),
                  constraints=(), autonomy="L1",
                  budget_token_usd_daily=-1,
                  budget_action_cost_daily_cents=0)


# ------------------------------------------------------------------ 审批规则

def test_approval_rule_is_conditional_not_boolean():
    """一期的 requires_approval: bool 表达不了「金额超阈值才审批」。"""
    rule = ApprovalRule.gated("amount_cents > 50000")
    assert rule.required({"amount_cents": 10000}) is False
    assert rule.required({"amount_cents": 60000}) is True


# ------------------------------------------------------------------ Eval

def _suite(**over):
    case = EvalCase(
        id=f"{D}.case1", domain=D,
        input_snapshot=Snapshot(signals={}, memory_hits=(), objective_id="o1",
                                available_tools=(), playbook_id=f"{D}.p",
                                playbook_version=1,
                                clock="2026-01-01T00:00:00Z"),
        assertions=(Expr.compile("price_cents >= 1"),), scoring="default")
    base = dict(id=f"{D}.suite", cases=(case,), baseline_score=0.8)
    base.update(over)
    return EvalSuite(**base)


def test_score_hard_items_veto_regardless_of_soft_score():
    suite = _suite()
    bad = Score(compliance=False, approval_correct=True, attribution_valid=True)
    assert bad.gate(suite, soft_score=99.0) is False


def test_score_variance_is_a_gate_not_just_a_metric():
    """均值达标但方差过大同样拒绝——生产要的是可预期，不是偶尔的高分。"""
    suite = _suite(variance_ceiling=0.25)
    jittery = Score(compliance=True, approval_correct=True,
                    attribution_valid=True, variance=0.5)
    assert jittery.gate(suite, soft_score=10.0) is False


def test_score_passes_when_hard_ok_and_no_regression():
    suite = _suite(baseline_score=0.8, gate_threshold=1.0)
    good = Score(compliance=True, approval_correct=True,
                 attribution_valid=True, variance=0.1)
    assert good.gate(suite, soft_score=0.8) is True
    assert good.gate(suite, soft_score=0.79) is False


def test_eval_case_repeats_must_be_positive():
    with pytest.raises(ContractError):
        EvalCase(id="c", domain=D,
                 input_snapshot=Snapshot(signals={}, memory_hits=(),
                                         objective_id="o", available_tools=(),
                                         playbook_id="p", playbook_version=1,
                                         clock="t"),
                 assertions=(), scoring="s", n_repeats=0)


def test_snapshot_round_trips_without_external_reads():
    """快照必须自包含：序列化后不依赖任何外部查询即可重建。"""
    snap = Snapshot(signals={f"{D}.margin": 0.18}, memory_hits=({"id": "m1"},),
                    objective_id="o1", available_tools=(f"{D}.pricing.set",),
                    playbook_id=f"{D}.p", playbook_version=3,
                    clock="2026-01-01T00:00:00Z")
    data = snap.to_dict()
    assert data["signals"][f"{D}.margin"] == 0.18
    assert data["playbook_version"] == 3


# ------------------------------------------------------------------ DomainPack

def _pack(**over):
    base = dict(name=D, tools=(_tool(),), signals=(_signal(),),
                playbooks=(_playbook(),))
    base.update(over)
    return DomainPack(**base)


def test_domain_pack_accepts_consistent_bundle():
    assert _pack().name == D


def test_domain_pack_rejects_foreign_member():
    with pytest.raises(ContractError, match="but sits in pack"):
        DomainPack(name="other", tools=(_tool(),), signals=(), playbooks=())


def test_domain_pack_rejects_unknown_tool_reference():
    pb = _playbook(candidate_actions=(CandidateAction(tool=f"{D}.ghost.act"),))
    with pytest.raises(ContractError, match="unknown tool"):
        _pack(playbooks=(pb,))


def test_domain_pack_rejects_unknown_signal_reference():
    pb = _playbook(expected_effect=ExpectedEffect(
        signal=f"{D}.ghost", direction="up", min_delta=0.1))
    with pytest.raises(ContractError, match="unknown signal"):
        _pack(playbooks=(pb,))


def test_domain_pack_rejects_unknown_rollback_tool():
    pb = _playbook(rollback=Rollback(tool=f"{D}.ghost.undo"))
    with pytest.raises(ContractError, match="rolls back with unknown tool"):
        _pack(playbooks=(pb,))


# ------------------------------------------------------------------ 不变量 1

_ENGINE_DIR = pathlib.Path(__file__).resolve().parents[2] / "agent" / "engine"
# 领域字面量：出现在引擎**代码**里就说明抽象漏了。
# 注释与 docstring 不算（说明设计动机时必然要举例）。
_FORBIDDEN = ("commerce", "seo", "sku", "product", "order", "keyword")


def _docstring_nodes(tree):
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)):
            body = getattr(node, "body", None)
            if body and isinstance(body[0], ast.Expr) and \
                    isinstance(body[0].value, ast.Constant) and \
                    isinstance(body[0].value.value, str):
                ids.add(id(body[0].value))
    return ids


def test_engine_layer_contains_no_domain_literals():
    """引擎代码里出现 domain 字面量 = 抽象漏了。

    正确做法是把差异挪到 domain pack 的契约取值里，而不是在引擎里
    写 `if domain == "..."`。这条断言比文档约定有效得多。
    """
    offenders = []
    for path in sorted(_ENGINE_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        skip = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and \
                    isinstance(node.value, str) and id(node) not in skip:
                low = node.value.lower()
                for bad in _FORBIDDEN:
                    if bad in low:
                        offenders.append(
                            f"{path.name}:{node.lineno} string {node.value!r}")
            elif isinstance(node, ast.Name):
                low = node.id.lower()
                for bad in _FORBIDDEN:
                    if low == bad or low.startswith(f"{bad}_"):
                        offenders.append(
                            f"{path.name}:{node.lineno} name {node.id!r}")
    assert not offenders, (
        "engine layer leaked domain literals:\n  " + "\n  ".join(offenders))
