"""ERP 工具的执行体绑定（批次 F · wave-5 · 任务 L，A0 收尾；
wave-7 · 任务 S，TOP#8 燃尽）。

与 ``packs/assembly.py`` 的 ``_platform_handlers()`` 同一策略：**委托**旧世界
已经在跑的函数对象，不复制逻辑、不改行为。但 ERP 与平台工具的旧执行体形态
完全不同——平台旧注册表（``agent/runtime/tools.py``）本来就是「按名字精确
索引的 handler 表」，每个工具有独立、签名统一的 ``(ctx, **kwargs)`` 函数，
委托只是换一次查表。

ERP 没有这样一张表。任务 L 阶段读完 ``services/shop_erp/`` 后确认：15+1
个工具里，真正**独立、纯函数、无需 db/auth**、且与工具声明的计算语义一致
的旧实现，只有 4 个（见 ``_erp_handlers`` 前四个）。任务 S 阶段把 12 个
UNBOUND_TOOLS 逐条重新过了一遍，把其中「内嵌纯计算/决策，只是没人把它
从 DB 写入里挖出来」的部分提炼进 ``services/shop_erp/erp_pure.py``，原
调用点改为调用提炼出的函数（委托，不是复制两份），再接上统一注册表——
新增 5 个绑定（``pricing.recheck`` / ``fulfillment.prepare`` /
``fulfillment.recover`` / ``purchase.create_draft`` /
``replenishment.generate_plan``）。

其余 7 个工具读完代码后确认「执行体本质上是带副作用的业务流程，没有可再
剥离的纯计算」或者「schema 与旧执行体所需参数不匹配」，理由见
``UNBOUND_TOOLS``——每一条都指向读到的具体代码位置、还剩什么副作用、
以及后续怎么绑（绑定方案 + 前置条件），不是「没找到就跳过」。
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from app.engine.registry import Handler

# 统一名 → 未绑定理由。key 用统一注册表名（commerce.*），与
# ``registry.seal()`` 失败清单里 "{name} v{version}: no handler bound"
# 的 name 字段直接对应，方便测试逐条核对。
UNBOUND_TOOLS: dict[str, str] = {
    "commerce.product.create_draft": (
        "已拆净分析：读完 agent_runtime.py:start_source_import 全部 ~260 行"
        "后，可抽的纯计算已经被抽干净——快照哈希(_hash_payload)、标准化"
        "(_normalize)、合规检查(_checks)三段在任务 L 阶段就各自绑成独立"
        "工具（source.snapshot.capture/product.normalize/compliance.check）"
        "了。create_draft 自己名下剩的是纯 DB 副作用：按 previous_snapshot"
        "判定 created/updated/proposed_update 三态、Product/ProductVariant"
        " upsert、ErpSupplierOffer 记账与价格历史追加、外部事件入队"
        "（enqueue_price_changed/enqueue_event）。这些判定读的是当次查询"
        "出来的行（previous_snapshot、product、existing_variants），离开"
        "这次查询就不成立，不是能预先算好塞进 input dict 的纯函数参数。"
        "绑定方案：等 TOP#8 dispatch_event 改造给统一注册表加上『handler"
        "可声明需要 db/auth session 注入』的调用约定后，把 start_source_"
        "import 里『product 落地』这一段（去掉 run/action 记账，那部分"
        "该由调用方/engine 侧统一记，不能留在 handler 里重复记两次）注册"
        "为 handler；前置：session 注入约定 + run/action 记账职责上移。"),
    "commerce.listing.publish": (
        "旧执行体是 services/shop_erp/api.py:_create_listing_task —— 确实"
        "是可 import 的标准函数，但签名是 (ListingCreate, AuthContext, db)，"
        "统一注册表当前没有能提供真实 AuthContext/db 会话的调用约定；"
        "为了凑参数而现造一个 AuthContext 已经越过「薄适配」，是编造"
        "鉴权/会话获取的业务逻辑。绑定方案：统一注册表加上 db/auth session"
        "注入约定后，直接委托 _create_listing_task 本体，只做入参从统一"
        "payload 到 ListingCreate 的薄适配；前置：(a) 调用约定能传真实"
        "AuthContext（tenant_id 从谁来、是否允许 system 身份代跑）"
        "(b) db 会话来自同一个 CATALOG 绑定库，不能现造一个假会话。"),
    "commerce.inventory.adjust": (
        "旧执行体 services/shop_erp/stock_ops.py:atomic_adjust_stock 确实"
        "是独立函数，但它的必需参数（warehouse_id、mtype、reason）不在"
        "本工具声明的 input_schema（product_id/variant_id/delta）里——替"
        "它们编默认值是业务判断（该扣哪个仓、按什么movement类型记账），"
        "不是薄参数适配。绑定方案：待 erp_tools.py 的 input_schema 补上"
        "warehouse_id/mtype/reason 三个必需字段（本次任务不改 ToolSpec，"
        "留给走 schema 变更审的人）后，直接委托 atomic_adjust_stock 本体；"
        "前置：schema 扩字段 + 决定谁来兜底 warehouse_id 默认值（读到"
        "_default_warehouse 有默认仓兜底逻辑，可参考但不能替 schema 决策"
        "本身）。"),
    "commerce.inventory.get_available": (
        "旧执行体是 services/shop_erp/mcp_server.py:_handle_tool 里"
        "`name == \"inventory.get_available\"` 的一段内联查询代码，依赖"
        "该 dispatcher 函数体内已经拿到的 auth/db，不是独立函数；且这条"
        "MCP 分支只读暴露给编排引擎，与本工具在 ERP 业务侧的语义同名但"
        "不是同一个「旧执行体」。已拆净分析：这条只读查询没有可抽的决策"
        "逻辑——全部是 SQLAlchemy 查询拼接 + 关联表（ErpWarehouse/Product）"
        "映射，不是计算，抽不出纯函数。绑定方案：只能整体委托（建议先把"
        "这段提成独立函数 query_available_inventory(db, auth, args) 供"
        "mcp_server.py 和统一注册表共用）；前置：db/auth 注入约定，以及"
        "『这条工具该绑 MCP 侧只读实现还是另建 ERP 业务侧同名查询』的产品"
        "语义判断——当前两处代码完全独立，绑哪个不是本任务能替定的。"),
    "commerce.purchase.track": (
        "工具声明的语义是『采购单生命周期里程碑』，对应旧世界的是"
        "agent_dispatch.py 里 `purchase_order.*` 前缀匹配分支——"
        "erp_triggers.py 的 UNCOLLECTED_EVENT_TYPES 已经明确记录这是个"
        "有状态多事件累加器，本阶段特意不收编。purchase_tracking.py 的 "
        "poll_purchase_shipment 名字相近但语义不同（是运单物流轮询，不是"
        "采购单里程碑），拿它顶替会挂错 handler、误导执行体来源。绑定"
        "方案：留到 TRIGGER_TABLE 支持『按 event_type 前缀匹配 + 在已有"
        "run.output_json['milestones'] 上追加』这种非精确查表模型的下一"
        "阶段（和 Playbook DSL 一起设计），本任务不动 TRIGGER_TABLE 结构"
        "所以不能提前收编；前置：TRIGGER_TABLE 的匹配模型扩展。"),
    "commerce.purchase.follow_up": (
        "旧执行体拆成两半：purchase_patrol.py:_escalate_overdue 只建"
        "proposed 状态的 run/action（不执行 follow_up 本身）；真正发送"
        "跟进请求的 supplier_follow_up.py:send_follow_up 需要先查"
        "ErpSupplierFollowUpTask/ErpChannelConnection 两张表拼出 task/"
        "connection 对象，这些查表逻辑本身就是业务判断，不是薄适配能"
        "跳过的参数转换。已拆净分析：_escalate_overdue 里唯一的纯计算是"
        "days_late = max(0, int((now - po.expected_at).total_seconds()"
        "// 86400))，这一步产出的是『生成 proposed 状态跟进任务』阶段的"
        "展示字段，不是 purchase.follow_up 工具本身的执行体，抽出来意义"
        "有限。真正的『发起跟进』发生在 approve_agent_run 通过之后调用"
        "send_follow_up(task, connection)——task/connection 该选哪个是"
        "业务判断，不是把已有局部变量传进去的薄适配。绑定方案：db/auth"
        "session 注入约定就位后，直接委托 send_follow_up 本体，handler"
        "内部只做『按 po_id 查 task/connection』这一步的薄适配；前置：注入"
        "约定 + 确认『查 task/connection』允许放在 handler 侧（如果这一步"
        "本身要走审批链就不能这么简化）。"),
    "commerce.listing.unpublish": (
        "本次迁移新增声明（旧目录本没有下架工具，见 erp_tools.py 模块"
        "注记）。它的『真正执行体』理论上可以复用 _create_listing_task"
        "(action=\"unpublish\")，但拦路的是与 commerce.listing.publish"
        "完全相同的 AuthContext/db 会话缺口——同一理由，不重复展开。"
        "绑定方案：与 commerce.listing.publish 共用同一次 session 注入"
        "约定落地后一并接线（同一个 _create_listing_task，只是 action 参数"
        "不同），无需单独设计；前置同 listing.publish 那条。"),
}


def _erp_handlers() -> dict[str, Handler]:
    """统一名 → 旧执行体（同一函数对象，委托而非复制）。

    延迟导入：``services.shop_erp.agent_runtime`` / ``erp_pure`` 拉起
    SQLAlchemy 模型等重依赖，纯元数据校验的调用方不该被拖着初始化——与
    ``assembly._platform_handlers()`` 同一理由。

    任务 L 绑了 4 个：旧世界里唯一存在、且真正独立、无需 db/auth 的纯函数
    （``_hash_payload`` / ``_normalize`` / ``_checks``）。
    任务 S 从内嵌在 DB 写入/审批流里的代码中提炼出 5 个新的纯计算函数
    （见 ``services/shop_erp/erp_pure.py``），补齐到 9 个。其余见
    ``UNBOUND_TOOLS`` 逐条理由。
    """
    from services.shop_erp import agent_runtime as ar
    from services.shop_erp import erp_pure as pure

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

    async def _pricing_recheck(payload: dict) -> dict[str, Any]:
        # 旧执行体：erp_triggers.py:_handle_supplier_offer_changed 里的
        # margin 重算，已提炼为 erp_pure.recheck_margin。原分支里这几个
        # 字段来自事件 payload 和查出来的 product 行；统一注册表侧从通用
        # payload 里取同名字段，是最薄的参数适配。
        return pure.recheck_margin(
            str(payload.get("product_id") or ""),
            float(payload.get("price_cents") or 0),
            float(payload.get("old_landed_cost_cents") or 0),
            float(payload.get("new_landed_cost_cents") or 0))

    async def _fulfillment_prepare(payload: dict) -> dict[str, Any]:
        # 旧执行体：erp_triggers.py:_handle_order_paid 里的 output_json
        # 构造，已提炼为 erp_pure.build_fulfillment_prepare_output。
        return pure.build_fulfillment_prepare_output(
            str(payload.get("order_id") or ""),
            payload.get("order_no"), payload.get("revived"))

    async def _fulfillment_recover(payload: dict) -> dict[str, Any]:
        # 旧执行体：services/shop_erp/api.py:approve_agent_run 里
        # fulfillment.recover 分支审批通过后的结果构造，已提炼为
        # erp_pure.build_fulfillment_recover_result。这里只返回
        # action_output 部分——run_output 的合并（**run_output, ...）
        # 需要调用方已有的 run.output_json，由 erp_pure 函数原样接收
        # payload 里透传的 run_output 字段。
        result = pure.build_fulfillment_recover_result(
            payload.get("run_output"))
        return result["action_output"]

    async def _purchase_create_draft(payload: dict) -> dict[str, Any]:
        # 旧执行体：services/shop_erp/api.py:approve_agent_run 里
        # purchase.create_draft 分支的 qty 计算（erp_pure.
        # calc_replenishment_qty）+ _best_supplier_offer 的报价选择决策
        # （erp_pure.pick_best_supplier_offer）。原函数对候选报价行用
        # 属性访问（item.landed_cost_cents），统一注册表传进来的是可
        # JSON 序列化的 dict 列表，这里用 SimpleNamespace 做最薄的属性
        # 适配，不改选择逻辑本身。
        stock = int(payload.get("available_stock", 0))
        safety = int(payload.get("safety_stock", 0))
        qty = pure.calc_replenishment_qty(stock, safety)
        raw_offers = payload.get("supplier_offers") or []
        offers = [SimpleNamespace(**o) for o in raw_offers]
        reliability = {k: list(v) for k, v in
                       (payload.get("supplier_reliability") or {}).items()}
        offer, score, reason = pure.pick_best_supplier_offer(
            offers, reliability)
        return {"recommended_qty": qty,
                "supplier_offer_id": getattr(offer, "id", "") if offer else "",
                "supplier_score": score, "supplier_reason": reason}

    async def _replenishment_generate_plan(payload: dict) -> dict[str, Any]:
        # 旧执行体：services/shop_erp/api.py:generate_replenishment_plans
        # 循环体内的计划字段构造，已提炼为 erp_pure.
        # build_replenishment_plan_fields。payload 形状即原函数里的
        # `item`（purchase_suggestions 产出的一条补货建议）。
        return pure.build_replenishment_plan_fields(payload)

    return {
        "commerce.source.snapshot.capture": _snapshot_capture,
        "commerce.product.normalize": _product_normalize,
        "commerce.compliance.check": _compliance_check,
        "commerce.pricing.calculate": _pricing_calculate,
        "commerce.pricing.recheck": _pricing_recheck,
        "commerce.fulfillment.prepare": _fulfillment_prepare,
        "commerce.fulfillment.recover": _fulfillment_recover,
        "commerce.purchase.create_draft": _purchase_create_draft,
        "commerce.replenishment.generate_plan": _replenishment_generate_plan,
    }


def build_erp_handlers() -> dict[str, Handler]:
    """对外入口：供 ``assembly.build_unified_registry(bind_erp_handlers=True)``
    调用。返回值不包含 ``UNBOUND_TOOLS`` 里的工具名——那些工具的
    ``handler`` 仍是 ``None``，seal() 会照实报「no handler bound」。
    """
    return _erp_handlers()
