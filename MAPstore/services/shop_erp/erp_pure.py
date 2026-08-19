"""ERP 执行体里可独立求值的纯计算/决策函数（批次 F · wave-7 · 任务 S，TOP#8 燃尽）。

背景：``backend/app/packs/commerce/erp_handlers.py`` 的 ``UNBOUND_TOOLS`` 逐条
记录了旧执行体为什么绑不上统一注册表——多数理由是「纯计算和 DB 写入/HTTP/
审批流揉在一个函数体里，没有独立可 import 的纯函数」。本模块把这类工具里
能剥离出来的「给定已知输入 -> 算出确定输出」部分逐个提炼出来：

- 输入 = 原调用点当时已经读到的局部变量（不新增字段、不猜省份逻辑）。
- 输出 = 原调用点当时产出的值（字面结构原样保留，包括看起来像 bug 的地方）。
- 函数体是原内联代码的逐行搬移，不重写、不"顺手"改进。

DB 写入（建 ErpAgentRun/ErpAgentAction/ErpReplenishmentPlan 等）、HTTP 端点、
审批状态机全部原地保留在各自旧模块里；本模块只接住被抽出来的那一小块纯计算，
原调用点改为调用这里的函数（委托，不是复制两份）。

每个函数的 docstring 注明「旧执行体在哪」，方便审计。
"""
from __future__ import annotations

from typing import Any

# ---------------------------------------------------------------------------
# commerce.pricing.recheck
# ---------------------------------------------------------------------------


def recheck_margin(product_id: str, price_cents: float, old_cost: float,
                    new_cost: float) -> dict[str, Any]:
    """供应商报价变化后的毛利重算。

    旧执行体：``backend/app/packs/commerce/erp_triggers.py``
    ``_handle_supplier_offer_changed`` 里内嵌的 margin 计算表达式，逐行搬移。
    该函数体在原分支里紧跟着「查 product」这一步 DB 读，这里把查出来的
    ``product.price_cents`` 和事件 payload 里的新旧成本作为参数传入，
    DB 查询本身仍留在 ``_handle_supplier_offer_changed``。
    """
    margin = ((price_cents - new_cost) / price_cents if price_cents else 0)
    return {
        "product_id": product_id, "old_cost": old_cost,
        "new_cost": new_cost, "margin": round(margin, 4),
        "risk": "high" if margin < 0.25 else "low",
        "recommendation": ("review Shop price" if margin < 0.25
                            else "no action"),
    }


# ---------------------------------------------------------------------------
# commerce.fulfillment.prepare
# ---------------------------------------------------------------------------


def build_fulfillment_prepare_output(order_id: str, order_no: Any,
                                     revived: Any) -> dict[str, Any]:
    """已支付订单的履约准备建议。

    旧执行体：``erp_triggers.py:_handle_order_paid`` 里
    ``run.output_json`` 字面量构造，逐字搬移（recommendation 字符串是
    原样硬编码，不是本任务新写的业务判断）。
    """
    return {"order_id": order_id, "order_no": order_no,
            "recommendation": "ready_for_batch_fulfillment",
            "revived": bool(revived)}


# ---------------------------------------------------------------------------
# commerce.fulfillment.recover
# ---------------------------------------------------------------------------


def build_fulfillment_recover_result(run_output: dict | None) -> dict[str, Any]:
    """履约失败恢复方案审批通过后的执行结果构造。

    旧执行体：``MAPstore/services/shop_erp/api.py:approve_agent_run`` 里
    ``action.tool_name == "fulfillment.recover"`` 分支的两处字面量赋值
    （``action.output_json`` / ``run.output_json`` 的新增字段），逐行
    搬移。审批状态机（approval.status/reviewed_by/reviewed_at、
    run.status/completed_at、record_audit、db.commit）留在原分支里。
    """
    return {
        "action_output": {"approved": True,
                          "recommendation": "retry after stock review"},
        "run_output": {**(run_output or {}), "approved_for_manual_retry": True},
    }


# ---------------------------------------------------------------------------
# commerce.purchase.create_draft
# ---------------------------------------------------------------------------


def calc_replenishment_qty(available_stock: int, safety_stock: int) -> int:
    """补货数量。

    旧执行体：``MAPstore/services/shop_erp/api.py:approve_agent_run`` 里
    ``purchase.create_draft`` 分支的 ``qty = max(5, safety * 2 - stock)``，
    逐字搬移（含看起来随意的 "5" 和 "safety*2" 魔数——原样保留，不是本
    任务的判断范围）。
    """
    return max(5, safety_stock * 2 - available_stock)


