"""3A0-2「0 行引擎改动」判据 + 引擎六不变量的可静态断言子集。

背景（F遗-9）：SEO pack 接入时号称「0 行引擎改动」，但判据只写在提交信息里，
没有 CI 断言守着——下一次改动完全可能悄悄破例而无人发现。本文件把判据钉进
CI：既守「domain pack 接入引擎代码改动 = 0 行」这句契约设计验收标准
（``agent/engine/contracts.py`` 模块 docstring），也守
``docs/phase2/dev/agent.md`` §3 的六条引擎不变量里能被静态断言的部分。

--------------------------------------------------------------------------
六条不变量原文（``docs/phase2/dev/agent.md`` §3，CI 会拦你）与本文件落法：
--------------------------------------------------------------------------

#1 引擎代码**不得出现领域字面量**（"commerce"/"seo"/"sku"/"url"）
   —— CI grep 断言扫 agent/engine/
   落法：本文件的断言 A（``test_no_unallowlisted_domain_literals_in_engine``）
   对 agent/engine/**/*.py 做逐行大小写不敏感扫描，命中
   commerce/seo/erp/shop/pricing/cart 六词中任一者且不在显式 allowlist
   （见下方 ``ALLOWLIST``）即判失败；另加
   ``test_engine_does_not_import_packs`` 静态断言引擎不反向 import
   ``app.packs``（AST 级，比 grep 更抗花样写法）。

#2 ``observation_window`` / ``activation_lag`` / ``attribution`` **无默认值**
   —— Playbook 加载器缺字段即拒绝加载
   落法：``test_playbook_time_and_attribution_fields_have_no_default``
   直接反射 ``contracts.Playbook`` 的 dataclass 字段定义，断言这三个字段
   没有 ``default``/``default_factory``——比引用现有加载器测试更强：字段改名
   不会漏测，改成有默认值会被立刻抓到，且不依赖 YAML 加载路径是否被测试到。

#3 ``irreversible`` 工具必须有 ``preview`` 且 ``approval.always=True``
   —— 工具注册期校验，违反抛异常
   落法：``test_irreversible_tool_without_preview_or_mandatory_approval_rejected``
   直接构造一个违规 ``ToolSpec``，断言抛出 ``ContractError``（自包含，不依赖
   ``test_engine_contracts.py`` 是否被人误删）。

#4 ``external`` 信号必须配 ``noise``（含 ``min_detectable_effect``）
   —— 信号注册期校验
   落法：``test_external_signal_without_noise_rejected`` 同上模式，直接构造
   违规 ``SignalSpec`` 断言抛出 ``ContractError``。

#5 RSI 对 ``Constraint`` / ``ApprovalRule`` / ``EvalSuite.gate_threshold``
   **只读** —— 权限层隔离 + 拦截测试
   落法：**不能自包含静态断言**——这是贯穿「RSI 每条写路径都必须先过
   ``assert_rsi_may_apply()`` 这道闸」的接线属性，不是单个数据类的构造期
   校验，脱离真实写路径的孤立测试测不出「有没有漏接线」。
   已由 ``backend/tests/test_engine_rsi_guard.py`` 覆盖
   （对 ``ProtectedResource`` 的每个成员 × 每种 ``RSIChangeKind`` 做穷举拦截
   测试，直接对应 plan.md §6 出口指标「触碰 L-X 的尝试拦截率 100%」）。
   本文件的 ``test_rsi_readonly_invariant_has_dedicated_coverage`` 只断言
   那份测试文件仍然存在，并且其中确实包含
   ``APPROVAL_RULES`` / ``EVAL_GATE_THRESHOLD`` 两个受保护资源——防止它被
   误删或改弱后此不变量悄悄失去覆盖。
   **未决问题**：``ProtectedResource`` 枚举里没有一个显式叫
   ``CONSTRAINT`` 的成员，只有语义更宽的 ``GUARDRAILS``；``contracts.py``
   的 ``Constraint`` dataclass 是否被 ``GUARDRAILS`` 覆盖是按约定推断，
   不是按名字断言出来的——留给验收者确认这条映射关系是否需要显式化。

#6 ``Environment.inject()`` **禁止直写数据库** —— CI 断言；必须走真实业务链路
   落法：**部分静态可断言，部分不能**。
   - 可断言部分：``test_engine_env_does_not_import_db_session`` 用 AST
     断言 ``agent/engine/env/`` 下不 import 任何 sqlalchemy
     会话相关符号——engine 层连「有没有能力直写库」这件事本身都不该具备。
   - 不能断言部分：「``inject()`` 必须真的走通埋点接口→下单 API→支付回调
     →履约」是一条要接真实业务链路的端到端属性，只存在于具体 domain pack
     的 Environment 实现里（``app/packs/*/sim.py``），不在
     ``agent/engine/`` 范围内，因此不属于「引擎纯净度」测试的管辖——
     engine 层本身只定义抽象 ``Environment`` Protocol 和一个不碰任何
     I/O 的参照实现 ``SimpleEnvironment``（其「inject 只追加事件日志、
     不直接改 state」的行为已由既有测试
     ``test_engine_env.py::test_inject_appends_to_event_log_without_mutating_state``
     覆盖，此处仅断言该测试文件存在，理由同 #5）。domain pack 级别的
     「真走链路」核验属于 packs 侧的测试范畴，不在本次 3A0-2 的边界内。

--------------------------------------------------------------------------
断言 A（域无关性）现状扫描方法论
--------------------------------------------------------------------------

对 agent/engine/**/*.py 逐行做大小写不敏感的子串扫描，命中词表
``DOMAIN_LITERALS`` 中任一者视为命中。命中分两类：

- ``kind="coincidence"``（变量名/单词巧合，误伤）：命中词是某个无关英文
  单词或标识符的子串（如 ``log_excerpt`` 含 "erp"、``underperform`` 含
  "erp"），与领域概念（ERP 系统等）无关。这类允许永久留在 allowlist。
- ``kind="grandfathered_doc"``（文档/注释里的真实领域词提及，非误伤）：
  这些行确实在讨论电商/SEO 域作为设计动机的例子（如 contracts.py 顶部
  「本文件字段经过电商与 SEO 双域校验」），或引用了真实存在的 domain pack
  模块路径作为例证（如 ``MAPstore.packs.commerce.rsi_round``）。它们**不是**
  变量名巧合，是有意的领域词使用——但都是纯文档性质，不构成引擎运行时对
  具体领域的代码依赖。由于任务边界不允许改动 ``agent/engine/``
  任何文件，这些暂时进 allowlist 放行，但在此明确标注为「真污染候选，
  非误伤」，等待验收者决策是否要求 domain pack owner 改写措辞（如把具体
  领域名换成完全抽象的占位符）。**新增此类命中不会被这份 allowlist
  自动放行**——allowlist 按 (文件, 行号) 精确定位且存了行内容快照
  （``snippet``），行内容变了 allowlist 条目就失效，测试会失败并要求
  重新登记，杜绝「以后随便加词却蹭到旧豁免」。

允许显式豁免的机制到此为止；allowlist 本身**只应减不应增**（新代码一律
不允许再引入领域字面量，哪怕是 grandfathered_doc 类型）。
"""
from __future__ import annotations

