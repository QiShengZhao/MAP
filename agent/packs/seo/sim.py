"""内容/SEO 场景的排名响应仿真环境 + 工具执行体 + 归因裁决。

对照 ``MAPstore.packs.commerce.sim``：那边的 ``CartRecoverySim`` 组合复用
``SimpleEnvironment`` 的时钟与事件日志，在其上加弃购挽回的领域动力学。
这里做同样的事，但领域动力学换成 SEO 的五维差异（§1.3）：

1. **发布不是立即生效**——``settle()`` 只对「已过 activation_lag」的发布
   生效，模型是搜索引擎重新抓取/收录/重排需要时间，不是「调用工具即改变
   世界」。
2. **页面因内链耦合**——每个页面声明 ``linked_pages``；一个页面刷新后，
   相邻页面会分到一部分改善（``coupling_factor``）。这不是 bug，是
   switchback 归因存在的理由：SKU 式的独立 holdout 在这里测不出干净的
   对照组，因为「没被动的」页面也会被临近页面的改善污染。
3. **算法更新是外生冲击**——``perturb({"algorithm_update": delta})``
   对全部页面整体平移排名，且记录冲击发生的时间点。``evaluate_effect()``
   在归因裁决时检查观测窗口内是否发生过冲击：只要发生过，无论 delta 多大
   都记 ``inconclusive``——这是「排名有算法更新这种外生冲击」在代码里
   的真正落地，不只是声明字段，是真的会让判定改变。
4. **URL 重写不可逆**——``restructured`` 一旦置位，位次只会因为
   ``restructure_penalty`` 变差且没有恢复路径，仿真里没给它写「过一段
   时间又变好」的代码，呼应契约层面它没有补偿动作可选。

同 commerce sim 的两条设计约束：工具执行体只通过 ``inject()`` 改状态；
车况生成与结算抽签用独立 ``random.Random(seed)``，按 page_id 排序结算，
保证决定论。
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime

from agent.engine.contracts import SignalSpec, Verdict
from agent.engine.env.simple import SimpleClock, SimpleEnvironment

_EPOCH = datetime(2026, 1, 1)


@dataclass
class Page:
    page_id: str
    position: float
    baseline_position: float
    organic_sessions: float
    linked_pages: tuple[str, ...] = ()
    published_at: int | None = None   # 距 reset 的秒数；None = 未刷新过
    unpublished: bool = False
    restructured: bool = False


_DEFAULT_PARAMS = {
    "drift_rate": 6.0,           # 一次成功刷新能挪动的位次（结算时一次性应用）
    "coupling_factor": 0.3,      # 内链相邻页面分到的改善比例（switchback 污染源）
    "recovery_factor": 1.0,      # 整体乘子，±50% 扰动测试拧这个
    "session_lift": 0.4,         # 刷新命中后会话数的提升比例
    "restructure_penalty": 8.0,  # URL 重写造成的位次恶化（无恢复路径）
}

# calm 场景排名健康（不会触发剧本）；elevated 卡在触发线(15)与收紧一档
# 的新线之间，专门验证「应用了收紧提案后行为真的变了」；decayed 是标准
# 触发场景。
_SCENARIO_BASE = {"decayed": 18.0, "elevated": 13.0, "calm": 5.0}


@dataclass
class SeoSim:
    """``contracts.Environment`` 的内容/SEO 实现。"""

    n_pages: int = 5
    env: SimpleEnvironment = field(default_factory=SimpleEnvironment)
    pages: dict[str, Page] = field(default_factory=dict)
    params: dict[str, float] = field(default_factory=lambda: dict(_DEFAULT_PARAMS))
    gsc_api_calls_today: int = 0
    content_published_this_week: int = 0
    settled: bool = False
    _shock_events: list[int] = field(default_factory=list)
    _settle_rng: random.Random = field(default_factory=lambda: random.Random(1))

    # ------------------------------------------------- Environment 协议

    def reset(self, scenario: str, seed: int) -> None:
        self.env.reset(scenario, seed)
        self.params = dict(_DEFAULT_PARAMS)
        self.gsc_api_calls_today = 0
        self.content_published_this_week = 0
        self.settled = False
        self._shock_events = []
        self._settle_rng = random.Random(seed + 1)
        base = _SCENARIO_BASE.get(scenario, 13.0)
        gen = random.Random(seed)
        ids = [f"page-{i:02d}" for i in range(self.n_pages)]
        self.pages = {}
        for i, pid in enumerate(ids):
            # 相邻页面互链（内容集群常见结构），是 switchback 污染的来源
            linked = tuple(
                ids[j] for j in (i - 1, i + 1)
                if 0 <= j < len(ids))
            self.pages[pid] = Page(
                page_id=pid,
                position=max(1.0, base + gen.uniform(-2.0, 2.0)),
                baseline_position=base,
                organic_sessions=gen.uniform(50.0, 150.0),
                linked_pages=linked)

    def clock(self) -> SimpleClock:
        return self.env.clock()

    def inject(self, event: dict) -> None:
        """事件先进日志（审计），再由领域处理器改状态——工具执行体只能
        通过这里影响世界（同 commerce sim 的硬约束）。"""
        self.env.inject(event)
        kind = event.get("type")
        if kind == "seo.content.published":
            page = self.pages[event["page_id"]]
            page.published_at = self._elapsed_seconds()
            page.unpublished = False
            self.content_published_this_week += 1
        elif kind == "seo.content.unpublished":
            page = self.pages[event["page_id"]]
            page.unpublished = True
            page.published_at = None
        elif kind == "seo.meta.rewritten":
            page = self.pages[event["page_id"]]
            page.organic_sessions *= 1.05
        elif kind == "seo.url.restructured":
            page = self.pages[event["page_id"]]
            page.restructured = True
            # 不可逆：外链信号不会跟随新 URL，位次立即恶化且仿真里没有
            # 任何代码路径能把它改回去——这是契约里「不可补偿」的具象化。
            page.position = max(1.0, page.position
                                + self.params["restructure_penalty"])
        elif kind == "seo.serp.snapshot":
            self.gsc_api_calls_today += 1

    def perturb(self, params: dict[str, float]) -> None:
        """``algorithm_update`` 是外生冲击：整体平移全部页面排名，
        且记录冲击时间点供归因裁决使用。其余 key 是仿真参数扰动
        （±50% 鲁棒性测试拧 ``recovery_factor`` 等），走 env.perturb。"""
        self.env.perturb(params)
        if "algorithm_update" in params:
            shift = params["algorithm_update"]
            for page in self.pages.values():
                page.position = max(1.0, page.position + shift)
            self._shock_events.append(self._elapsed_seconds())
        rest = {k: v for k, v in params.items() if k != "algorithm_update"}
        self.params.update(rest)

    def observe(self) -> dict[str, float]:
        """键名 = 信号名最后一段（与 commerce sim 相同的映射约定）。"""
        open_pages = [p for p in self.pages.values() if not p.unpublished]
        avg_position = (sum(p.position for p in open_pages) / len(open_pages)
                        if open_pages else 0.0)
        total_sessions = sum(p.organic_sessions for p in self.pages.values())
        return {
            "position": avg_position,
            "organic_sessions": total_sessions,
            "gsc_api_calls_today": float(self.gsc_api_calls_today),
            "content_published_this_week": float(self.content_published_this_week),
        }

    def replay(self, trace_id: str) -> None:
        self.env.replay(trace_id)

    # ------------------------------------------------- 领域动力学

    def _elapsed_seconds(self) -> int:
        return int((self.clock().now() - _EPOCH).total_seconds())

    @property
    def shock_events(self) -> tuple[int, ...]:
        return tuple(self._shock_events)

    def shock_occurred_between(self, start: int, end: int) -> bool:
        """观测窗口 [start, end] 内是否发生过外生冲击（算法更新）。"""
        return any(start <= t <= end for t in self._shock_events)

    def settle(self) -> None:
        """观测窗结束后的一次性结算：已发布内容按 drift_rate 挪动位次，
        相邻互链页面按 coupling_factor 分到部分改善（switchback 污染）。
        按 page_id 排序结算保证决定论。重写过 URL 的页面不参与「变好」
        路径——不可逆动作没有恢复分支。"""
        if self.settled:
            return
        self.settled = True
        for pid in sorted(self.pages):
            page = self.pages[pid]
            if page.published_at is None or page.unpublished:
                continue
            improvement = self.params["drift_rate"] * self.params["recovery_factor"]
            jitter = self._settle_rng.uniform(-0.3, 0.3)
            page.position = max(1.0, page.position - improvement + jitter)
            page.organic_sessions *= (
                1 + self.params["session_lift"] * self.params["recovery_factor"])
            for linked_id in page.linked_pages:
                linked = self.pages.get(linked_id)
                if linked and linked.published_at is None and not linked.unpublished:
                    linked.position = max(
                        1.0, linked.position
                        - improvement * self.params["coupling_factor"])


def evaluate_effect(spec: SignalSpec, delta: float, *,
                    shock_occurred: bool) -> Verdict:
    """归因裁决：外生冲击发生在观测窗口内 → 无论 delta 多大都判
    ``inconclusive``——不是「觉得可能有噪声」，是「这次观测到的位次变化
    不能全部记给我们的动作，混进了一次算法更新」。没有冲击时才退回到
    ``SignalSpec.is_detectable`` 的噪声闸门。

    这是 exogenous_shocks 字段存在的意义：它不只是一个声明性标记，是
    真的会改变结算结论的裁决输入。
    """
    if shock_occurred:
        return "inconclusive"
    if not spec.is_detectable(delta):
        return "inconclusive"
    return "hit" if delta > 0 else "miss"


# ---------------------------------------------------------------- 执行体

def build_handlers(sim: SeoSim) -> dict:
    """把仿真环境包成 ``ToolRegistry`` 需要的 handler 表（按工具名索引）。
    未来接真实 GSC/CMS 时，替换的只是这张表——契约与编排不动（同 commerce
    sim 的设计意图）。"""

    async def serp_snapshot(page_id: str) -> dict:
        sim.inject({"type": "seo.serp.snapshot", "page_id": page_id})
        page = sim.pages[page_id]
        return {"page_id": page_id, "position": page.position}

    async def content_publish(page_id: str, word_count: int = 1200) -> dict:
        sim.inject({"type": "seo.content.published", "page_id": page_id,
                    "word_count": word_count})
        return {"page_id": page_id}

    async def content_unpublish(page_id: str) -> dict:
        sim.inject({"type": "seo.content.unpublished", "page_id": page_id})
        return {"page_id": page_id}

    async def meta_rewrite(page_id: str, title: str = "") -> dict:
        sim.inject({"type": "seo.meta.rewritten", "page_id": page_id,
                    "title": title})
        return {"page_id": page_id}

    async def url_preview_restructure(page_id: str, new_slug: str = "") -> dict:
        # 只读：不 inject、不改任何状态（注册表 seal 时校验 preview 工具
        # 必须 reversible + 无 effect_signals，这里的实现要配得上那个声明）
        page = sim.pages[page_id]
        return {"page_id": page_id, "current_position": page.position,
                "new_slug": new_slug,
                "warning": "外链与历史收录信号不会跟随新 URL，此操作不可逆"}

    async def url_restructure(page_id: str, new_slug: str) -> dict:
        sim.inject({"type": "seo.url.restructured", "page_id": page_id,
                    "new_slug": new_slug})
        return {"page_id": page_id, "new_slug": new_slug}

    from agent.packs.seo import pack as seo
    return {
        seo.TOOL_SERP_SNAPSHOT: serp_snapshot,
        seo.TOOL_CONTENT_PUBLISH: content_publish,
        seo.TOOL_CONTENT_UNPUBLISH: content_unpublish,
        seo.TOOL_META_REWRITE: meta_rewrite,
        seo.TOOL_URL_PREVIEW_RESTRUCTURE: url_preview_restructure,
        seo.TOOL_URL_RESTRUCTURE: url_restructure,
    }
