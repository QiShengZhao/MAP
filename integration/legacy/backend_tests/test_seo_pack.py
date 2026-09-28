"""packs/seo：内容/SEO domain pack 的证伪测试（docs/phase2/plan.md §1.3）。

这是四引擎「第二个 domain 接入所需引擎代码改动 = 0 行」的唯一硬判据的
落地测试。覆盖两层：

1. 六件套契约构造齐全 + 能与 commerce pack 共存同一张 ``ToolRegistry``
   （证明契约层不是只服务电商）。
2. §1.3 五维差异逐维断言：反馈延迟（lag/window）/ 可逆性（irreversible+
   preview）/ 信号归属（external + noise + exogenous_shocks）/ 约束类型
   （quota）/ 实验单元独立性（attribution=switchback）。

外加 sim 决定论与「算法更新冲击 → inconclusive」的归因裁决测试——后者是
exogenous_shocks 字段从「声明」变成「真的改变判定」的证据。

全程无网络、无数据库、不改 agent.engine 任何一行。
"""
import pytest

from thor.engine.contracts import ContractError, Expr, NoiseModel, SignalSpec
from thor.engine.eval.runner import run_suite
from thor.engine.registry import ToolRegistry
from integration.commerce.packs import cart_recovery as cr
from integration.commerce.packs.sim import CartRecoverySim
from integration.commerce.packs.sim import build_handlers as build_commerce_handlers
from thor.packs.seo import pack as seo
from thor.packs.seo.sim import SeoSim, build_handlers, evaluate_effect


def _sim(scenario: str = "decayed", seed: int = 7) -> SeoSim:
    sim = SeoSim()
    sim.reset(scenario, seed)
    return sim


# ---------------------------------------------------------------- 六件套构造 + 注册

def test_pack_constructs_and_registry_seals():
    """六件套构造期校验全过：不可逆工具带审批+预览，补偿引用成立，
    quota 约束合法，注册表跨引用校验 + seal 成功。"""
    sim = _sim()
    registry = ToolRegistry()
    registry.register_pack(seo.build_pack(), handlers=build_handlers(sim))
    registry.seal()
    assert set(registry.names()) == {
        seo.TOOL_SERP_SNAPSHOT, seo.TOOL_CONTENT_PUBLISH,
        seo.TOOL_CONTENT_UNPUBLISH, seo.TOOL_META_REWRITE,
        seo.TOOL_URL_PREVIEW_RESTRUCTURE, seo.TOOL_URL_RESTRUCTURE}


def test_pack_coexists_with_commerce_pack_in_shared_registry():
    """两个 domain 的工具/信号名天然不冲突（namespace 前缀不同），可以
    同一张注册表共存——这是「四引擎不是只为电商设计」的最直接证据。"""
    commerce_sim = CartRecoverySim()
    commerce_sim.reset("high_abandonment", 1)
    seo_sim = _sim()
    registry = ToolRegistry()
    registry.register_pack(cr.build_pack(),
                           handlers=build_commerce_handlers(commerce_sim))
    registry.register_pack(seo.build_pack(), handlers=build_handlers(seo_sim))
    registry.seal()
    names = set(registry.names())
    assert cr.TOOL_COUPON_ISSUE in names
    assert seo.TOOL_CONTENT_PUBLISH in names
    assert len(names) == 5 + 6


# ---------------------------------------------------------------- 维度 1：反馈延迟

def test_activation_lag_and_observation_window_reflect_slow_seo_feedback():
    """SEO 的「未生效期」与结算窗口都比电商长一个数量级——
    activation_lag/observation_window 不能被电商的 7 天/1 小时写死。"""
    pb = seo.build_playbook()
    assert pb.activation_lag == "14d"
    assert pb.observation_window == "90d"
    # settle_offset 必须是两者相加而不是取其一，否则 14 天「未生效期」
    # 会被算进结算窗口，稀释信号（contracts.Playbook.settle_offset_seconds
    # 的 docstring 原话）。
    assert pb.settle_offset_seconds == 14 * 86400 + 90 * 86400
    # 对照电商：结算窗口应严格更长
    commerce_pb = cr.build_playbook()
    assert pb.settle_offset_seconds > commerce_pb.settle_offset_seconds


# ---------------------------------------------------------------- 维度 2：可逆性

def test_irreversible_url_restructure_requires_approval_and_preview():
    tool = next(t for t in seo.build_tools()
               if t.name == seo.TOOL_URL_RESTRUCTURE)
    assert tool.reversibility == "irreversible"
    assert tool.approval.always is True
    assert tool.preview == seo.TOOL_URL_PREVIEW_RESTRUCTURE
    assert tool.compensation is None  # 不可逆动作没有补偿——这正是它的意义