import ast
import dataclasses
import pathlib
from dataclasses import dataclass

import pytest

from agent.engine.contracts import (
    ApprovalRule, ContractError, Playbook, SignalSpec, ToolSpec,
)
from agent.engine.rsi.guard import ProtectedResource

_TESTS_DIR = pathlib.Path(__file__).resolve().parent
ENGINE_ROOT = _TESTS_DIR.parent.parent / "agent" / "engine"

# 至少必须覆盖这六个领域字面量（任务书 §断言A 的最低要求）；可以更多，不能更少。
DOMAIN_LITERALS: tuple[str, ...] = (
    "commerce", "seo", "erp", "shop", "pricing", "cart",
)


@dataclass(frozen=True)
class AllowlistEntry:
    path: str          # 相对 ENGINE_ROOT 的 posix 路径
    line: int           # 1-indexed
    literal: tuple[str, ...]   # 命中的领域字面量（可能不止一个）
    kind: str            # "coincidence" | "grandfathered_doc"
    snippet: str          # 审计时该行 strip() 后的内容，用于漂移检测
    reason: str


@dataclass(frozen=True)
class TokenCoincidenceAllowlist:
    """Compact exact-line registration for one repeated safe identifier.

    Every registered line must contain ``token`` and may contain the matched
    domain literal only inside that token.  Moving a line therefore creates a
    new unregistered hit, while adding a real domain word on a registered line
    still fails the guard.
    """
    path: str
    lines: frozenset[int]
    literal: str
    token: str
    reason: str


