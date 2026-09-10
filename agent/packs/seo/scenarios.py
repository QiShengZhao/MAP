"""SEO 场景接入 Eval Harness C 层（TASK 3B6-2，docs/phase3/
batch3B-plan.md §8 场景库扩充「SEO 域场景接入 C 层」）。

``SeoSim``（``app.packs.seo.sim``）本来就是 ``contracts.Environment`` 的
合规实现（见其类 docstring），但在本任务之前，全仓没有任何代码把它接进
``engine/eval/e2e.py`` 的 C 层通路（``run_case_layer_c``/
``run_perturbation_gate``）——``tests/test_engine_eval_e2e.py`` 只用
``FakeEnv`` 覆盖引擎逻辑本身；真正实例化 C 层扰动准入的全仓唯一先例是
``MAPstore.packs.commerce.rsi_round.build_perturbation_check``（cart_recovery
域），SEO 缺这一环，场景库里"能仿真"和"能被 C 层评测/扰动准入"是两件事，
后者此前从未被验证过。

本模块补上这个缺口的最小可用版本，跑法直接复用 ``sim.build_handlers()``
（既有的执行体表）驱动一个固定的内容刷新脚本，不经过 commerce
``pilot.py`` 那一整套三闸 ReAct 编排——SEO 目前没有等价的 pilot/guard/
审批接线（那是独立体量的缺口：把 SEO 建成与 commerce 同等的生产可用 RSI
domain，不在本任务范围）。本任务边界是「场景库扩充 + 接入 C 层通路」：
让 C 层的扰动准入机制能够在一个真实 SEO 环境上被真正跑起来、被真正
测试到（``run_case_layer_c``/``run_perturbation_gate`` 此前只在
``FakeEnv``/commerce 上跑过），不是给 SEO 补完整的守卫/审批 ReAct 循环。
"""
from __future__ import annotations

from agent.engine.contracts import EvalCase, Expr, Snapshot
from agent.engine.eval import scoring as scoring_registry
from agent.engine.eval.e2e import EpisodeResult, PerturbationCheck
from agent.packs.seo import pack as seo
from agent.packs.seo.sim import SeoSim, build_handlers

PERTURBATION_SCORING_NAME = "seo.content_refresh.scoring.perturbation"


def _score_content_refresh_episode(case: EvalCase, episode: EpisodeResult
                                   ) -> dict:
    """C 层扰动检查用的软项打分：本检查只关心「±50% 扰动下动作是否还
    落地」这条硬项（走 assertions），软项给固定满分——不重复 B 层
    ``pack._score_content_refresh`` 已经覆盖的字数效率判断（同
    ``rsi_round._score_cart_recovery_episode`` 的同款分工）。"""
    return {"self_consistency": 1.0, "action_efficiency": 1.0}


def build_perturbation_check(*, page_id: str = "page-00", seed: int = 11
                             ) -> PerturbationCheck:
    """SEO content_refresh 的 ±50% 扰动准入检查（docs/phase2/plan.md §3.4
    硬规则 2，SEO 域的首个落地实例）。

    用 ``decayed`` 场景——``recovery_factor`` 只影响 ``settle()`` 阶段的
    位次改善幅度（见 ``sim.py::SeoSim.settle``），不影响触发判定用的初始
    ``position``（由 ``_SCENARIO_BASE`` 决定，与 ``recovery_factor`` 无
    关），所以剧本在 0.5x/1.5x 两档扰动下都必然可以正常发布内容；断言据此
    写死 ``content_published_this_week >= 1``（该计数在 ``inject()`` 时
    立即递增，不需要等 ``settle()``），验证的是「策略在环境参数大幅波动下
    仍然会真的采取行动」——与
    ``rsi_round.build_perturbation_check`` 对 cart_recovery 的验证目标
    同一模式。
    """
    scoring_registry.register(PERTURBATION_SCORING_NAME,
                              _score_content_refresh_episode)
    case = EvalCase(
        id="decayed", domain=seo.DOMAIN,
        input_snapshot=Snapshot(
            signals={seo.SIGNAL_RANK_POSITION: 18.0,
                    seo.SIGNAL_ORGANIC_SESSIONS: 400.0},
            memory_hits=(), objective_id=seo.OBJECTIVE_ID,
            available_tools=(seo.TOOL_SERP_SNAPSHOT, seo.TOOL_CONTENT_PUBLISH,
                             seo.TOOL_CONTENT_UNPUBLISH, seo.TOOL_META_REWRITE,
                             seo.TOOL_URL_PREVIEW_RESTRUCTURE,
                             seo.TOOL_URL_RESTRUCTURE),
            playbook_id=seo.PLAYBOOK_ID, playbook_version=1,
            clock="2026-01-01T00:00:00"),
        assertions=(Expr.compile("after_content_published_this_week >= 1"),),
        scoring=PERTURBATION_SCORING_NAME, n_repeats=1)

    async def episode(sim: SeoSim) -> EpisodeResult:
        handlers = build_handlers(sim)
        await handlers[seo.TOOL_CONTENT_PUBLISH](
            page_id=page_id, word_count=1200)
        return EpisodeResult(
            actions_taken=(seo.TOOL_CONTENT_PUBLISH,), cost_tokens=0)

    return PerturbationCheck(
        case=case, environment_factory=SeoSim, episode=episode,
        perturb_params={"recovery_factor": 1.0}, seed=seed)