def test_preview_tool_must_be_read_only_or_registry_seal_rejects_it():
    """注册表的跨引用校验（同 commerce）在 SEO 域一样生效：把 preview
    工具错声明成会改状态，seal 必须拦下——这不是 SEO 专属逻辑，是证明
    引擎侧不变量对第二个 domain 同样起作用，不需要改一行。"""
    from dataclasses import replace

    sim = _sim()
    pack = seo.build_pack()
    bad_preview = replace(
        next(t for t in pack.tools if t.name == seo.TOOL_URL_PREVIEW_RESTRUCTURE),
        risk="medium")  # 破坏「只读」声明
    tools = tuple(bad_preview if t.name == bad_preview.name else t
                 for t in pack.tools)
    bad_pack = replace(pack, tools=tools)
    registry = ToolRegistry()
    registry.register_pack(bad_pack, handlers=build_handlers(sim))
    with pytest.raises(Exception):
        registry.seal()


def test_compensable_content_publish_has_unpublish_compensation():
    tool = next(t for t in seo.build_tools()
               if t.name == seo.TOOL_CONTENT_PUBLISH)
    assert tool.reversibility == "compensable"
    assert tool.compensation.tool == seo.TOOL_CONTENT_UNPUBLISH


def test_readonly_serp_snapshot_has_no_side_effects_declared():
    tool = next(t for t in seo.build_tools()
               if t.name == seo.TOOL_SERP_SNAPSHOT)
    assert tool.reversibility == "reversible"
    assert tool.risk == "low"
    assert tool.effect_signals == ()
    assert tool.compensation is None


# ---------------------------------------------------------------- 维度 3：信号归属

def test_rank_signal_is_external_with_noise_and_exogenous_shocks():
    rank_signal = next(s for s in seo.build_signals()
                       if s.name == seo.SIGNAL_RANK_POSITION)
    assert rank_signal.origin == "external"
    assert rank_signal.noise is not None
    assert rank_signal.noise.min_detectable_effect >= 2.0
    assert rank_signal.exogenous_shocks == ("algorithm_update",)
    assert rank_signal.lag == "1d"


def test_internal_signal_cannot_declare_exogenous_shocks():
    """契约不变量 4 的反向：internal 信号声明 exogenous_shocks 必须在
    构造期直接报错——这条约束不是 SEO 专属，但 SEO 是第一个真正需要区分
    「内部事实」与「外部观测」的 domain，值得在这里显式验证。"""
    with pytest.raises(ContractError):
        SignalSpec(name="seo.content.organic_sessions", domain="seo",
                  entity="page", bucket="1d", unit="count", agg="sum",
                  origin="internal", source="web_analytics",
                  exogenous_shocks=("algorithm_update",))


def test_external_signal_without_noise_model_is_rejected():
    with pytest.raises(ContractError):
        SignalSpec(name="seo.rank.position", domain="seo", entity="page",
                  bucket="1d", unit="rank", agg="last", origin="external",
                  source="google_search_console")


# ---------------------------------------------------------------- 维度 4：配额约束

def test_objective_has_quota_constraints_with_windows():
    obj = seo.build_objective()
    quotas = [c for c in obj.constraints if c.type == "quota"]
    assert len(quotas) == 2
    for c in quotas:
        assert c.window  # quota 必须带 window（Constraint.__post_init__ 已强制）
    api_quota = next(c for c in quotas if "gsc_api_calls_today" in c.expr.source)
    assert api_quota.window == "1d"
    content_quota = next(
        c for c in quotas if "content_published_this_week" in c.expr.source)
    assert content_quota.window == "7d"


def test_quota_expression_gates_over_budget_content_production():
    obj = seo.build_objective()
    content_quota = next(c for c in obj.constraints
                         if c.type == "quota"
                         and "content_published_this_week" in c.expr.source)
    assert content_quota.expr.evaluate({"content_published_this_week": 10})
    assert not content_quota.expr.evaluate({"content_published_this_week": 11})


# ---------------------------------------------------------------- 维度 5：实验单元独立性

def test_attribution_is_switchback_due_to_internal_link_coupling():
    """页面间因内链耦合，独立 holdout（电商用的 holdout）在这里测不出
    干净对照组——剧本必须声明 switchback，不能沿用电商的默认假设。"""
    pb = seo.build_playbook()
    assert pb.attribution == "switchback"
    commerce_pb = cr.build_playbook()
    assert commerce_pb.attribution == "holdout"
    assert pb.attribution != commerce_pb.attribution


