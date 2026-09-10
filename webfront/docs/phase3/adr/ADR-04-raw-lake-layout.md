# ADR-04 · Raw Lake 分层

日期：2026-08-17 · 状态：**已定案（2026-08-17 审查通过）**——审查方式如实说明：逐篇核对了承重断言与代码/真机实况，**不是逐句校对**；审查中改正了失实处（详见各自正文的更正段与提交记录）
上游：`docs/phase3/plan.md` §16（ADR 清单第 04 条"ADR Raw Lake"，批次
3A，预置建议"三桶分层 + NDJSON/Parquet 双格式 + 沿用轨迹分区
layout"）· `docs/phase3/batch3A-plan.md` §5（3A3-1/2/3）·
`backend/app/infra/lake.py` 模块 docstring（生命周期策略实况、不可变前
缀约定、`ensure_buckets` 缺口）· `backend/app/eventbus/event_archiver.py`
（事件归档 job）· `backend/app/platform_services/trajectory_archive.py`
（轨迹 Parquet 双写）· `docs/phase3/adr/ADR-21-data-retention.md`
§3/§6.6（Lake 不可变长存的理由、`events/` 前缀混租户问题已提及）

## 决策

L2 对象存储层从原单一 `agent-artifacts` 桶（`settings.S3_BUCKET`）拆分
出三个职责边界清楚的新桶：`map-raw`（事件归档 + 轨迹归档）、
`map-datasets`（3E Dataset Factory，本批次只建桶不写入）、`map-models`
（3E 训练产物，同上）。`agent-artifacts` 桶本身不动，artifact/
checkpoint/商品图仍原地写。三桶采用应用层约定的"不可变前缀"（不是 S3
Object Lock/WORM 技术手段），生命周期规则目前只配置了一条对当前对象不
生效的历史版本清理卫生规则，不设当前对象的 TTL——Raw Lake 保留策略选
择"不过期"。

## 背景

- 升级前 L2 层只有一个桶 `agent-artifacts`，artifact/checkpoint/商品
  图/轨迹归档混装在一起，没有边界（`lake.py:1-16` 模块 docstring）。
- `plan.md` §6.1 L2 行定的三桶拆分方向：`map-raw` 事件归档 + 轨迹（
  NDJSON + Parquet 双格式）、`map-datasets`/`map-models` 三期后半段
  （3E）才写入，本批次只建桶。
- `agent-artifacts` 桶本身不动的约定：`batch3A-plan.md:239`"现有
  `agent-artifacts` 桶不动（artifact/checkpoint 原地）；轨迹归档新写入
  切 `map-raw`，旧对象不搬迁（记录分界时间）"。
- `RAW_BUCKET`/`DATASETS_BUCKET`/`MODELS_BUCKET` 由
  `settings.LAKE_RAW_BUCKET` 等三个配置项定义（`lake.py:101-105`），默
  认值 `map-raw`/`map-datasets`/`map-models`（`config.py:366-368`）。

## 决策细节

**两类写入路径落 `map-raw`，格式选择不对称，是本 ADR 需要显式澄清的一
点**：

1. **事件归档**（`event_archiver.py`）：消费 `run-events` + `domain-
   events` 两个 topic，按 `(topic, env, tenant_id, 小时)` 攒批，落
   **NDJSON** 对象，key 为
   `events/{env}/{tenant_id}/{topic}/{yyyy}/{mm}/{dd}/{HH}/{batch_id}.ndjson`。
   **只有 NDJSON 一种格式，没有 Parquet 副本**。

   > **2026-08-17 更新**：本 ADR 落笔时该 key 还是
   > `events/{topic}/{env}/{yyyy}/...`（无 `tenant_id` 段），并列在下方
   > 「未决问题」第 1 条。该问题已在同批次 3A 收尾第⑤项解决并合入
   > （提交 `586136e`），`tenant_id` 提到第 2 段与 `trajectories/` 对齐，
   > 攒批键同步加入 `tenant_id`。上面写的是**修复后**的现状。事件信封缺
   > `tenant_id` 时落 `_unassigned` 哨兵前缀。
