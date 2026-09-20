# ADR-20 · 租户训练数据策略（Training Consent）

日期：2026-08-17 · 状态：**已定案（2026-08-17 审查通过）**——审查方式如实说明：逐篇核对了承重断言与代码/真机实况，**不是逐句校对**；审查中改正了失实处（详见各自正文的更正段与提交记录）
上游：`docs/phase3/plan.md` §15.1（consent 核心裁决原文）· `docs/phase3/batch3A-plan.md`
§2.4/§8/§9（3A0-6 交付范围、验收记录、后续批次钩子）· `docs/phase3/plan.md` ADR
清单第 20 条 · [[ADR-21]]（数据保留与删除级联，正交议题，见下方「与 ADR-21
的边界」）

## 决策

**某租户的 Agent 数据是否允许进入训练样本池，是独立于保留期/删除级联的一条
正交判据：`TenantPolicy.training_consent` 三态（none/own_models/
shared_models），默认 `none`；只有显式 `shared_models` 才放行进入共享训练
数据集；样本自带的 consent 标记在采集时刻固化，之后不因租户策略变化而追溯
改变（无论变宽松还是变严格）。**

- 列定义：`TenantPolicy.training_consent`，`String(16)`，默认 `"none"`
  （`backend/app/domain/models.py:527`；存量行迁移时按列默认值回填为
  `none`，`backend/alembic/versions/20260817_0112_tenant_training_consent.py:62-63`）。
- 判定入口是两个刻意分工不同的函数（`backend/app/intelligence/governance/consent.py:8-20`
  模块 docstring 明确写"不要互相替代"）：
  - `consent_scope_for(db, tenant_id)`（consent.py:50-63）：查*租户当前*策略,
    供"现在要不要把新产出的样本标成什么 consent_scope"这类前瞻场景用；无
    `TenantPolicy` 行时视同 `none`,且**不**像 `PolicyService.get` 那样插入
    默认策略行（consent.py:54-58，只读查询无副作用）。
  - `assert_may_enter_shared_dataset(sample_meta)`（consent.py:66-89）：判
    *样本自带*的 `consent_scope`（采集当时刻的值），不重新查
    `TenantPolicy`——这是本模块唯一的合规底线（consent.py:20 模块 docstring
    原话）。
- 样本级 consent_scope 是四态：`none/own_models/shared_models/absent`
  （`sample_meta.py:24-25`）,比 `TenantPolicy` 多出的 `absent` 专门标记"这条
  样本采集于 consent 追踪机制存在之前，没有对应租户 consent 记录可查"
  （consent.py:35-39）。`SampleMeta` 是 frozen dataclass、十二字段构造期全部
  必须显式传入且逐项校验（sample_meta.py:41-109），`consent_scope` 一旦构造
  不可变（`test_dataclass_is_frozen`，test_governance_consent.py:156-161）。
- 唯一放行规则：`assert_may_enter_shared_dataset` 只放行
  `consent_scope == "shared_models"`；`none`/`own_models`/`absent` 一律
  `ConsentViolation`（consent.py:80-89）。`absent` 不做"是否可能可以放行"的
  特殊判断，被当作"不等于 shared_models 的普通一员"处理（consent.py:74-79
  docstring 明确说明这是刻意设计，避免读者以为 absent 可配置成放行）。
  `ConsentViolation` 在 Dataset 构建期抛出、使构建失败，不是把样本静默剔除
  的过滤条件（consent.py:42-47）。

## 背景

`docs/phase3/batch3A-plan.md` §0/§2.4 现状表把「样本缺 consent」列为「正在
流失数据（不可追溯）」的一类判据：无 consent 记录的历史数据合规上只能弃用，
这条约束体现为构建期硬闸，不是本迁移/本模块的临时决定。plan.md §15.1 的
核心裁决原话被 consent.py 模块 docstring 逐字引用（consent.py:5-7）：「某
租户的 Agent 数据是否允许训练共享模型必须是明确 Policy，而不是默认行为」。
本任务（3A0-6）交付的是 P3 治理里「训练 consent」这一块——数据治理十二项
里另外几项（Retention/Deletion/Right to Forget/Data Export/Dataset Approval
等）留给各自的后续任务（`governance/__init__.py:3-5`）。