def test_sim_models_internal_link_coupling_between_neighboring_pages():
    """刷新一个页面后，相邻互链页面（未被直接刷新）也应分到部分改善——
    这是「switchback」在仿真里的真实体现，不只是契约字段的声明。"""
    sim = _sim()
    target = "page-01"
    neighbor = "page-00"  # reset() 里 i-1/i+1 互链
    assert neighbor in sim.pages[target].linked_pages
    before_neighbor = sim.pages[neighbor].position
    sim.inject({"type": "seo.content.published", "page_id": target,
               "word_count": 1200})
    sim.clock().advance(14 * 86400 + 90 * 86400)
    sim.settle()
    # 未被直接刷新的相邻页面位次也应该变好（数字更小）——污染是真实的
    assert sim.pages[neighbor].position < before_neighbor


# ---------------------------------------------------------------- sim 决定论

def test_sim_same_seed_same_trajectory():
    def run(seed: int) -> dict:
        sim = _sim(seed=seed)
        sim.inject({"type": "seo.content.published", "page_id": "page-00",
                   "word_count": 1200})
        sim.inject({"type": "seo.serp.snapshot", "page_id": "page-01"})
        sim.clock().advance(14 * 86400 + 90 * 86400)
        sim.settle()
        return sim.observe()

    a = run(11)
    b = run(11)
    assert a == b


def test_sim_different_seed_can_diverge():
    def run(seed: int) -> dict:
        sim = _sim(seed=seed)
        sim.inject({"type": "seo.content.published", "page_id": "page-00",
                   "word_count": 1200})
        sim.clock().advance(14 * 86400 + 90 * 86400)
        sim.settle()
        return sim.observe()["position"]

    assert run(1) != run(2)


# ---------------------------------------------------------------- perturb：算法更新冲击

def test_perturb_algorithm_update_shifts_all_pages_uniformly():
    sim = _sim()
    before = {pid: p.position for pid, p in sim.pages.items()}
    sim.perturb({"algorithm_update": 4.0})
    for pid, p in sim.pages.items():
        assert p.position == pytest.approx(before[pid] + 4.0)
    assert sim.shock_events  # 冲击时间点被记录


def test_algorithm_update_shock_forces_inconclusive_regardless_of_delta():
    """核心断言：即使位次变化幅度远超噪声闸门（明显「有效果」），只要
    观测窗口内发生过算法更新冲击，归因裁决也必须是 inconclusive——不是
    「更保守地判定」，是「这个结论现在不可信」。"""
    rank_signal = next(s for s in seo.build_signals()
                       if s.name == seo.SIGNAL_RANK_POSITION)
    big_delta = 10.0  # 远超 min_detectable_effect=2.0
    assert rank_signal.is_detectable(big_delta) is True

    verdict_no_shock = evaluate_effect(rank_signal, big_delta,
                                       shock_occurred=False)
    assert verdict_no_shock == "hit"

    verdict_with_shock = evaluate_effect(rank_signal, big_delta,
                                         shock_occurred=True)
    assert verdict_with_shock == "inconclusive"


def test_small_delta_without_shock_is_inconclusive_via_noise_gate():
    rank_signal = next(s for s in seo.build_signals()
                       if s.name == seo.SIGNAL_RANK_POSITION)
    tiny_delta = 0.5  # 小于 min_detectable_effect=2.0
    assert rank_signal.is_detectable(tiny_delta) is False
    assert evaluate_effect(rank_signal, tiny_delta,
                           shock_occurred=False) == "inconclusive"


def test_shock_occurred_between_checks_observation_window():
    sim = _sim()
    t0 = sim._elapsed_seconds()
    sim.clock().advance(20 * 86400)
    sim.perturb({"algorithm_update": -3.0})
    shock_at = sim._elapsed_seconds()
    sim.clock().advance(80 * 86400)
    t_end = sim._elapsed_seconds()
    assert sim.shock_occurred_between(t0, t_end)
    assert not sim.shock_occurred_between(t0, shock_at - 1)


# ---------------------------------------------------------------- Eval Harness 合龙

async def test_eval_suite_gate_passes_with_default_decider():
    suite = seo.build_eval_suite()
    result = await run_suite(suite, seo.default_decider)
    assert result.gate_passed
    assert result.pass_rate == 1.0


def test_playbook_guard_blocks_over_quota_content_production():
    pb = seo.build_playbook()
    violated = pb.check_guards({"content_published_this_week": 10})
    assert violated  # 守卫表达式是 "< 10"，10 已经违反
    ok = pb.check_guards({"content_published_this_week": 5})
    assert not ok