2. **轨迹归档**（`trajectory_archive.py`）：NDJSON 主路径
   （`trajectory_key()`）之外，追加 **Parquet** best-effort 双写
   （`trajectory_parquet_key()`，`trajectory_archive.py:179-188`，用
   pyarrow 写列式格式，`_steps_to_parquet_bytes()`，
   `trajectory_archive.py:202-272`），`TRAJECTORY_PARQUET_ENABLED` 默
   认开（`config.py:374`）。**但 NDJSON 主副本本次交付时点仍留在旧桶
   `agent-artifacts`，只有新增的 Parquet 副本落新桶 `map-raw`**——
   `lake.py` 模块 docstring「轨迹归档的分界时间」一节明确写"NDJSON 本
   身写入哪个桶本次不改——不是遗漏，是刻意的范围裁剪"：任务边界写明
   `trajectory_archive.py` "仅双写加法"，而现有回归测试
   （`test_trajectory_archive.py`）monkeypatch 的 `object_storage.put`
   桩函数签名不接 `bucket` 关键字参数，如果连 NDJSON 那次调用也传
   `bucket=`，桩会因为多出的关键字参数直接 `TypeError`
   （`lake.py:20-28`）。

**因此"NDJSON vs Parquet 的选择"不是一次二选一的架构决策，而是"轨迹类
数据双写两种格式、事件类数据目前只写 NDJSON 一种格式"**——且轨迹的
NDJSON 副本本次交付时点还没有真正搬进新的三桶分层布局，只有 Parquet
这一半兑现了"新写入切 `map-raw`"。

**不可变前缀约定**（应用层约定，不是 S3/MinIO Object Lock/WORM）：

- `trajectories/{env}/{tenant}/{y}/{m}/{d}/{run_id}.jsonl|.parquet`：
  `archive_run()` 用"这个 run 是否已有 AgentTrajectory 行"做幂等判据。
- `events/{env}/{tenant_id}/{topic}/{y}/{m}/{d}/{H}/{batch_id}.ndjson`：
  `batch_id` 按落盘时刻 + 随机后缀生成，同一个 key 理论上不会被两次写
  命中。（键布局于 2026-08-17 变更，见上方「事件归档」条目的更新说明。）

（均见 `lake.py:30-41`「不可变前缀约定」一节）

**生命周期规则**：三桶复用同一条规则（`_lifecycle_rules()`，
`lake.py:113-124`），目前唯一配置的规则是 `NoncurrentVersionExpiration`
（3650 天），对当前对象不生效（三桶都没开 versioning）。

## 理由

**Lake 不可变长存的理由**（`lake.py:66-76`，`ADR-21` §3 已记录，本 ADR
复述其对分层设计的直接约束）：Raw Lake 是训练/评测/回放数据的源头真
相——任何自动 TTL 都意味着"某一天，某条轨迹/事件突然不可重放了"，而这
条数据当时是否还有价值在写入时刻无法预知。Doris/PG 的明细可以设 TTL，
是因为它们各自都有更上游的可重新推导来源（Doris 明细可以从 Lake 重新
灌）；Lake 本身没有更上游的来源，一旦按 TTL 删了就是真的没了。

**为什么不用 Object Lock（WORM）**（`lake.py:43-48`）：Object Lock 必须
在**建桶时**指定（`ObjectLockEnabledForBucket`），事后无法对已存在的
桶补开；一旦开启，连运维误操作的纠正性删除都做不到，是比"应用层约
定"重得多的承诺。ADR-04/21 定稿前不做这个不可逆决定——真要上 WORM 合
规能力，需要先过一遍"谁能删、保留期多长、legal hold 用不用"这些问
题，不是任何一个实现任务能替未来拍板的事。