# ---------------------------------------------------------------------
# 现状扫描结果（2026-08-17 审计，agent/engine 全量 28 处命中）。
# 分类见文件头「断言 A 现状扫描方法论」。
# ---------------------------------------------------------------------
ALLOWLIST: tuple[AllowlistEntry, ...] = (
    AllowlistEntry(
        path="__init__.py", line=3, literal=("commerce", "seo"),
        kind="grandfathered_doc",
        snippet='铁律：**本包内不得出现任何领域字面量**（"commerce" / "seo" / "sku" / "url" ...）。',
        reason=(
            "不变量#1 铁律条款本身：列举被禁字面量作为示例来陈述规则，是元描述"
            "（描述规则的规则），不是引擎对具体领域的业务逻辑依赖。删掉例子会"
            "削弱这段文档的可读性；是否改写成不含字面量的措辞（例如把示例词表"
            "整体移到本测试文件的 DOMAIN_LITERALS 里，模块 docstring 只引用"
            "'见 test_engine_purity.py'）留给验收者判断。"
        ),
    ),
    AllowlistEntry(
        path="registry.py", line=4, literal=("shop", "erp"),
        kind="grandfathered_doc",
        snippet="``MAPstore/services/shop_erp/agent_tools.py`` 装 15 个业务工具（有手无脑），两套元数据、",
        reason=(
            "引用一期遗留 ERP 工具注册表的真实文件路径，用于解释「现在有两套"
            "注册表」的历史背景与迁移动机（本模块是收编后的目标形态）。是"
            "面向读者的历史说明，不是引擎运行时对该路径的代码依赖——本模块"
            "并不 import 这个路径。可考虑改写为不点名具体路径的泛化表述。"
        ),
    ),
    AllowlistEntry(
        path="playbook.py", line=10, literal=("seo",),
        kind="grandfathered_doc",
        snippet="电商的假设去跑 SEO。",
        reason=(
            "解释「activation_lag/observation_window/attribution 故意不给"
            "默认值」这一设计决策（对应不变量#2）时，用『拿电商假设去跑 SEO'"
            "会错』作反例说明为什么不能有默认值——是不变量#2 存在原因的教学"
            "性说明，不是引擎逻辑里对具体领域的分支判断。"
        ),
    ),
    AllowlistEntry(
        path="contracts.py", line=3, literal=("seo",),
        kind="grandfathered_doc",
        snippet="X 应用（电商 / 内容SEO / ...）通过 Tools · Signals · Playbooks · Objectives ·",
        reason=(
            "contracts.py 模块 docstring 说明六件套契约的设计方法论："
            "『接入第二个 domain 时引擎代码改动 = 0 行』是验收标准，而验收"
            "标准本身是靠拿两个真实域（电商/SEO）反复校验取值空间得出的——"
            "这句话在描述契约设计过程，不是契约本身依赖这两个域。"
        ),
    ),
    AllowlistEntry(
        path="contracts.py", line=8, literal=("seo",),
        kind="grandfathered_doc",
        snippet="因此本文件的所有字段都经过「电商」与「内容/SEO」双域校验；标 ``[C1]``~``[C6]``",
        reason="同 contracts.py:3，同一段方法论说明的延续句。",
    ),
    AllowlistEntry(
        path="contracts.py", line=9, literal=("seo",),
        kind="grandfathered_doc",
        snippet="的字段是被 SEO 域打出来的洞——若只按电商设计，这些字段不会存在。",
        reason="同 contracts.py:3，说明 [C1]~[C6] 标记字段是被 SEO 域倒逼出来的，属设计溯源说明。",
    ),
    AllowlistEntry(
        path="contracts.py", line=352, literal=("seo",),
        kind="grandfathered_doc",
        snippet="电商 7 天见效、单元独立；SEO 12 周见效、页面因内链而耦合。",
        reason=(
            "``Playbook`` docstring 解释为什么三个时间/归因字段不给默认值"
            "（不变量#2），用电商/SEO 两个真实场景的数值差异做对比说明——"
            "教学性举例，非代码依赖。"
        ),
    ),
    AllowlistEntry(
        path="contracts.py", line=388, literal=("seo",),
        kind="grandfathered_doc",
        snippet="两者必须分开 [C2]：合成一个字段的话，SEO 剧本要么把 14 天「未生效期」",
        reason="``settle_offset_seconds`` 属性文档，解释 [C2] 拆分动机时举 SEO 场景为例，同上性质。",
    ),
    AllowlistEntry(
        path="contracts.py", line=414, literal=("seo",),
        kind="grandfathered_doc",
        snippet="``quota`` 是 SEO 域逼出来的第四种 [C5]，但电商同样受益：",
        reason="``Constraint`` docstring 说明 quota 类型是被 SEO 域倒逼出来的第四种约束类型，设计溯源说明，同上性质。",
    ),
    AllowlistEntry(
        path="eval/e2e.py", line=215, literal=("commerce", "cart"),
        kind="grandfathered_doc",
        snippet="生产的域（如 commerce cart_recovery）必须默认提供它，见",
        reason=(
            "``PerturbationCheck`` docstring 举例说明「真正跑到生产的域"
            "必须默认提供扰动检查」，用真实存在的 commerce.cart_recovery"
            "剧本具体化例子，帮助读者理解抽象规则——不是引擎逻辑分支。"
            "可考虑改写为『某个已上生产的 domain pack』等抽象表述。"
            "（行号 211→215：TASK 3B6-3 在本文件前部给 EpisodeResult 加了"
            "latency_ms 字段、给 run_case_layer_c 的 Score 构造加了一行"
            "latency_score，整体下移 4 行，内容未变，见下条同款说明。）"
        ),
    ),
    AllowlistEntry(
        path="eval/e2e.py", line=216, literal=("commerce",),
        kind="grandfathered_doc",
        snippet="``MAPstore.packs.commerce.rsi_round``。",
        reason=(
            "上一行例子的模块路径延续，指向真实存在的"
            " backend/app/packs/commerce/rsi_round.py，同 e2e.py:215 性质"
            "（行号 211→212 变为 215→216，同上条理由）。"
        ),
    ),
    AllowlistEntry(
        path="rsi/code_path.py", line=88, literal=("erp",),
        kind="coincidence",
        snippet="log_excerpt: str",
        reason="`log_excerpt` 字段名中的 'erp' 是 'exc-erp-t' 的词内子串巧合，与领域词 ERP 系统无关。",
    ),
    AllowlistEntry(
        path="rsi/model_path.py", line=71, literal=("commerce", "cart"),
        kind="grandfathered_doc",
        snippet='``"commerce.cart_recovery.decider.model"``）——``change_gate.',
        reason=(
            "``ModelRouteChange.target`` 字段文档举例说明这个标识符『长什么'"
            "样』，字符串本身只是示例值，不参与本模块任何逻辑判断——模块"
            "docstring 明确写『本模块域无关，不解释它的领域含义』。可考虑"
            "换成完全抽象的占位符如 <domain>.<entity>.decider.model。"
        ),
    ),
    AllowlistEntry(
        path="rsi/propose.py", line=54, literal=("erp",),
        kind="coincidence",
        snippet="underperform = summary.avg_actual_delta < summary.avg_expected_delta * 0.5",
        reason="`underperform` 中的 'erp' 是英文单词内部子串巧合（und-erp-erform），与领域词无关。",
    ),
    AllowlistEntry(
        path="rsi/propose.py", line=55, literal=("erp",),
        kind="coincidence",
        snippet="if not underperform:",
        reason="同 propose.py:54，同一变量名的巧合子串。",
    ),
    AllowlistEntry(
        path="rsi/propose.py", line=188, literal=("erp",),
        kind="coincidence",
        snippet='f"samples is underperforming; pilot signal supports "',
        reason="`underperforming` 同样含 'erp' 子串巧合，出现在 rationale 文案里。",
    ),
    AllowlistEntry(
        path="rsi/propose.py", line=207, literal=("erp",),
        kind="coincidence",
        snippet='f"samples is underperforming; step {tool!r} has not "',
        reason="同 propose.py:188，同一巧合。",
    ),
    AllowlistEntry(
        path="rsi/sandbox_bridge.py", line=34, literal=("erp",),
        kind="coincidence",
        snippet="stdout/stderr 尾巴塞进 ``log_excerpt`` 供人复核，不允许吞掉异常后编一个",
        reason="`log_excerpt` 字段名子串巧合，模块 docstring 中提及该字段。",
    ),
    AllowlistEntry(
        path="rsi/sandbox_bridge.py", line=127, literal=("erp",),
        kind="coincidence",
        snippet="log_excerpt = _tail(exec_result.stdout, exec_result.stderr)",
        reason="同上，`log_excerpt` 变量赋值，代码中的字段名子串巧合。",
    ),
    AllowlistEntry(
        path="rsi/sandbox_bridge.py", line=135, literal=("erp",),
        kind="coincidence",
        snippet="log_excerpt=log_excerpt,",
        reason="同上，构造 SandboxReport 时传入 log_excerpt 关键字参数。",
    ),
    AllowlistEntry(
        path="rsi/sandbox_bridge.py", line=143, literal=("erp",),
        kind="coincidence",
        snippet='log_excerpt=f"{log_excerpt}\\n(junit xml parse failed: {exc})",',
        reason="同上。",
    ),
    AllowlistEntry(
        path="rsi/sandbox_bridge.py", line=149, literal=("erp",),
        kind="coincidence",
        snippet="log_excerpt=log_excerpt,",
        reason="同上。",
    ),
    AllowlistEntry(
        path="rsi/sandbox_bridge.py", line=184, literal=("erp",),
        kind="coincidence",
        snippet='log_excerpt=_tail(out, f"{err}\\n(pytest subprocess timed "',
        reason="同上，_run_via_subprocess 降级路径中的同一字段名。",
    ),
    AllowlistEntry(
        path="rsi/sandbox_bridge.py", line=188, literal=("erp",),
        kind="coincidence",
        snippet="log_excerpt = _tail(proc.stdout, proc.stderr)",
        reason="同上。",
    ),
    AllowlistEntry(
        path="rsi/sandbox_bridge.py", line=191, literal=("erp",),
        kind="coincidence",
        snippet="log_excerpt=log_excerpt,",
        reason="同上。",
    ),
    AllowlistEntry(
        path="rsi/sandbox_bridge.py", line=199, literal=("erp",),
        kind="coincidence",
        snippet='log_excerpt=f"{log_excerpt}\\n(junit xml parse failed: {exc})",',
        reason="同上。",
    ),
    AllowlistEntry(
        path="rsi/sandbox_bridge.py", line=204, literal=("erp",),
        kind="coincidence",
        snippet="log_excerpt=log_excerpt,",
        reason="同上，_run_via_subprocess 末尾返回值构造。",
    ),
    AllowlistEntry(
        path="rsi/text_path.py", line=6, literal=("commerce",),
        kind="grandfathered_doc",
        snippet="domain pack 的事（见 ``MAPstore.packs.commerce.prompt_variants``），不在本",
        reason=(
            "模块 docstring 举例说明『变体文本怎么写』是 domain pack 的事，"
            "引用真实存在的 backend/app/packs/commerce/prompt_variants.py"
            "作为例证——同 e2e.py:211-212 性质，非引擎逻辑依赖。"
        ),
    ),
)


