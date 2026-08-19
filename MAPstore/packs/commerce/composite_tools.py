"""复合只读工具：把两步 ERP 查询（弃购车列表 + 商品可用库存）合成一次
调用，判断每辆弃购车是否值得触发挽回——没货的车发券也换不回销量，白白
消耗折扣预算。

这是 L-D（``docs/phase2/plan.md`` §2.4「上新工具/新代码」）的领域实例：
一段真实的、独立可测的新工具源码，不是引擎测试里那种域无关假工具。它被
``engine/rsi/sandbox_bridge.py`` 真实喂进沙箱跑单测，产出真实的
``SandboxReport``，再走 ``code_path.apply_tool_code_change`` 的完整闸门
（沙箱证据 → 限速 → L-X → 人审 → 改动准入闸）。

刻意保持纯函数、只读、无内部依赖：

- **纯函数**：两次查询的结果（``commerce.cart.list_abandoned`` 的输出、
  ``commerce.inventory.get_available`` 按 product_id 聚合后的可用库存）
  都是调用方已经查好、传进来的数据，本函数只做合并判断，不发起任何新的
  IO——这正是它能被安全声明成 ``reversibility="reversible"`` 的原因：
  不落任何状态，重跑无害，构成 L-D 沙箱证据里「跑坏了也没有副作用」这
  条隐含前提。
- **不 import 任何 ``app.*`` 模块**：这段源码要能原样被沙箱桥复制进一个
  独立目录、单独跑 pytest（不依赖整个后端应用能 import），保持零内部
  依赖是它能被真正沙箱化验证的前提，不是风格洁癖。
"""
from __future__ import annotations

TOOL_NAME = "commerce.cart.recovery_readiness"


def check_recovery_readiness(
        abandoned_carts: list[dict], available_inventory: dict[str, int]
) -> list[dict]:
    """把两步查询的结果合成一份可读报告。

    ``abandoned_carts``：``commerce.cart.list_abandoned`` 的输出（每项至少
    带 ``cart_id``/``product_id``）。
    ``available_inventory``：``commerce.inventory.get_available`` 按
    product_id 聚合后的可用库存（``product_id -> available_qty``）。

    返回每辆车追加两个只读字段：``available_qty``（查不到该商品的库存记
    录一律记 0，不是当「有货」的默认值——宁可少发一张券，也不可对着一个
    不存在的库存记录发券）与 ``recoverable``（``available_qty > 0``）。
    输入列表与字典均不被修改（每条记录用浅拷贝追加字段）。
    """
    report: list[dict] = []
    for cart in abandoned_carts:
        product_id = cart.get("product_id")
        qty = available_inventory.get(product_id, 0)
        report.append({**cart, "available_qty": qty,
                       "recoverable": qty > 0})
    return report
