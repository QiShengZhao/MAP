"""ERP 工具的执行体绑定（批次 F · wave-5 · 任务 L，A0 收尾；
wave-7 · 任务 S，TOP#8 燃尽；二期收口第一波，UNBOUND_TOOLS 7→1 封口）。

与 ``packs/assembly.py`` 的 ``_platform_handlers()`` 同一策略：**委托**旧世界
已经在跑的函数对象，不复制逻辑、不改行为。但 ERP 与平台工具的旧执行体形态
完全不同——平台旧注册表（``agent/runtime/tools.py``）本来就是「按名字精确
索引的 handler 表」，每个工具有独立、签名统一的 ``(ctx, **kwargs)`` 函数，
委托只是换一次查表。

ERP 没有这样一张表。任务 L 阶段读完 ``MAPstore/services/shop_erp/`` 后确认：15+1
个工具里，真正**独立、纯函数、无需 db/auth**、且与工具声明的计算语义一致
的旧实现，只有 4 个（见 ``_erp_handlers`` 前四个）。任务 S 阶段把 12 个
UNBOUND_TOOLS 逐条重新过了一遍，把其中「内嵌纯计算/决策，只是没人把它
从 DB 写入里挖出来」的部分提炼进 ``MAPstore/services/shop_erp/erp_pure.py``，原
调用点改为调用提炼出的函数（委托，不是复制两份），再接上统一注册表——
新增 5 个绑定（``pricing.recheck`` / ``fulfillment.prepare`` /
``fulfillment.recover`` / ``purchase.create_draft`` /
``replenishment.generate_plan``），剩 7 个。

本波（二期收口第一波）把 7 个里能诚实绑定的 6 个收编：

- **session 注入约定**（``ErpSession`` / ``_require_session``，见下）：
  之前 ``listing.publish`` / ``listing.unpublish`` / ``inventory.adjust`` /
  ``inventory.get_available`` / ``purchase.follow_up`` 卡的是「统一注册表
  没有能提供真实 db/auth 会话的调用约定」——现在约定落地：调用方（持有
  真实 ``AsyncSession`` 与已鉴权 ``AuthContext`` 的编排层）在调用前把
  ``ErpSession`` 实例塞进 ``payload["__session__"]``，handler 只读不造。
  这不是新造一层「ToolContext」类型（那个已经被 ``agent/runtime/tools.py``
  占用，语义是给 Runner 的沙箱/emit/usage 那一整套，与 ERP handler 需要的
  db+auth 不是一回事，硬套会引入不相关字段），而是延续本模块已有的
  「payload 里取字段」的薄适配惯例，只是新增一个约定俗成的保留键。
- **schema 扩字段**（``inventory.adjust``，见 ``erp_tools.py``）：补上
  ``warehouse_id`` / ``mtype`` / ``reason`` 三个必需字段，不给默认值。
- **纯计算再提炼**（``purchase.track``）：``agent_dispatch.py`` 的
  ``purchase_order.*`` 前缀分支里「里程碑追加 + 状态推导」那一小段与
  「该不该新建/复用 run」的控制流无关，单独抽成
  ``erp_pure.build_purchase_track_output``，不触碰
  ``erp_triggers.TRIGGER_TABLE`` 结构（那部分仍然诚实地留在
  ``erp_triggers.UNCOLLECTED_EVENT_TYPES`` 里，见该模块）。

三期 3C6-1（本波）绑掉最后 1 个（``commerce.product.create_draft``）：
二期记录的卡点是「抽出去要么双写一份，要么先把 run/action 记账职责上移」。
实测重读 ``start_source_import`` 后确认：「product 落地」段（previous_
snapshot 三态判定 → Product/ProductVariant upsert → ErpSupplierOffer 记账
与价格历史）自身**不含** run/action/审批记账——``_action`` 调用、
``ErpAgentApproval``、``run.output_json`` 全在该段边界之外，两边共享的只是
四个输入值（payload/normalized/channel/external_id）与四个输出值（product/
operation/offer_ids/changed_offers）。因此按本模块既有先例（``stock_ops.
query_available_inventory`` / ``erp_pure.*``）做「提炼 + 原调用点委托」即可，
不需要动 run/action 记账：段落整体提炼为 ``agent_runtime.persist_product_
draft``（statement 级逐字节搬运），``start_source_import`` 原地改为调用它
（同一函数对象），本模块 handler 也委托它。``UNBOUND_TOOLS`` 自此清零，
seal 16/16。
"""
from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Awaitable, Callable

