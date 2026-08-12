"""自改层级 L-A ~ L-E（docs/phase2/plan.md §2.4）。

由内到外，权限递增、门禁递增：

- L-A 参数级：路由权重、剧本阈值、上下文预算、动作幅度
- L-B 文本级：Prompt、剧本描述、工具描述
- L-C 结构级：剧本图（增删步骤）、工具组合、编排拓扑
- L-D 代码级：新工具源码、连接器适配、数据转换脚本
- L-E 权重级：轨迹蒸馏出的专用小模型

L-X（禁改区）不在这个枚举里——它不是一个「更高的自改层级」，是这套层级
体系之外的硬边界，定义在 ``guard.py``。把它塞进同一个枚举会造成「L-X 只是
比 L-E 权限更高一级」的错觉，而实际上 L-X 对 RSI 而言是不存在的（只读）。
"""
from __future__ import annotations

from enum import Enum


class SelfImproveLevel(str, Enum):
    L_A = "L-A"
    L_B = "L-B"
    L_C = "L-C"
    L_D = "L-D"
    L_E = "L-E"


# L-C 及以上强制人审（plan.md §2.4 安全边界第3条）
REQUIRES_HUMAN_REVIEW: frozenset[SelfImproveLevel] = frozenset({
    SelfImproveLevel.L_C, SelfImproveLevel.L_D, SelfImproveLevel.L_E,
})

# L-D 额外强制沙箱执行 + 单测通过（plan.md §2.4）
REQUIRES_SANDBOX_AND_TESTS: frozenset[SelfImproveLevel] = frozenset({
    SelfImproveLevel.L_D,
})

# 改进路径固定为 sim 验证 → prod 影子 → 灰度 → 全量，不得跳级
ROLLOUT_STAGES: tuple[str, ...] = ("sim", "prod_shadow", "canary", "full")