三期只实际判定 none/shared_models 两态；`own_models` 是「租户自有模型训练」
的占位，`TenantPolicy` 的枚举从第一天就收三态是为了不留将来改列的债
（`governance/__init__.py:15-17`，`batch3A-plan.md` §9「后续批次钩子」表：
`consent 三态含 own_models（三期只用 none/shared 判定）| 3A0-6 |
租户自有模型训练（后续）改枚举`）。

验收记录（`batch3A-plan.md` 96-98 行，W0 第三波验收，2026-08-17）：
「3A0-6 通过（1 返修：归档落 decision_id + 归档→结算端到端拼合测试）——
consent 闸「读样本记录不回查现行政策」是不追溯认定的正确构造；objective_id
结构性不可达，归 Playbook 引擎侧（3C）」。

## 理由

### 1. 默认 none，不因未配置而放宽

没有 `TenantPolicy` 行的租户，`consent_scope_for` 返回 `none`（consent.py:61-63）；
迁移 0112 对存量行同样回填 `none`（20260817_0112_tenant_training_consent.py:9-11
模块 docstring："迁移前的租户从未表达过同意,标 none 而不是编造一个更宽松的
值"）。默认最严格、需要显式表态才放宽，是本 ADR 唯一的默认值方向。

### 2. 查询与判定分离，是为了保证"不追溯"

如果用同一个函数"现查 TenantPolicy 决定这条历史样本能不能用"，租户后来把
策略从 `none` 改成 `shared_models`，就会让早年、consent 明确是 `none`（或
连记录都没有的 `absent`）时采集的样本被追溯性地判定为可训练——这正是
plan.md 判据要防的「静默做错事」。consent.py 把"查询租户现状"
(`consent_scope_for`，前瞻)与"判定样本能否入池"(`assert_may_enter_shared_dataset`，
只读样本自带值)拆成两个函数，物理上杜绝了现查 TenantPolicy 给历史样本"补
认定"的路径（consent.py:14-20）。

### 3. `absent` 独立于 `none`，语义不同但判定结果相同

`absent` 与 `none` 都会被 `assert_may_enter_shared_dataset` 拒绝，但两者语
义不同：`none` 是租户明确选择了否；`absent` 是这条样本采集时根本没有
consent 追踪机制、无记录可查（sample_meta.py:20-23）。判定逻辑没有为
`absent` 开特殊分支（更宽松或更严格），是刻意的——避免让未来读者以为
`absent` 存在被单独放宽的空间（consent.py:74-79）。

### 4. 契约在构造期就把形状错误挡住，不留残缺对象往下游流

`SampleMeta` 十二字段全部无默认值，漏传直接 `TypeError`；`__post_init__`
再做语义校验（sample_meta.py:85-109，test_governance_consent.py:110-155 覆
盖全部分支）。`trajectory_id`/`dataset_id` 显式允许空字符串——不是遗漏，是
因为不是所有样本来自轨迹（synthetic）、也不是所有样本产出时就已分配
Dataset（sample_meta.py:61-69）。

### 5. 与 ADR-21 的边界

[[ADR-21]] 处理的是保留窗口（明细 90 天/聚合 2 年/Lake 不可变长存）与删除
级联的层序（PG→Doris→Lake），回答的是"这条数据能留多久、被删除请求命中时
怎么处理"。本 ADR 回答的是完全正交的另一个问题："这条数据（不管留多久）
能不能被拿去训练模型"。两者共享同一份红线表关键字硬闸的精神（[[ADR-21]]
§4.3 `_DENYLIST_KEYWORDS`），但判据轴不同，互不覆盖，未来任何调整 consent
逻辑不需要联动 retention/deletion 代码，反之亦然。

## 备选方案与否决理由