Handler = Callable[[dict], Awaitable[Any]]


@dataclass(frozen=True)
class ErpSession:
    """ERP handler 的 db/auth 会话注入约定（本波新增）。

    统一注册表的 handler 协议是 ``(payload: dict) -> awaitable``（见模块
    docstring）；凡是要碰真实数据库的 ERP 工具，db/auth 绝不能在本模块里
    现造——那等于编造鉴权/会话获取的业务逻辑，是「诚实绑定」明确禁止的。
    约定：调用方（持有真实 ``AsyncSession`` 与已经验证过的
    ``app.api.deps.AuthContext`` 的编排层——工作流节点、未来
    dispatch_event 收编、或任何组装真实执行环境的入口）在调用前构造一个
    ``ErpSession`` 塞进 ``payload["__session__"]``。

    字段类型故意不标注为 ``AsyncSession`` / ``AuthContext`` 的具体类型
    （用 ``Any``）——避免本模块顶层因此拉起 FastAPI/DB 依赖链，与模块现有
    的延迟 import 策略一致。
    """

    db: Any
    auth: Any


def _require_session(payload: dict) -> ErpSession:
    """从 payload 里取出调用方注入的真实会话；缺失时 fail-loud。

    宁可让这次工具调用直接报错，也不能悄悄用 ``db=None`` 造成诡异的下游
    异常，或者现造一个假 ``auth`` 蒙混过去——同 ``engine/registry.py``
    ``_validate_key_template`` 的 fail-loud 立场一致。
    """
    session = payload.get("__session__")
    if (not isinstance(session, ErpSession) or session.db is None
            or session.auth is None):
        raise ValueError(
            "this commerce.* handler touches real ERP data and requires "
            "an ErpSession (db + auth) injected via payload['__session__']; "
            "construct it from the caller's already-authenticated "
            "AsyncSession/AuthContext — never fabricate one inside "
            "erp_handlers.py (see ErpSession docstring)")
    return session

# 统一名 → 未绑定理由。key 用统一注册表名（commerce.*），与
# ``registry.seal()`` 失败清单里 "{name} v{version}: no handler bound"
# 的 name 字段直接对应，方便测试逐条核对。
#
# 三期 3C6-1 清零。最后一项 ``commerce.product.create_draft`` 的二期卡点
# 记录（「与 run/action 记账共享局部变量/事务，抽出去要么双写要么先上移
# 记账职责」）经实测重读推翻——「product 落地」段自身不含记账语句，按
# 既有「提炼 + 原调用点委托」先例绑定即可，见模块 docstring 3C6-1 一节
# 与 ``agent_runtime.persist_product_draft`` 的提炼说明；完整历史理由见
# git 历史中本字典的旧条目。此后任何工具想进这个字典，必须带上同样具体
# 的、指认到代码行为的理由——空泛的「太复杂」不算。
UNBOUND_TOOLS: dict[str, str] = {}