# ``fingerprint`` contains the character sequence ``erp`` but denotes a
# cryptographic/content digest, never the ERP domain.  These two generic RSI
# seams use that standard term repeatedly.  Register the exact audited lines
# as one token-coincidence batch instead of duplicating an identical reason
# across dozens of AllowlistEntry objects.
TOKEN_COINCIDENCE_ALLOWLIST: tuple[TokenCoincidenceAllowlist, ...] = (
    TokenCoincidenceAllowlist(
        path="rsi/memory_rag_optimization_seam.py",
        lines=frozenset({
            122, 130, 151, 176, 247, 257, 314, 315, 324, 327, 343, 360,
            370, 371, 381, 396, 405, 435, 439, 451, 455, 462, 466, 472,
            524, 527, 549, 552, 562, 563, 564, 568, 572, 577, 623, 624,
            641, 642, 645, 650, 655, 672, 673, 678, 688, 692, 693, 703,
            719, 724,
        }),
        literal="erp", token="fingerprint",
        reason=("`fingerprint` 是内容摘要术语，其中 `erp` 仅为词内字符序列，"
                "与 ERP 业务域无关。"),
    ),
    TokenCoincidenceAllowlist(
        path="rsi/workflow_experiment_adapter.py",
        lines=frozenset({
            151, 155, 160, 195, 214, 236, 245, 253, 279, 303, 327, 347,
            378, 390, 399, 420, 422, 443, 478, 511, 516, 597, 610, 615,
            620, 627, 628, 675, 679, 702, 703, 721, 725, 730, 742, 744,
            749,
        }),
        literal="erp", token="fingerprint",
        reason=("`fingerprint` 是内容摘要术语，其中 `erp` 仅为词内字符序列，"
                "与 ERP 业务域无关。"),
    ),
)