**生命周期规则真机验证坑（如实记录，别人不用再踩一遍）**：最初设计是
给三个桶各配一条"清理 7 天未完成分片上传"
（`AbortIncompleteMultipartUpload`）规则——这是任何 S3 兼容对象存储的
标准卫生规则，不删除任何已完整写入的对象。但本机验证用的 MinIO
（`RELEASE.2025-04-22T22-12-26Z`）**不支持这个动作**：单独一条只含
`AbortIncompleteMultipartUpload` 的规则被直接拒绝
（`InvalidArgument: The XML you provided was not well-formed or did
not validate`）；如果给它配一个搭档动作（比如 `Expiration`）让 PUT 请
求本身成功，读回配置会发现 `AbortIncompleteMultipartUpload` 那部分被
**静默丢弃**——PUT 返回 200，但真正生效的规则里根本没有这条。这是
MinIO 自己的实现限制，不是本仓代码的问题（`lake.py:52-65`）。改用
`NoncurrentVersionExpiration`（清理对象的历史版本）后验证 PUT/GET 往
返一致，是本模块目前唯一实际配置的一条规则。

**内容裁决**（`lake.py:66-76`）：即便找到了一条 MinIO 真支持的动作，
`apply_lifecycle_rules()` 也**没有**用它去清理 `map-raw` 的当前对
象——`plan.md` §9（ADR 清单）第 21 条已把 ADR Data Retention 的方向定
了"Lake 不可变长存"，本模块不能在 ADR-21 真正定稿前替它加一条会删当
前数据的规则。`NoncurrentVersionExpiration` 恰好是个安全的选择：三个
桶都没开对象版本化，这条规则此刻对任何一个"当前版本"对象都不生效，只
在未来万一有人给桶开了版本化时才会真正起作用。

**`ensure_buckets()` 惰性建桶**（`lake.py:78-90`）：在"首次真正要写
`map-raw`"时被调用方（`trajectory_archive.py`/`event_archiver.py`）惰
性触发，而不是在 app 启动时——`app/main.py` 的启动钩子不在相关任务允
许改动的文件范围内，是已知缺口而非遗漏。

## 备选方案与否决理由

- **给三桶配 `AbortIncompleteMultipartUpload` 单独规则**：尝试后被
  MinIO 直接拒绝（技术性否决，见上「理由」的真机验证坑）。
- **搭配 `Expiration` 让 `AbortIncompleteMultipartUpload` 规则写入成
  功**：尝试后发现读回验证时该子规则被静默丢弃，等同于没配——否决，
  改用真正验证过生效的 `NoncurrentVersionExpiration`。
- **给 `map-raw` 当前对象设置 TTL（比如比照 Doris 90 天热窗）**：否
  决。`plan.md` §9 ADR 清单第 21 条已定"Lake 不可变长存"的方向，本层
  不能抢在 ADR-21 定稿前做这个不可逆决定，也不符合"Lake 是无更上游来
  源的源头真相"这一理由。
- **现在就给 `map-raw` 建 Object Lock（WORM）**：否决，见上「理由」——
  必须建桶时指定且不可逆，留给专门的 ADR 讨论"谁能删、保留多久、
  legal hold"之后再决定。
- **轨迹归档的 NDJSON 主副本本次一并搬进 `map-raw`（与 Parquet 副本同
  桶）**：因现有测试桩函数签名限制（不接 `bucket=` 关键字参数，多传
  会直接 `TypeError`）而搁置，属于任务边界内的范围裁剪，不是架构层面
  的否决，留给下一个有权限改 `test_trajectory_archive.py` 的批次。

## 后果与限制

- 三个新桶不会在进程启动的第一时间就绪，而是等到第一次真实写入才
  建——对当前两个调用方（都已经是"写入前先 ensure"的惰性调用模式）没
  有实际影响，但如果未来有调用方假设"进程启动后 `map-raw` 必然存
  在"，会踩到这个缺口。