def _erp_handlers() -> dict[str, Handler]:
    """统一名 → 旧执行体（同一函数对象，委托而非复制）。

    延迟导入：``MAPstore.services.shop_erp.agent_runtime`` / ``erp_pure`` 拉起
    SQLAlchemy 模型等重依赖，纯元数据校验的调用方不该被拖着初始化——与
    ``assembly._platform_handlers()`` 同一理由。

    任务 L 绑了 4 个：旧世界里唯一存在、且真正独立、无需 db/auth 的纯函数
    （``_hash_payload`` / ``_normalize`` / ``_checks``）。
    任务 S 从内嵌在 DB 写入/审批流里的代码中提炼出 5 个新的纯计算函数
    （见 ``MAPstore/services/shop_erp/erp_pure.py``），补齐到 9 个。二期收口第一波
    靠『session 注入约定』（``ErpSession``）与两处小提炼
    （``stock_ops.query_available_inventory`` /
    ``erp_pure.build_purchase_track_output``）又绑了 6 个，补齐到 15 个。
    三期 3C6-1 提炼 ``agent_runtime.persist_product_draft`` 绑掉最后的
    ``commerce.product.create_draft``，补齐到 16/16 全量。
    """
    from MAPstore.services.shop_erp import agent_runtime as ar
    from MAPstore.services.shop_erp import erp_pure as pure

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
        # 旧执行体：MAPstore/services/shop_erp/api.py:approve_agent_run 里
        # fulfillment.recover 分支审批通过后的结果构造，已提炼为
        # erp_pure.build_fulfillment_recover_result。这里只返回
        # action_output 部分——run_output 的合并（**run_output, ...）
        # 需要调用方已有的 run.output_json，由 erp_pure 函数原样接收
        # payload 里透传的 run_output 字段。
        result = pure.build_fulfillment_recover_result(
            payload.get("run_output"))
        return result["action_output"]

    async def _purchase_create_draft(payload: dict) -> dict[str, Any]:
        # 旧执行体：MAPstore/services/shop_erp/api.py:approve_agent_run 里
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
        # 旧执行体：MAPstore/services/shop_erp/api.py:generate_replenishment_plans
        # 循环体内的计划字段构造，已提炼为 erp_pure.
        # build_replenishment_plan_fields。payload 形状即原函数里的
        # `item`（purchase_suggestions 产出的一条补货建议）。
        return pure.build_replenishment_plan_fields(payload)

    # ---------------------------------------------------------------
    # 以下 6 个是二期收口第一波新绑的执行体（UNBOUND_TOOLS 7→1）。
    # 除 purchase.track 外都需要真实 db/auth——按 ErpSession 约定从
    # payload["__session__"] 取，取不到就 fail-loud（见 _require_session）。
    # 每个函数体内部才 import 各自需要的旧模块（而不是在 _erp_handlers()
    # 顶部一次性 import）：MAPstore.services.shop_erp.api 会拉起 FastAPI router 与
    # 一大票依赖，只有真正调用这些 handler 时才值得付这个初始化成本，与
    # 已有的 ar/pure 延迟 import 是同一策略在函数体粒度上的延伸。
    # ---------------------------------------------------------------

    async def _listing_publish(payload: dict) -> dict[str, Any]:
        # 旧执行体：MAPstore/services/shop_erp/api.py:_create_listing_task
        # (ListingCreate(action="publish"), auth, db)，直接委托——db/auth
        # 来自 ErpSession，不由本函数现造。这里只做统一 payload 到
        # ListingCreate 的薄适配。
        from MAPstore.services.shop_erp.api import ListingCreate, _create_listing_task  # noqa: SLF001

        session = _require_session(payload)
        body = ListingCreate(
            product_id=str(payload.get("product_id") or ""),
            action="publish",
            target_channel=str(payload.get("channel") or "self"))
        return await _create_listing_task(body, session.auth, session.db)  # noqa: SLF001

    async def _listing_unpublish(payload: dict) -> dict[str, Any]:
        # 旧执行体：同上的 _create_listing_task，只是 action="unpublish"——
        # 这是 commerce.listing.publish 的补偿工具（erp_tools.py 迁移新增
        # 声明），与 publish 共用同一个函数对象，不是第二份实现。
        from MAPstore.services.shop_erp.api import ListingCreate, _create_listing_task  # noqa: SLF001

        session = _require_session(payload)
        body = ListingCreate(
            product_id=str(payload.get("product_id") or ""),
            action="unpublish",
            target_channel=str(payload.get("channel") or "self"))
        return await _create_listing_task(body, session.auth, session.db)  # noqa: SLF001

    async def _inventory_adjust(payload: dict) -> dict[str, Any]:
        # 旧执行体：MAPstore/services/shop_erp/stock_ops.py:atomic_adjust_stock，
        # 直接委托。warehouse_id/mtype/reason 现在是 input_schema 的必需
        # 字段（见 erp_tools.py 的『schema 扩字段』改动），不再需要
        # handler 自己编默认值。
        from MAPstore.services.shop_erp.stock_ops import atomic_adjust_stock

        session = _require_session(payload)
        new_qty = await atomic_adjust_stock(
            session.db, session.auth.tenant_id,
            str(payload.get("warehouse_id") or ""),
            str(payload.get("product_id") or ""),
            str(payload.get("variant_id") or ""),
            int(payload.get("delta") or 0),
            str(payload.get("mtype") or ""),
            str(payload.get("reason") or ""),
            ref_id=str(payload.get("ref_id") or ""),
            by=str(getattr(session.auth, "user_id", "") or ""),
            to_warehouse_id=str(payload.get("to_warehouse_id") or ""))
        return {"new_qty": new_qty}

    async def _inventory_get_available(payload: dict) -> dict[str, Any]:
        # 旧执行体：原内嵌在 MAPstore/services/shop_erp/mcp_server.py:_handle_tool
        # 的 inventory.get_available 分支，本波已提炼为 stock_ops.
        # query_available_inventory（委托，不是复制两份）——mcp_server.py
        # 与本 handler 现在共用同一个函数。只读，不需要写权限判断。
        from MAPstore.services.shop_erp.stock_ops import query_available_inventory

        session = _require_session(payload)
        return await query_available_inventory(session.db, session.auth, payload)

    async def _purchase_follow_up(payload: dict) -> dict[str, Any]:
        # 旧执行体：MAPstore/services/shop_erp/supplier_follow_up.py:
        # ensure_follow_up_task——对应 erp_tools.py 声明的工具语义『对
        # 逾期采购单生成供应商催交/跟进动作』（生成任务，不是发送 webhook；
        # 真正发 webhook 的 send_follow_up 由 follow_up_loop 后台工作者
        # 异步调用，见 approve_agent_run 里 purchase.follow_up 分支同样只
        # 调 ensure_follow_up_task，不直接调 send_follow_up）。supplier_id
        # 缺省时按 po_id 查一次 ErpPurchaseOrder 取得——这是 approve_agent_
        # run 原分支就有的同一步简单查找，不是新造的业务判断。
        from sqlalchemy import select

        from MAPstore.backend.domain.erp_models import ErpPurchaseOrder
        from MAPstore.services.shop_erp.supplier_follow_up import ensure_follow_up_task

        session = _require_session(payload)
        po_id = str(payload.get("po_id") or "")
        run_id = str(payload.get("run_id") or "")
        supplier_id = str(payload.get("supplier_id") or "")
        if po_id and not supplier_id:
            po = await session.db.scalar(select(ErpPurchaseOrder).where(
                ErpPurchaseOrder.tenant_id == session.auth.tenant_id,
                ErpPurchaseOrder.id == po_id))
            supplier_id = po.supplier_id if po else ""
        task = await ensure_follow_up_task(
            session.db, tenant_id=session.auth.tenant_id, run_id=run_id,
            purchase_order_id=po_id, supplier_id=supplier_id,
            request_json={"run_id": run_id, "po_id": po_id})
        return {"task_id": task.id, "status": task.status,
                "provider": task.provider}

    async def _product_create_draft(payload: dict) -> dict[str, Any]:
        # 旧执行体：agent_runtime.start_source_import 中段的「product 落地」
        # 段，三期 3C6-1 已提炼为 agent_runtime.persist_product_draft
        # （statement 级逐字节搬运；start_source_import 原调用点现在调用的
        # 就是同一个函数对象——委托，不是复制两份）。db/auth 按 ErpSession
        # 约定注入；channel/normalized 的推导逐字符复刻 start_source_import
        # 的写法（同 _product_normalize 的一致性理由），包括入口处对
        # source_channel/external_product_id 的必填校验——落地段在旧世界
        # 永远跑在这条校验之后，保持同一前置条件是忠实，不是新增逻辑。
        session = _require_session(payload)
        # __session__ 是调用约定的保留键，不是工具输入的一部分；落地段会把
        # payload 原样写进 ErpSupplierOffer.payload（JSON 列），必须先剥掉，
        # 否则 ErpSession（携带 AsyncSession/AuthContext）会在 flush 时因
        # 不可 JSON 序列化直接炸，或者更糟——把会话对象序列化进业务表。
        clean = {k: v for k, v in payload.items() if k != "__session__"}
        channel = str(clean.get("source_channel") or "unknown").strip().lower()
        external_id = str(clean.get("external_product_id") or "").strip()
        if not channel or not external_id:
            raise ValueError(
                "source_channel and external_product_id are required")
        normalized = ar._normalize(clean, channel)  # noqa: SLF001
        landing = await ar.persist_product_draft(
            session.db, session.auth, payload=clean, normalized=normalized,
            channel=channel, external_id=external_id)
        # 返回形状 = 旧世界 _action(..., "product.create_draft") 的
        # output_json 逐字段（含 active 恒为 False 的原样语义——草稿落地
        # 从不直接上架，上架走 listing.publish 的审批流）。
        return {"product_id": landing["product"].id, "active": False,
                "operation": landing["operation"]}

    async def _purchase_track(payload: dict) -> dict[str, Any]:
        # 旧执行体：MAPstore/services/shop_erp/agent_dispatch.py 的
        # purchase_order.* 前缀分支里的里程碑追加逻辑，已提炼为
        # erp_pure.build_purchase_track_output（纯函数，不需要 db/auth）。
        from datetime import datetime

        now_iso = str(payload.get("now") or datetime.utcnow().isoformat())
        return pure.build_purchase_track_output(
            str(payload.get("milestone") or ""),
            list(payload.get("milestones") or []),
            str(payload.get("status") or ""), now_iso)

    return {
        "commerce.source.snapshot.capture": _snapshot_capture,
        "commerce.product.create_draft": _product_create_draft,
        "commerce.product.normalize": _product_normalize,
        "commerce.compliance.check": _compliance_check,
        "commerce.pricing.calculate": _pricing_calculate,
        "commerce.pricing.recheck": _pricing_recheck,
        "commerce.fulfillment.prepare": _fulfillment_prepare,
        "commerce.fulfillment.recover": _fulfillment_recover,
        "commerce.purchase.create_draft": _purchase_create_draft,
        "commerce.replenishment.generate_plan": _replenishment_generate_plan,
        "commerce.listing.publish": _listing_publish,
        "commerce.listing.unpublish": _listing_unpublish,
        "commerce.inventory.adjust": _inventory_adjust,
        "commerce.inventory.get_available": _inventory_get_available,
        "commerce.purchase.follow_up": _purchase_follow_up,
        "commerce.purchase.track": _purchase_track,
    }


def build_erp_handlers() -> dict[str, Handler]:
    """对外入口：供 ``assembly.build_unified_registry(bind_erp_handlers=True)``
    调用。三期 3C6-1 起 ``UNBOUND_TOOLS`` 清零，返回值覆盖 ERP pack 全部
    16 个工具（15 个旧目录迁移 + 1 个新增补偿工具 listing.unpublish）。

    需要真实 db/auth 的 handler（listing.publish/unpublish、
    inventory.adjust、inventory.get_available、purchase.follow_up、
    product.create_draft）在真正被调用时要求 payload 里带 ``ErpSession``
    （见 ``_require_session``）——没带会在调用时抛 ``ValueError``，而不是
    在这里、在 seal() 时报错：seal() 只检查『handler 是不是 None』，不检查
    『handler 被调用时会不会因为拿不到会话而失败』，这两者是不同阶段的
    校验，职责不重叠。
    """
    return _erp_handlers()
