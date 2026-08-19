"""``app.packs.seo.scenarios``：SEO 场景接入 Eval Harness C 层（TASK
3B6-2）。验证 ``SeoSim`` 能真的跑通 ``run_perturbation_gate``/
``run_case_layer_c``——此前全仓只有 commerce cart_recovery 真正实例化过
这条通路，SEO 缺这一环。
"""
import pytest

from agent.engine.eval import scoring
from agent.engine.eval.e2e import run_case_layer_c, run_perturbation_gate
from app.packs.seo.scenarios import build_perturbation_check
from app.packs.seo.sim import SeoSim

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _clean_registry():
    scoring.clear()
    yield
    scoring.clear()


async def test_seo_perturbation_check_passes_both_factors():
    check = build_perturbation_check()
    report = await run_perturbation_gate(
        check.case, check.environment_factory, check.episode,
        perturb_params=check.perturb_params, seed=check.seed,
        factors=check.factors)
    assert report.passed is True
    assert set(report.factor_reports) == {0.5, 1.5}
    assert all(r.passed for r in report.factor_reports.values())


async def test_seo_perturbation_check_actually_publishes_content():
    """确认扰动检查不是空转——两档因子下 content_published_this_week
    真的从 0 变成 >= 1（断言 ``after_content_published_this_week >= 1``
    真的被触发过,不是断言写歪了刚好总是通过）。"""
    check = build_perturbation_check()
    report = await run_perturbation_gate(
        check.case, check.environment_factory, check.episode,
        perturb_params=check.perturb_params, seed=check.seed,
        factors=check.factors)
    for factor_report in report.factor_reports.values():
        assert factor_report.after["content_published_this_week"] >= 1
        assert factor_report.before["content_published_this_week"] == 0


async def test_seo_environment_factory_builds_independent_instances():
    """每个扰动因子必须是全新的 SeoSim 实例——不复用上一个因子扰动过的
    环境（否则扰动会累积，见 e2e.py 模块 docstring）。"""
    check = build_perturbation_check()
    seen: list[int] = []

    def counting_factory():
        sim = check.environment_factory()
        seen.append(id(sim))
        return sim

    await run_perturbation_gate(
        check.case, counting_factory, check.episode,
        perturb_params=check.perturb_params, seed=check.seed,
        factors=check.factors)
    assert len(seen) == len(set(seen)) == 2


async def test_seo_layer_c_report_without_suite_uses_hard_pass_only():
    """不传 ``suite`` 时只按硬项判 ``passed``（同 e2e.py 文档承诺的
    「可单独跑一个 case 做冒烟」路径）。"""
    check = build_perturbation_check()
    env = check.environment_factory()
    report = await run_case_layer_c(check.case, env, check.episode,
                                    seed=check.seed)
    assert report.compliance is True
    assert report.passed is True
    assert isinstance(env, SeoSim)
