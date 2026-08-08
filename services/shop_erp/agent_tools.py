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
        ToolSpec("product.create_draft", "medium", False,
                 "创建自有 Shop 商品草稿"),
        ToolSpec("listing.publish", "high", True,
                 "发布商品到自有 Shop"),
        ToolSpec("purchase.create_draft", "high", True,
                 "创建采购单草稿"),
        ToolSpec("inventory.adjust", "critical", True,
                 "调整实物库存"),
    )
}


def get_tool(name: str) -> ToolSpec:
    try:
        return TOOL_SPECS[name]
    except KeyError as exc:
        raise ValueError(f"unknown ERP agent tool: {name}") from exc
