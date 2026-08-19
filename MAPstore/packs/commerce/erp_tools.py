"""ERP 15 个业务工具（``MAPstore/services/shop_erp/agent_tools.py``）的统一注册表契约。

双写迁移的**声明侧**（与 ``packs/platform/tools.py`` 同一策略）：旧目录继续
驱动 ERP 生产流程，这里把四字段旧契约（name/risk/requires_approval/description）
升格为完整 ``ToolSpec``——reversibility 与补偿是逐个人工判断的，不是转换的。

判定记录（异议请先改这里再改代码）：

- **纯计算/只读类**（normalize / compliance.check / pricing.calculate /
  pricing.recheck / inventory.get_available / fulfillment.prepare /
  replenishment.generate_plan）：reversible。不落业务状态，重跑无害。
- **草稿/提案类**（product.create_draft / purchase.create_draft /
  fulfillment.recover / purchase.follow_up）：reversible——产出是草稿或
  待审提案，删掉即完全还原；真正的外部动作发生在人审之后的下游。
- **listing.publish**：compensable。下架可以恢复状态，但商品已经对
  storefront 暴露过——非完全还原。补偿工具 ``commerce.listing.unpublish``
  是本次迁移**新增**的声明（旧目录没有下架工具，这正是「补齐回滚语义」
  要补的洞），执行体接线时落地。
- **inventory.adjust**：reversible（反向调整可完全还原台账数字），但保持
  legacy 的 critical + 强制审批——可逆不等于低风险，库存扣穿的下游效应
  （超卖）不在这个工具的补偿范围内。
- **snapshot.capture / purchase.track**：reversible，追加型记录。

``effect_signals`` 暂全部留空：outcome 归因要等结构化证据链（缺口 TOP#2）
与 ``decision_outcomes`` 接线后才有消费方，届时逐个补上并由 seal 校验。

幂等键沿用 legacy 执行器的 ``{run_id}:{tool}`` 粒度（见
``agent_executor.py:35``），实体级细化（如 ``{product_id}``）在有真实
handler 时一并做——现在细化没有执行体验证，等于写了没人跑的承诺。
"""
from __future__ import annotations

from agent.engine.contracts import (ApprovalRule, Compensation, DomainPack,
                                  ToolSpec)

DOMAIN = "commerce"

# 旧目录名 → 统一注册表名（统一名 = "commerce." + 旧名）。
LEGACY_NAME_MAP = {
    "source.snapshot.capture": "commerce.source.snapshot.capture",
    "product.normalize": "commerce.product.normalize",
    "compliance.check": "commerce.compliance.check",
    "pricing.calculate": "commerce.pricing.calculate",
    "pricing.recheck": "commerce.pricing.recheck",
    "product.create_draft": "commerce.product.create_draft",
    "listing.publish": "commerce.listing.publish",
    "purchase.create_draft": "commerce.purchase.create_draft",
    "inventory.adjust": "commerce.inventory.adjust",
    "fulfillment.prepare": "commerce.fulfillment.prepare",
    "fulfillment.recover": "commerce.fulfillment.recover",
    "inventory.get_available": "commerce.inventory.get_available",
    "replenishment.generate_plan": "commerce.replenishment.generate_plan",
    "purchase.track": "commerce.purchase.track",
    "purchase.follow_up": "commerce.purchase.follow_up",
}

_OBJ = {"type": "object"}


def _spec(legacy_name: str, description: str, *, risk: str,
          approval: ApprovalRule, reversibility: str,
          input_schema: dict | None = None,
          compensation: Compensation | None = None) -> ToolSpec:
    name = LEGACY_NAME_MAP[legacy_name]
    return ToolSpec(
        name=name, version=1, domain=DOMAIN, description=description,
        input_schema=input_schema or _OBJ, output_schema=_OBJ,
        risk=risk, approval=approval, reversibility=reversibility,
        compensation=compensation,
        idempotency_key="{run_id}:" + name)