_ALLOWLIST_INDEX: dict[tuple[str, int], AllowlistEntry] = {
    (e.path, e.line): e for e in ALLOWLIST
}
_TOKEN_COINCIDENCE_INDEX: dict[tuple[str, int], TokenCoincidenceAllowlist] = {
    (entry.path, line): entry
    for entry in TOKEN_COINCIDENCE_ALLOWLIST
    for line in entry.lines
}


def _iter_engine_py_files() -> list[pathlib.Path]:
    assert ENGINE_ROOT.is_dir(), f"engine root not found: {ENGINE_ROOT}"
    return sorted(ENGINE_ROOT.rglob("*.py"))


def _scan_for_domain_literals() -> list[tuple[str, int, str, tuple[str, ...]]]:
    """返回 (相对路径, 行号, 原始行, 命中的字面量列表) 列表。"""
    hits: list[tuple[str, int, str, tuple[str, ...]]] = []
    for path in _iter_engine_py_files():
        rel = path.relative_to(ENGINE_ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            lower = line.lower()
            matched = tuple(lit for lit in DOMAIN_LITERALS if lit in lower)
            if matched:
                hits.append((rel, lineno, line, matched))
    return hits


# --------------------------------------------------------------------- 元测试

def test_domain_literal_list_covers_required_minimum():
    """防止有人为了让测试变绿而悄悄削减词表。"""
    required = {"commerce", "seo", "erp", "shop", "pricing", "cart"}
    assert required <= set(DOMAIN_LITERALS)


def test_engine_root_resolves_to_expected_directory():
    assert ENGINE_ROOT.name == "engine"
    assert (ENGINE_ROOT / "contracts.py").is_file()


# ----------------------------------------------------- 断言 A：域无关性（不变量#1）

def test_no_unallowlisted_domain_literals_in_engine():
    """agent/engine/**/*.py 不得出现未登记的领域字面量。

    大小写不敏感，注释与 docstring 同罪。命中且未在 ALLOWLIST 精确登记
    (文件, 行号) 的，一律判为新增污染，直接失败——这是防「以后随便加词」
    的主闸；已登记条目还会做行内容漂移检测（见下方
    test_allowlist_entries_match_current_source）。
    """
    unexpected: list[str] = []
    for rel, lineno, line, matched in _scan_for_domain_literals():
        entry = _ALLOWLIST_INDEX.get((rel, lineno))
        token_entry = _TOKEN_COINCIDENCE_INDEX.get((rel, lineno))
        if entry is None and token_entry is not None:
            lowered = line.lower()
            if (matched == (token_entry.literal,)
                    and token_entry.token in lowered
                    and token_entry.literal not in lowered.replace(
                        token_entry.token, "")):
                continue
        if entry is None:
            unexpected.append(
                f"{rel}:{lineno}: {line.strip()!r} matches {matched} "
                "and is NOT in ALLOWLIST"
            )
    assert not unexpected, (
        "agent/engine/ 中出现未登记的领域字面量（六不变量第 1 条）。\n"
        "若确认是变量名巧合，登记为 kind='coincidence'；若是文档举例，"
        "登记为 kind='grandfathered_doc' 并说明理由；若是真正的领域业务逻辑"
        "混入引擎，禁止修改 engine/，报给验收者决策。\n\n"
        + "\n".join(unexpected)
    )


def test_allowlist_entries_match_current_source():
    """allowlist 条目的行内容漂移检测。

    每条 allowlist 都存了审计时的行内容快照（``snippet``）。若那一行后来
    被改动过（哪怕只是措辞微调），说明这条豁免可能已经不再适用（该行
    可能不再含领域字面量，也可能换了个完全不同的领域词），必须重新审计
    并更新 allowlist——不允许旧豁免静默覆盖新内容。
    """
    drifted: list[str] = []
    missing: list[str] = []
    for entry in ALLOWLIST:
        full_path = ENGINE_ROOT / entry.path
        if not full_path.is_file():
            missing.append(f"{entry.path}: file no longer exists")
            continue
        lines = full_path.read_text(encoding="utf-8").splitlines()
        if entry.line > len(lines):
            missing.append(
                f"{entry.path}:{entry.line}: file now has only "
                f"{len(lines)} lines"
            )
            continue
        actual = lines[entry.line - 1].strip()
        if actual != entry.snippet:
            drifted.append(
                f"{entry.path}:{entry.line}: allowlist snippet stale\n"
                f"    expected: {entry.snippet!r}\n"
                f"    actual:   {actual!r}"
            )
    for entry in TOKEN_COINCIDENCE_ALLOWLIST:
        full_path = ENGINE_ROOT / entry.path
        if not full_path.is_file():
            missing.append(f"{entry.path}: file no longer exists")
            continue
        lines = full_path.read_text(encoding="utf-8").splitlines()
        for lineno in entry.lines:
            if lineno > len(lines):
                missing.append(
                    f"{entry.path}:{lineno}: file now has only {len(lines)} lines")
                continue
            lowered = lines[lineno - 1].lower()
            if (entry.token not in lowered
                    or entry.literal in lowered.replace(entry.token, "")):
                drifted.append(
                    f"{entry.path}:{lineno}: token coincidence no longer exact"
                )
    assert not (drifted or missing), (
        "allowlist 条目与当前源码不一致，需要重新审计并更新 "
        "backend/tests/test_engine_purity.py 的 ALLOWLIST：\n"
        + "\n".join(drifted + missing)
    )


def test_engine_does_not_import_packs():
    """不变量#1 的另一种拦法（任务书给的例子）：引擎不许倒着依赖 domain pack。

    AST 级检查，比字符串 grep 更抗花样写法（``import app.packs``、
    ``from app.packs import x``、``from MAPstore.packs.commerce import y`` 等
    变体都能抓到）。
    """
    offenders: list[str] = []
    for path in _iter_engine_py_files():
        rel = path.relative_to(ENGINE_ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "app.packs" or alias.name.startswith("app.packs."):
                        offenders.append(f"{rel}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "app.packs" or mod.startswith("app.packs."):
                    offenders.append(f"{rel}: from {mod} import ...")
    assert not offenders, (
        "agent/engine/ 反向依赖了 domain pack（不变量#1 的接线版本，"
        "引擎绝不能 import app.packs 下任何东西）：\n" + "\n".join(offenders)
    )


# --------------------------------------------------------- 不变量#2：无默认值

def test_playbook_time_and_attribution_fields_have_no_default():
    """activation_lag / observation_window / attribution 三字段不得有默认值。

    直接反射 contracts.Playbook 的 dataclass 字段定义——比依赖 YAML 加载器
    是否被正确测试更强的静态保证：字段被改名不会漏测，改成有默认值会被
    立刻抓到，且完全不依赖 playbook.py 加载路径本身有没有被跑到。
    """
    fields_by_name = {f.name: f for f in dataclasses.fields(Playbook)}
    for name in ("activation_lag", "observation_window", "attribution"):
        assert name in fields_by_name, f"Playbook lost field {name!r}?"
        f = fields_by_name[name]
        assert f.default is dataclasses.MISSING, (
            f"Playbook.{name} 不应有默认值（不变量#2）：{f.default!r}"
        )
        assert f.default_factory is dataclasses.MISSING, (  # type: ignore[comparison-overlap]
            f"Playbook.{name} 不应有默认 default_factory（不变量#2）"
        )


# ------------------------------------------------ 不变量#3：irreversible 强制审批+预览

def test_irreversible_tool_without_preview_or_mandatory_approval_rejected():
    """irreversible 工具缺 preview 或缺 approval.always=True 必须在构造期拒绝。"""
    with pytest.raises(ContractError):
        ToolSpec(
            name="x.y.z", version=1, domain="x", description="d",
            input_schema={}, output_schema={}, risk="high",
            approval=ApprovalRule.never(),  # 违反：不可逆动作却不强制审批
            reversibility="irreversible",
            idempotency_key="{run_id}",
        )


def test_irreversible_tool_without_preview_rejected_even_with_mandatory_approval():
    with pytest.raises(ContractError):
        ToolSpec(
            name="x.y.z", version=1, domain="x", description="d",
            input_schema={}, output_schema={}, risk="high",
            approval=ApprovalRule.mandatory(),
            reversibility="irreversible",
            idempotency_key="{run_id}",
            preview=None,  # 违反：不可逆动作却没有 preview
        )


# ---------------------------------------------------- 不变量#4：external 信号必配 noise

def test_external_signal_without_noise_rejected():
    with pytest.raises(ContractError):
        SignalSpec(
            name="x.rank", domain="x", entity="e", bucket="1d",
            unit="position", agg="avg", origin="external", source="s",
            # noise 缺省为 None ——违反不变量#4
        )


# ----------------------------------------- 不变量#5/#6 中不能自包含静态断言的部分

def test_rsi_readonly_invariant_has_dedicated_coverage():
    """不变量#5（RSI 对 Constraint/ApprovalRule/EvalSuite.gate_threshold 只读）
    是贯穿全部 RSI 写路径接线的属性测试，不是单个数据类的构造期校验，
    脱离真实写路径的孤立测试测不出「有没有漏接线」，因此不在本文件里
    重新实现，而是断言既有覆盖仍然在场。
    """
    target = _TESTS_DIR / "test_engine_rsi_guard.py"
    assert target.is_file(), (
        f"{target} missing — 不变量#5（RSI 对受保护资源只读）会失去唯一覆盖"
    )
    content = target.read_text(encoding="utf-8")
    for must_contain in ("ProtectedResource", "RSIChangeKind",
                          "assert_rsi_may_apply"):
        assert must_contain in content, (
            f"{target} 不再包含 {must_contain!r}——不变量#5 的覆盖面可能被削弱了"
        )
    # test_engine_rsi_guard.py 用 list(ProtectedResource) 做穷举参数化，
    # 不会逐个拼出成员名字符串，所以改为直接核验真实枚举里确有这三个受保护
    # 资源（对应契约点名的 ApprovalRule / EvalSuite.gate_threshold；
    # Constraint 的映射按约定落在 GUARDRAILS 上，非按名断言——见文件头
    # 「未决问题」）。
    names = {r.name for r in ProtectedResource}
    for required in ("APPROVAL_RULES", "EVAL_GATE_THRESHOLD", "GUARDRAILS"):
        assert required in names, (
            f"ProtectedResource 丢失 {required!r}——不变量#5 点名的受保护"
            "资源之一失去权限层覆盖"
        )


def test_environment_inject_behavior_has_dedicated_coverage():
    """不变量#6（inject() 禁止直写数据库）的行为侧断言（'inject 只追加事件
    日志、不直接改 state'）已由 test_engine_env.py 覆盖，此处只断言其存在。
    domain pack 级别的『inject 真的走通了业务链路』核验超出引擎层范围，
    不在本文件管辖——见文件头「未决问题」说明。
    """
    target = _TESTS_DIR / "test_engine_env.py"
    assert target.is_file(), (
        f"{target} missing — 不变量#6 的行为侧断言会失去覆盖"
    )
    content = target.read_text(encoding="utf-8")
    assert "test_inject_appends_to_event_log_without_mutating_state" in content


def test_engine_env_does_not_import_db_session():
    """不变量#6 的静态防线：engine/env/ 下连 import sqlalchemy 会话的能力
    都不该有——如果引擎层的 Environment 参照实现连 import 都没有，就不可能
    在这一层『直写数据库』。
    """
    env_dir = ENGINE_ROOT / "env"
    assert env_dir.is_dir()
    banned_modules = ("sqlalchemy",)
    offenders: list[str] = []
    for path in sorted(env_dir.rglob("*.py")):
        rel = path.relative_to(ENGINE_ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if any(alias.name == b or alias.name.startswith(b + ".")
                           for b in banned_modules):
                        offenders.append(f"{rel}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if any(mod == b or mod.startswith(b + ".")
                       for b in banned_modules):
                    offenders.append(f"{rel}: from {mod} import ...")
    assert not offenders, (
        "agent/engine/env/ 下出现 sqlalchemy 会话相关 import"
        "（不变量#6：inject() 禁止直写数据库，engine 层不该具备这个能力）：\n"
        + "\n".join(offenders)
    )