- 轨迹 NDJSON 主副本此刻仍在 `agent-artifacts` 桶，不在 `map-raw`——
  三桶分层对轨迹数据目前只对新增的 Parquet 副本生效；查询/读取轨迹数
  据的下游如果假设"轨迹数据都在 `map-raw`"会读不到 NDJSON 主副本。
- 生命周期规则当前只是卫生规则（清理未来才可能存在的历史版本），不是
  真正的保留策略；真正的分层保留策略（哪些前缀该有 TTL、TTL 多长）是
  ADR-21 的任务范围，本 ADR 只负责"配置生命周期规则的机制已经打通、
  且用真机验证过不会静默失效"。
- 事件归档只有 NDJSON 一种格式，没有 Parquet 副本——下游如果需要对事
  件数据做列式批量分析（类比轨迹的 Parquet 副本），当前没有现成的列
  式格式可用，需要额外解析 NDJSON。

## 未决问题

1. ~~**Lake `events/` 前缀混租户存放，无法按租户前缀删除**~~
   —— **已解决（2026-08-17，提交 `586136e`）**。原问题：
   `event_archive_key()` 按 `(topic, env, 小时)` 攒批，同一个 NDJSON
   对象混装多个租户的事件行，路径里没有 `tenant_id` 段，与
   `trajectories/{env}/{tenant_id}/...` 形成对比——后者可精确前缀删除，
   `events/...` 做不到。当时列出三条路：接受合规缺口 / 对象重写 /
   重设计 key 布局。

   **实际取的是第三条 + 第二条的组合**：key 布局改为
   `events/{env}/{tenant_id}/{topic}/...`（攒批键同步加
   `tenant_id`），存量走就地重写（`lake.migrate_legacy_event_objects()`：
   读旧对象 → 按 `tenant_id` 分组 → 全部新对象写成功后才删旧对象）。
   否掉"保留旧前缀 + 删除时全扫"是因为那样会永久留下两条删除代码路径，
   且旧数据的合规缺口永不闭合。`deletion.py` 的 `LAKE_TARGETS` 里
   `events/` 与 `trajectories/` 均已从 `EXCLUDED_RED_LINE`/
   `INTERFACE_ONLY` 转为 `EXECUTABLE`。跨租户误删已真机验证（删租户 A
   后 A 的前缀列举为空、B 的对象一个不少）。`ADR-21` §6.6 同步转为
   已解决。

   **残留**：事件信封缺 `tenant_id` 时落 `_unassigned` 哨兵前缀并告警
   （`event_archiver.py::_extract_tenant_id`）——不误记进真实租户、也不
   挡整批归档，但这类事件按定义无法按租户删除。已记入 ADR-21。
2. 轨迹 NDJSON 何时真正搬到 `map-raw` 桶（与 Parquet 副本同桶）未定，
   留给下一个有权限改 `test_trajectory_archive.py` 的批次（`lake.py`
   模块 docstring「轨迹归档的分界时间」一节）。
3. Object Lock/WORM 是否要上、保留期多长、legal hold 用不用——
   `lake.py` 明确"这里先不做这个不可逆决定"，需要专门的 ADR 过一遍这
   些问题，本 ADR 不是那个 ADR。
4. ~~`object_storage.py` 缺"按前缀列出对象"能力~~ —— **已解决（同上，
   `586136e`）**，但**未按原设想的方式解决**：没有改
   `object_storage.py` 本身（仍不在相关任务的文件范围内），而是在
   `lake.py` 里新增 `list_prefix()`/`delete_prefix()`，经
   `object_storage._client()` 访问底层客户端——与既有测试的访问方式
   一致。代价是碰了一个私有成员，如实记录；将来若 `object_storage.py`
   可改，这两个函数应下沉过去。`ADR-21` §6.7 同步转为已解决。
5. 事件归档是否要补 Parquet 副本（对齐轨迹的双格式模式）未定，当前
   `event_archiver.py` 只有 NDJSON 一条路径，本 ADR 不拍板是否要补
   齐。