def build_tools() -> tuple[ToolSpec, ...]:
    return (
        _spec("source.snapshot.capture", "保存供应源商品原始快照",
              risk="low", approval=ApprovalRule.never(),
              reversibility="reversible",
              input_schema={"type": "object", "properties": {
                  "source_channel": {"type": "string"},
                  "external_product_id": {"type": "string"}},
                  "required": ["source_channel", "external_product_id"]}),
        _spec("product.normalize", "标准化标题、价格、图片和 SKU",
              risk="low", approval=ApprovalRule.never(),
              reversibility="reversible"),
        _spec("compliance.check", "检查认证、敏感词和商品风险",
              risk="medium", approval=ApprovalRule.never(),
              reversibility="reversible"),
        _spec("pricing.calculate", "计算采购成本、目标售价和毛利",
              risk="medium", approval=ApprovalRule.never(),
              reversibility="reversible"),
        _spec("pricing.recheck", "供应商报价变化后重新检查毛利和售价风险",
              risk="medium", approval=ApprovalRule.never(),
              reversibility="reversible"),
        _spec("product.create_draft", "创建自有 Shop 商品草稿",
              risk="medium", approval=ApprovalRule.never(),
              reversibility="reversible"),
        _spec("listing.publish", "发布商品到自有 Shop",
              risk="high", approval=ApprovalRule.mandatory(),
              reversibility="compensable",
              input_schema={"type": "object", "properties": {
                  "product_id": {"type": "string"},
                  "channel": {"type": "string"}},
                  "required": ["product_id"]},
              compensation=Compensation(
                  tool="commerce.listing.unpublish",
                  arg_mapping={"product_id": "$input.product_id"})),
        _spec("purchase.create_draft", "创建采购单草稿",
              risk="high", approval=ApprovalRule.mandatory(),
              reversibility="reversible"),
        _spec("inventory.adjust", "调整实物库存",
              risk="critical", approval=ApprovalRule.mandatory(),
              reversibility="reversible",
              # 批次 F 收尾：燃尽 UNBOUND_TOOLS 的「schema 扩字段过审」项。
              # 旧执行体 MAPstore/services/shop_erp/stock_ops.py:atomic_adjust_stock
              # 的必需参数——之前只声明了 product_id/variant_id/delta，
              # 少了 warehouse_id（调哪个仓）、mtype（记账用的库存流水类型，
              # 如 manual_adjust/fulfill_out）、reason（审计要看的调整原因）
              # 三个字段，导致这三者只能由 handler 内部编默认值，那是业务
              # 判断不是参数适配。语义与风险：warehouse_id 缺失或指向不存在
              # 的仓不会静默创建新库存记录（atomic_adjust_stock 首次建仓
              # 逻辑本身受行锁保护），但选错仓会扣错仓的库存——三个字段都
              # 设为必需，不给隐式默认值，逼调用方（LLM/剧本）显式决定，
              # 而不是让 handler 猜「该扣哪个仓」这种资损敏感判断。
              input_schema={"type": "object", "properties": {
                  "product_id": {"type": "string"},
                  "variant_id": {"type": "string"},
                  "warehouse_id": {"type": "string"},
                  "delta": {"type": "integer"},
                  "mtype": {"type": "string"},
                  "reason": {"type": "string"},
                  "ref_id": {"type": "string"},
                  "to_warehouse_id": {"type": "string"}},
                  "required": ["product_id", "delta", "warehouse_id",
                               "mtype", "reason"]}),
        _spec("fulfillment.prepare", "分析已支付订单并准备履约建议",
              risk="medium", approval=ApprovalRule.never(),
              reversibility="reversible"),
        _spec("fulfillment.recover", "为履约失败生成恢复方案",
              risk="high", approval=ApprovalRule.mandatory(),
              reversibility="reversible"),
        _spec("inventory.get_available", "读取商品可用、预占和在途库存",
              risk="low", approval=ApprovalRule.never(),
              reversibility="reversible"),
        _spec("replenishment.generate_plan",
              "根据销量和供应商报价生成补货计划",
              risk="medium", approval=ApprovalRule.never(),
              reversibility="reversible"),
        _spec("purchase.track",
              "跟踪采购单生命周期里程碑（下发/确认/取消/收货）",
              risk="low", approval=ApprovalRule.never(),
              reversibility="reversible"),
        _spec("purchase.follow_up", "对逾期采购单生成供应商催交/跟进动作",
              risk="medium", approval=ApprovalRule.mandatory(),
              reversibility="reversible"),
        # ---- 迁移新增：publish 的补偿工具（legacy 目录没有下架动作） ----
        ToolSpec(
            name="commerce.listing.unpublish", version=1, domain=DOMAIN,
            description="把商品从自有 Shop 下架（listing.publish 的补偿）",
            input_schema={"type": "object", "properties": {
                "product_id": {"type": "string"}},
                "required": ["product_id"]},
            output_schema=_OBJ,
            risk="medium", approval=ApprovalRule.never(),
            reversibility="reversible",       # 再 publish 即还原
            idempotency_key="{run_id}:commerce.listing.unpublish"),
    )


def build_pack() -> DomainPack:
    """ERP 业务工具 pack。信号与剧本随 dispatch_event 改造（TOP#8）迁入。"""
    return DomainPack(name=DOMAIN, tools=build_tools(), signals=(),
                      playbooks=())