def pick_best_supplier_offer(offers: list, reliability: dict[str, list[int]]):
    """按成本、交期、质量和历史准时率从候选报价里选一个。

    旧执行体：``MAPstore/services/shop_erp/api.py:_best_supplier_offer`` 内的
    ``weighted_cost`` 闭包 + ``min()`` 选择逻辑，逐行搬移。``offers`` 是
    已经查出来的候选报价行（ErpSupplierOffer ORM 对象或同形属性对象），
    ``reliability`` 是 {supplier_id: [total, on_time]} 的准时率统计——
    两者的 DB 查询/聚合仍留在 ``_best_supplier_offer`` 里，这里只接住
    「给定候选集合怎么选」这一步纯决策。
    """
    if not offers:
        return None, 0.0, "no active supplier offer"

    def weighted_cost(item):
        base = ((item.landed_cost_cents or item.unit_cost_cents)
                * max(item.fx_rate_to_usd, 0.0001)
                * (1 + min(item.lead_time_days, 365) / 1000)
                * (1 + max(0, 3 - item.quality_score) / 100))
        total, on_time = reliability.get(item.supplier_id, [0, 0])
        return base * (1 + (1 - on_time / total) * 0.2 if total else 1)

    offer = min(offers, key=lambda item: (weighted_cost(item), item.moq))
    score = ((offer.landed_cost_cents or offer.unit_cost_cents)
             * max(offer.fx_rate_to_usd, 0.0001))
    total, on_time = reliability.get(offer.supplier_id, [0, 0])
    reliability_note = (f" on_time={on_time}/{total}" if total
                        else " on_time=unrated")
    reason = (f"{offer.source_channel}; landed={offer.landed_cost_cents}"
              f" {offer.currency}; lead_time={offer.lead_time_days}d;"
              f" quality={offer.quality_score}/5;{reliability_note}")
    return offer, round(score, 4), reason


# ---------------------------------------------------------------------------
# commerce.replenishment.generate_plan
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# commerce.purchase.track
# ---------------------------------------------------------------------------

# 里程碑 -> 采购单跟踪状态。旧执行体：
# MAPstore/services/shop_erp/agent_dispatch.py:dispatch_event 里 purchase_order.*
# 前缀分支内联的 status_map 字面量，逐字搬移。公开（不加下划线）是因为
# agent_dispatch.py 自己也要用它给新建的 run 定初始状态（见该模块），两处
# 共用同一张表，不重复抄一份造成漂移。
PURCHASE_TRACK_STATUS_MAP: dict[str, str] = {
    "issued": "awaiting_confirmation",
    "confirmed": "tracking",
    "cancelled": "completed",
    "received": "completed",
}


def build_purchase_track_output(milestone: str, existing_milestones: list,
                                 current_status: str,
                                 now_iso: str) -> dict[str, Any]:
    """采购单里程碑追加后的新 ``milestones`` 列表 + 新状态。

    旧执行体：``MAPstore/services/shop_erp/agent_dispatch.py`` 的 ``dispatch_event``
    里 ``purchase_order.*`` 前缀分支（未收编进
    ``MAPstore.packs.commerce.erp_triggers.TRIGGER_TABLE``——见该模块
    ``UNCOLLECTED_EVENT_TYPES`` 的理由：这是有状态多事件累加器，与
    TRIGGER_TABLE『按 event_type 精确查表、单次派发』的模型不匹配，本次
    任务不动 TRIGGER_TABLE 结构）里 ``milestones.append(...)`` +
    ``status_map.get(...)`` 这两行，逐行搬移。这一小块是纯计算（给定当前
    output_json 里的 milestones 和这次里程碑，算出新 milestones/status），
    与「该不该新建/复用哪个 ErpAgentRun」的控制流无关，所以能在不碰
    TRIGGER_TABLE 结构的前提下单独抽出——``commerce.purchase.track``
    handler（``backend/app/packs/commerce/erp_handlers.py``）与
    ``agent_dispatch.py`` 原分支共用这一个函数。ErpAgentRun 的建/复用、
    ErpAgentAction 记账仍留在 ``agent_dispatch.py`` 原地不动。
    """
    milestones = list(existing_milestones) + [
        {"event": milestone, "at": now_iso}]
    return {"milestones": milestones,
            "status": PURCHASE_TRACK_STATUS_MAP.get(milestone, current_status)}


def build_replenishment_plan_fields(item: dict) -> dict[str, Any]:
    """把一条补货建议（purchase_suggestions 的 item）固化成计划字段。

    旧执行体：``MAPstore/services/shop_erp/api.py:generate_replenishment_plans``
    循环体内 ``plan.recommended_qty`` 到 ``plan.reason`` 这几行赋值，
    逐行搬移（confidence 映射表和 reason 拼接格式原样保留）。
    ``ErpReplenishmentPlan`` 的 upsert 查询、``_best_supplier_offer``
    调用仍留在原函数。
    """
    urgency = item.get("urgency", "ok")
    return {
        "recommended_qty": int(item["suggest_qty"]),
        "available_stock": int(item["stock"]),
        "reserved_stock": int(item.get("reserved_stock", 0)),
        "on_order": int(item.get("on_order", 0)),
        "forecast_daily": float(item.get("velocity_daily", 0)),
        "reorder_point": int(item.get("reorder_point", 0)),
        "confidence": {"urgent": 0.95, "soon": 0.8, "ok": 0.6}.get(
            urgency, 0.5),
        "reason": (f"{urgency}; 近30日销量 {item['sold_30d']}，"
                   f"库存 {item['stock']}，在途 {item.get('on_order', 0)}"),
    }
