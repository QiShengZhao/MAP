"""ERP 工具的执行体绑定（批次 F · wave-5 · 任务 L，A0 收尾）。

与 ``packs/assembly.py`` 的 ``_platform_handlers()`` 同一策略：**委托**旧世界
已经在跑的函数对象，不复制逻辑、不改行为。但 ERP 与平台工具的旧执行体形态
完全不同——平台旧注册表（``agent/runtime/tools.py``）本来就是「按名字精确
索引的 handler 表」，每个工具有独立、签名统一的 ``(ctx, **kwargs)`` 函数，
委托只是换一次查表。

ERP 没有这样一张表。读完 ``services/shop_erp/`` 后确认：15+1 个工具里，
真正**独立、纯函数、无需 db/auth**、且与工具声明的计算语义一致的旧实现，
只有 4 个（见 ``build_erp_handlers``）。其余的「执行体」全部以下列两种
形态之一存在，都不满足「同一函数对象、最薄参数适配」的委托条件：

1. **内嵌在别的函数体内的闭包/局部变量**，脱离外层调用上下文（如某个
   run 的 ``payload``/``product`` 局部变量）就无法独立求值——不存在可以
   单独 import 的函数对象。
2. **与 FastAPI 路由 / DB 会话 / 租户 auth 深度耦合**的分支代码（典型是
   ``services/shop_erp/api.py`` 的 ``approve_agent_run``），要么整段迁出
   （那是复制，不是委托），要么另起炉灶重写成纯函数（那是新写业务逻辑，
   本任务硬性禁止）。

诚实清单见 ``UNBOUND_TOOLS``：每一条都指向读到的具体代码位置和判断理由，
不是「没找到就跳过」。这与 ``assembly.py`` 模块注记的判断一致：ERP 执行体
的干净拆分是 TOP#8（dispatch_event 改造）的事，本任务只做「凡是已经存在的
干净函数就接上，凡是还没有的就诚实挂空」。
"""
from __future__ import annotations

from typing import Any

from app.engine.registry import Handler

# 统一名 → 未绑定理由。key 用统一注册表名（commerce.*），与
# ``registry.seal()`` 失败清单里 "{name} v{version}: no handler bound"
# 的 name 字段直接对应，方便测试逐条核对。
UNBOUND_TOOLS: dict[str, str] = {
    "commerce.pricing.recheck": (
        "旧执行体是 erp_triggers.py:_handle_supplier_offer_changed 里内嵌"
        "的 margin 重算表达式，和「建 ErpAgentRun/建 ErpAgentAction」的"
        "DB 写入逐行交织在一个 async 函数体内，没有独立可 import 的纯计算"
        "函数；把公式抄出来另建一个函数是复制逻辑，不是委托。"),
    "commerce.product.create_draft": (
        "旧执行体是 agent_runtime.py:start_source_import 里 ~150 行内联"
        "代码（是否新建/更新商品的判定、variant 对账、supplier offer "
        "记账），全部依赖该函数内部已经建好的 product/previous_snapshot"
        "等局部对象，不是以 (input) -> output 形态存在的独立函数。"),
    "commerce.listing.publish": (
        "旧执行体是 services/shop_erp/api.py:_create_listing_task —— 确实"
        "是可 import 的标准函数，但签名是 (ListingCreate, AuthContext, db)，"
        "统一注册表当前没有能提供真实 AuthContext/db 会话的调用约定；"
        "为了凑参数而现造一个 AuthContext 已经越过「薄适配」，是编造"
        "鉴权/会话获取的业务逻辑。"),
    "commerce.purchase.create_draft": (
        "旧执行体是 services/shop_erp/api.py:approve_agent_run 里"
        "`action.tool_name == \"purchase.create_draft\"` 分支（建"
        "ErpReplenishmentPlan、选供应商报价），内嵌在审批 API 端点函数"
        "体内，和 HTTP/DB 强耦合，无法单独委托。"),
    "commerce.inventory.adjust": (
        "旧执行体 services/shop_erp/stock_ops.py:atomic_adjust_stock 确实"
        "是独立函数，但它的必需参数（warehouse_id、mtype、reason）不在"
        "本工具声明的 input_schema（product_id/variant_id/delta）里——替"
        "它们编默认值是业务判断（该扣哪个仓、按什么movement类型记账），"
        "不是薄参数适配。"),
    "commerce.fulfillment.prepare": (
        "旧执行体是 erp_triggers.py:_handle_order_paid，recommendation 是"
        "硬编码字符串且和建 run/action 的 DB 写入交织在一起，没有独立的"
        "「prepare」计算函数可委托。"),
    "commerce.fulfillment.recover": (
        "旧执行体是 services/shop_erp/api.py:approve_agent_run 里"
        "`action.tool_name == \"fulfillment.recover\"` 分支，就是几行"
        "内联赋值 + 硬编码 recommendation 字符串，写在审批端点函数体内，"
        "不是独立函数。"),
    "commerce.inventory.get_available": (
        "旧执行体是 services/shop_erp/mcp_server.py:_handle_tool 里"
        "`name == \"inventory.get_available\"` 的一段内联查询代码，依赖"
        "该 dispatcher 函数体内已经拿到的 auth/db，不是独立函数；且这条"
        "MCP 分支只读暴露给编排引擎，与本工具在 ERP 业务侧的语义同名但"
        "不是同一个「旧执行体」。"),
    "commerce.replenishment.generate_plan": (
        "没有单独的『生成补货计划』函数：唯一相关的 ErpReplenishmentPlan"
        "构造代码内嵌在 api.py:approve_agent_run 的 purchase.create_draft"
        "分支里（见上一条），和 create_draft 共用同一段内联代码，没有可"
        "单独委托的边界。"),
    "commerce.purchase.track": (
        "工具声明的语义是『采购单生命周期里程碑』，对应旧世界的是"
        "agent_dispatch.py 里 `purchase_order.*` 前缀匹配分支——"
        "erp_triggers.py 的 UNCOLLECTED_EVENT_TYPES 已经明确记录这是个"
        "有状态多事件累加器，本阶段特意不收编。purchase_tracking.py 的 "
        "poll_purchase_shipment 名字相近但语义不同（是运单物流轮询，不是"
        "采购单里程碑），拿它顶替会挂错 handler、误导执行体来源。"),
    "commerce.purchase.follow_up": (
        "旧执行体拆成两半：purchase_patrol.py:_escalate_overdue 只建"
        "proposed 状态的 run/action（不执行 follow_up 本身）；真正发送"
        "跟进请求的 supplier_follow_up.py:send_follow_up 需要先查"
        "ErpSupplierFollowUpTask/ErpChannelConnection 两张表拼出 task/"
        "connection 对象，这些查表逻辑本身就是业务判断，不是薄适配能"
        "跳过的参数转换。"),
    "commerce.listing.unpublish": (
        "本次迁移新增声明（旧目录本没有下架工具，见 erp_tools.py 模块"
        "注记）。它的『真正执行体』理论上可以复用 _create_listing_task"
        "(action=\"unpublish\")，但拦路的是与 commerce.listing.publish"
        "完全相同的 AuthContext/db 会话缺口——同一理由，不重复展开。"),
}


