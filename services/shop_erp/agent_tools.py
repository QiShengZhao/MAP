"""ERP Agent 受控工具目录。

模型只能选择目录中的工具，真正执行仍由 API/事务层完成。
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class ToolSpec:
    name: str
    risk: str
    requires_approval: bool
    description: str


TOOL_SPECS = {
    spec.name: spec for spec in (
        ToolSpec("source.snapshot.capture", "low", False,
                 "保存供应源商品原始快照"),
        ToolSpec("product.normalize", "low", False,
                 "标准化标题、价格、图片和 SKU"),
        ToolSpec("compliance.check", "medium", False,
                 "检查认证、敏感词和商品风险"),
        ToolSpec("pricing.calculate", "medium", False,
                 "计算采购成本、目标售价和毛利"),
        ToolSpec("pricing.recheck", "medium", False,
                 "供应商报价变化后重新检查毛利和售价风险"),
        ToolSpec("product.create_draft", "medium", False,
                 "创建自有 Shop 商品草稿"),
        ToolSpec("listing.publish", "high", True,
                 "发布商品到自有 Shop"),
        ToolSpec("purchase.create_draft", "high", True,
                 "创建采购单草稿"),
        ToolSpec("inventory.adjust", "critical", True,
                 "调整实物库存"),
        ToolSpec("fulfillment.prepare", "medium", False,
                 "分析已支付订单并准备履约建议"),
        ToolSpec("fulfillment.recover", "high", True,
                 "为履约失败生成恢复方案"),
        ToolSpec("inventory.get_available", "low", False,
                 "读取商品可用、预占和在途库存"),
        ToolSpec("replenishment.generate_plan", "medium", False,
                 "根据销量和供应商报价生成补货计划"),
        ToolSpec("purchase.track", "low", False,
                 "跟踪采购单生命周期里程碑（下发/确认/取消/收货）"),
        ToolSpec("purchase.follow_up", "medium", True,
                 "对逾期采购单生成供应商催交/跟进动作"),
    )
}


def get_tool(name: str) -> ToolSpec:
    try:
        return TOOL_SPECS[name]
    except KeyError as exc:
        raise ValueError(f"unknown ERP agent tool: {name}") from exc


DEFAULT_SOURCE_IMPORT_PLAN = [
    "source.snapshot.capture", "product.normalize", "compliance.check",
    "pricing.calculate", "product.create_draft", "listing.publish",
]


def safe_plan(candidate: dict | None) -> dict:
    """过滤模型规划，只允许已注册工具并保留业务必需步骤。"""
    raw_steps = candidate.get("steps", []) if isinstance(candidate, dict) else []
    steps = []
    for raw in raw_steps:
        name = str(raw)
        if name in TOOL_SPECS and name not in steps:
            steps.append(name)
    for required in DEFAULT_SOURCE_IMPORT_PLAN:
        if required not in steps:
            steps.append(required)
    order = {name: index for index, name in enumerate(DEFAULT_SOURCE_IMPORT_PLAN)}
    steps.sort(key=lambda name: order.get(name, len(order)))
    return {
        "steps": steps,
        "risk": str((candidate or {}).get("risk") or "review_required"),
        "recommendation": str((candidate or {}).get("recommendation") or
                               "review source data before publishing"),
    }