- **单函数合一"查询即判定"**（现查 `TenantPolicy` 直接决定样本能否用）——
  否决：会让历史样本随租户策略变化被追溯性地"合规化"或"不合规化"，与
  「不做追溯认定」原则直接冲突（见「理由」第 2 条）。
- **不满足条件时静默过滤/跳过样本，而不是抛异常**——否决：`ConsentViolation`
  设计为构建期硬失败，`3E Dataset Factory 的拦截测试断言的就是这个异常类型
  （不是「样本被静默剔除」，是「构建直接失败」）`（consent.py:44-47）。静默
  剔除会让一次违规的构建"看起来成功了"，只是数据集少了几条，事后难以定位。
- **`absent` 直接并入 `none`（不单独设第四态）**——实际实现选择保留语义
  区分：`absent` 描述"没有 consent 系统覆盖到"，`none` 描述"租户明确选择了
  否"，两者判定结果相同但成因不同，未来若要对历史数据做补救性处理（比如
  回溯性征求 consent），需要能区分出"从未表态"与"明确拒绝"这两类租户，塌
  缩成一个值会丢失这个区分能力。

## 后果与限制

- **`own_models` 声明存在但无对应准入函数消费**：`assert_may_enter_shared_dataset`
  只有"是否可进共享数据集"一个判定,`none` 与 `own_models` 被同等拒绝——目
  前没有任何函数回答"这条 `own_models` 样本能不能进入该租户自己的私有训练
  集"，因为承接这条路径的私有训练管线本身还不存在（3E 范围）。见「未决问
  题」。
- **consent.py/sample_meta.py 目前没有生产调用方**：全仓搜索只有
  `backend/tests/test_governance_consent.py` 与 `governance/__init__.py`
  （纯 re-export）引用这两个模块；3E Dataset Factory（真正的消费方）尚未建
  表落地（`consent.py` 模块 docstring 自陈"生产调用方应传
  `app.intelligence.governance.sample_meta.SampleMeta`"是对未来调用方的约
  定，不是已经发生的调用）。即闸门本身单元测试全绿，但尚未被任何真实构建
  流程触发过，"构建期硬闸真的能拦住违规构建"这一点在生产路径上未验证。
- **跨租户聚合在 consent 层面是被允许的路径，但聚合机制本身不在本模块范围**：
  `shared_models` 本来就是为"允许被池化进跨租户共享训练集"设计的语义——本
  ADR 确认这条门槛在 consent 层不阻塞多租户样本被合并进同一个 Dataset。但
  "如何把多个租户的 `shared_models` 样本安全地池化在一起、避免跨租户信息在
  聚合过程中泄漏到非授权租户"是 3E Dataset Factory 的实现范围，3H 验收要求
  「跨租户零泄漏」（`plan.md` 第 709 行：`Governance | consent 拦截 / 删除级
  联演练 / 跨租户泄漏 | 100% / ✅ / 0`）。本 ADR 只能确认 consent 这一层不
  拦这条路径，不能确认聚合机制本身的隔离性已经过验证——那部分证据不在本批
  次文件范围内。

## 未决问题

1. **`own_models` 的准入函数尚未实现**：三期判定只用 none/shared_models 两
   态（`governance/__init__.py:15-17`），"允许训练仅供本租户自己使用的模
   型"这条路径没有代码级硬闸，卡在承接它的私有训练管线（3E）本身还不存在，
   不是本任务遗漏。
2. **consent 撤回后，已经被打包进某个历史 Dataset 版本的样本没有回收/隔离
   机制**：`SampleMeta.consent_scope` 冻结在采集时刻，Dataset 是消费方在别
   处持有的另一个对象——现有代码只保证"未来"新样本会跟着新的 consent 状态
   走，不涉及"过去已经构建好的 Dataset 版本要不要因为租户撤回同意而下架/
   重建"。这个问题没有答案，因为能被操作的 Dataset 对象本身还不存在（3E
   Dataset Registry 未建表）。
3. **跨租户聚合的执行机制（而非 consent 层放行）未验证**：见「后果与限制」
   最后一条，聚合安全性由 3E/3H 负责，本 ADR 不覆盖。