def _erp_handlers() -> dict[str, Handler]:
    """统一名 → 旧执行体（同一函数对象，委托而非复制）。

    延迟导入：``services.shop_erp.agent_runtime`` 拉起 SQLAlchemy 模型和
    ``erp_ai`` 等重依赖，纯元数据校验的调用方不该被拖着初始化——与
    ``assembly._platform_handlers()`` 同一理由。

    只绑 4 个：旧世界里唯一存在、且真正独立、无需 db/auth 的纯函数
    （``_hash_payload`` / ``_normalize`` / ``_checks``）。其余见
    ``UNBOUND_TOOLS`` 逐条理由。
    """
    from services.shop_erp import agent_runtime as ar

    async def _snapshot_capture(payload: dict) -> dict[str, Any]:
        # 旧执行体：agent_runtime.start_source_import 里
        # `lambda _: {"snapshot_hash": snapshot_hash}` 用的就是
        # _hash_payload(payload) 的结果——直接委托同一个函数。
        return {"snapshot_hash": ar._hash_payload(payload)}  # noqa: SLF001

    async def _product_normalize(payload: dict) -> dict[str, Any]:
        # 旧执行体：`lambda _: _normalize(payload, channel)`。闭包版本从
        # 外层局部变量取 channel；这里从统一注册表的通用 input 里取同一
        # 字段，是最薄的参数适配，_normalize 本身逐字节委托。channel 的
        # 推导必须逐字符复刻 start_source_import 的写法（"unknown" 兜底
        # + strip + lower）——双写期两边行为一致靠的就是这种一致性，
        # 大小写归一差一步，"Amazon" 就会旧路通、新路断。
        channel = str(payload.get("source_channel") or "unknown").strip().lower()
        return ar._normalize(payload, channel)  # noqa: SLF001

    async def _compliance_check(normalized: dict) -> dict[str, Any]:
        # 旧执行体：`lambda _: _checks(normalized)`，直接委托。
        return ar._checks(normalized)  # noqa: SLF001

    async def _pricing_calculate(normalized: dict) -> dict[str, Any]:
        # 旧执行体：`lambda _: {"margin": checks["estimated_margin"],
        # "warnings": checks["warnings"]}`，其中 checks 就是同一次
        # _checks(normalized) 调用的结果（生产管线里两个工具共享一次
        # 调用；这里按工具边界各自求值，_checks 是纯函数，结果恒等）。
        result = ar._checks(normalized)  # noqa: SLF001
        return {"margin": result["estimated_margin"],
                "warnings": result["warnings"]}

    return {
        "commerce.source.snapshot.capture": _snapshot_capture,
        "commerce.product.normalize": _product_normalize,
        "commerce.compliance.check": _compliance_check,
        "commerce.pricing.calculate": _pricing_calculate,
    }


def build_erp_handlers() -> dict[str, Handler]:
    """对外入口：供 ``assembly.build_unified_registry(bind_erp_handlers=True)``
    调用。返回值不包含 ``UNBOUND_TOOLS`` 里的工具名——那些工具的
    ``handler`` 仍是 ``None``，seal() 会照实报「no handler bound」。
    """
    return _erp_handlers()
