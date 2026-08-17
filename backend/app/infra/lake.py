"""3A3-1 · Raw Lake 三桶分层（batch3A-plan.md §5；plan.md §6.1 L2 行）。

**背景**：升级前 L2 层只有一个桶 ``agent-artifacts``（``settings.S3_BUCKET``），
artifact/checkpoint/商品图/轨迹归档混装在一起——没有边界，没法对"这一类数据
该保留多久""这一类数据能不能被训练管道读"这些问题分别回答。三期把 L2 拆成
三个职责边界清楚的桶（plan.md §6.1）：

    map-raw       事件归档 + 轨迹（NDJSON + Parquet 双格式，见
                  ``trajectory_archive.py``、``eventbus/event_archiver.py``）
    map-datasets  Dataset Factory 产出的训练数据集（3E，本批次只建桶，不写入）
    map-models    模型 checkpoint / 训练产物（3E，同上）

``agent-artifacts`` 桶本身**不动**——artifact/checkpoint/商品图仍原地写
（``object_storage.py`` 里那些不带 ``bucket=`` 参数的既有调用），batch3A-plan
§5 的原话是"现有 agent-artifacts 桶不动"。

**轨迹归档的分界时间**：3A3-2 上线前，轨迹归档的 NDJSON 唯一副本落在
``agent-artifacts``（``trajectory_key()`` 产出的 key，桶用
``settings.S3_BUCKET`` 默认值）。3A3-2 起追加的 Parquet 副本落 ``map-raw``，
但 **NDJSON 本身写入哪个桶本次不改**——不是遗漏，是刻意的范围裁剪：任务边界
写明 trajectory_archive.py "仅双写加法"，而现有回归测试
（``test_trajectory_archive.py``）monkeypatch 的 ``object_storage.put`` 桩函数
签名是 ``(key, data, mime=...)``，不接 ``bucket`` 关键字参数——如果连 NDJSON
那次调用也传 ``bucket=``，这些桩会因为多出的关键字参数直接 ``TypeError``，
那批测试就全红了。所以 3A3-2 的"新写入切 map-raw"只兑现在新增的 Parquet
那一半；NDJSON 何时真正搬家是本模块交付时的公开问题，留给下一个有权限改
``test_trajectory_archive.py`` 的批次（**分界时间记在这里**：本次改动的落库
时间戳即以下代码所在提交的时间，本文件写就于 2026-08-17）。

== 不可变前缀约定 ==============================================================

``map-raw`` 下的对象一旦写入不做原地改写——两类调用方都遵守这条纪律，但用
的是"应用层约定"而不是 S3/MinIO 的 Object Lock（WORM）技术手段：

- ``trajectories/{env}/{tenant}/{y}/{m}/{d}/{run_id}.jsonl|.parquet``：
  ``archive_run()`` 用"这个 run 是否已有 AgentTrajectory 行"做幂等判据，
  已归档的 run 不会重新触发这个 key 的写入（见 trajectory_archive.py 模块
  docstring）。
- ``events/{topic}/{env}/{y}/{m}/{d}/{H}/{batch_id}.ndjson``：``batch_id``
  按落盘时刻 + 随机后缀生成，同一个 key 理论上不会被两次写命中（见
  ``eventbus/event_archiver.py::event_archive_key``）。

没有开 Object Lock 的原因：Object Lock 必须在**建桶时**指定
（``ObjectLockEnabledForBucket``），事后无法对已存在的桶补开；一旦开启，连
运维误操作的纠正性删除都做不到，是比"应用层约定"重得多的承诺。ADR-04/21
尚未定稿前，这里先不做这个不可逆决定——真要上 WORM 合规能力，需要先在 ADR
里过一遍"谁能删、保留期多长、legal hold 用不用"这些问题，不是本任务能替
未来拍板的事，如实记在这里等 ADR 定案。

== 生命周期策略（MinIO ILM，S3 兼容 Bucket Lifecycle API）====================

**真机验证踩到的坑（如实记录，别人不用再踩一遍）**：最初设计是给三个桶各配
一条"清理 7 天未完成分片上传"（``AbortIncompleteMultipartUpload``）规则
——这是任何 S3 兼容对象存储的标准卫生规则，不删除任何已完整写入的对象。
但本机验证用的 MinIO（``RELEASE.2025-04-22T22-12-26Z``）**不支持这个动作**：
单独一条只含 ``AbortIncompleteMultipartUpload`` 的规则会被直接拒绝
（``InvalidArgument: The XML you provided was not well-formed or did not
validate``）；如果给它配一个搭档动作（比如 ``Expiration``）让 PUT 请求本身
成功，读回配置会发现 ``AbortIncompleteMultipartUpload`` 那部分被**静默丢弃
**——PUT 返回 200，但真正生效的规则里根本没有这条。这正是本仓最忌讳的
"不报错、静默做错事"（同 schemas.py 里 v2/v3 cost_usd 双字段互覆的那类问题），
只是这次是 MinIO 自己的实现限制，不是本仓代码的问题。改用
``NoncurrentVersionExpiration``（清理对象的历史版本）后验证 PUT/GET 往返
一致，规则是本模块目前唯一实际配置的一条。

**内容裁决**：即便找到了一条 MinIO 真支持的动作，``apply_lifecycle_rules()``
也**没有**用它去清理 map-raw 的当前对象——``plan.md`` §9（ADR 清单）第 21
条已把 ADR Data Retention 的方向定了："分层保留（明细 90d / 聚合 2y /
**Lake 不可变长存**）"，Raw Lake 本就不该过期，本模块不能在 ADR-21 真正定稿
前替它加一条会删当前数据的规则。``NoncurrentVersionExpiration`` 恰好是个
安全的选择：三个桶都没开对象版本化（``ObjectLockEnabledForBucket``/
versioning 均未启用），这条规则此刻对任何一个"当前版本"对象都不生效
（没有历史版本可清），只在未来万一有人给桶开了版本化时才会真正起作用
——先把这条卫生规则放好，不是预支一个删除当前数据的决定。真正的分层保留
策略（哪些前缀该有 TTL、TTL 多长）仍是 3A6-2 的任务范围（batch3A-plan §8），
本模块只负责"配置生命周期规则的机制已经打通、且用真机验证过不会静默失效"。

== ensure_buckets() 与幂等 =====================================================

``ensure_buckets()`` 在"首次真正要写 map-raw"时被调用方（
``trajectory_archive.py``/``eventbus/event_archiver.py``）惰性触发，而不是
在 app 启动时——``app/main.py`` 的启动钩子（现有 ``object_storage.
ensure_bucket()`` 调用点）不在本任务允许改动的文件范围内（batch3A-plan
边界表：只许 lake.py/object_storage.py/trajectory_archive.py/
event_archiver.py/job_modules.py/config.py 的指定段落）。这是本任务交付时
的已知缺口：三个新桶不会在进程启动的第一时间就绪，而是等到第一次真实写入
才建——对当前两个调用方（都已经是"写入前先 ensure”的惰性调用模式）没有
实际影响，但如果未来有调用方假设"进程启动后 map-raw 必然存在"，会踩到这
个缺口。真正把 ``ensure_buckets()`` 接进启动路径，需要下一个有权限动
``main.py`` 的批次去做。
"""
from __future__ import annotations

import logging

from app.config import settings
from app.infra.object_storage import object_storage

log = logging.getLogger("infra.lake")

RAW_BUCKET = settings.LAKE_RAW_BUCKET
DATASETS_BUCKET = settings.LAKE_DATASETS_BUCKET
MODELS_BUCKET = settings.LAKE_MODELS_BUCKET

ALL_BUCKETS: tuple[str, ...] = (RAW_BUCKET, DATASETS_BUCKET, MODELS_BUCKET)

# 历史版本清理窗口——见模块 docstring「生命周期策略」一节：三个桶都没开
# 版本化，这条规则此刻对任何当前对象都不生效，是"万一以后开了版本化也不
# 会无限堆积历史版本"的卫生规则，不涉及任何当前对象的过期/删除。
_NONCURRENT_VERSION_EXPIRATION_DAYS = 3650


def _lifecycle_rules() -> list[dict]:
    """三个桶复用同一条规则——当前没有任何按桶分化的理由（都还没有真正
    的过期策略）。3A6-2 落地分层保留时，预计会按桶甚至按前缀拆出不同的
    规则列表，届时这里从"一个常量函数"演化成"按桶查表"，不是本次要做的
    抽象。"""
    return [{
        "ID": "noncurrent-version-expiration-hygiene",
        "Status": "Enabled",
        "Filter": {"Prefix": ""},
        "NoncurrentVersionExpiration": {
            "NoncurrentDays": _NONCURRENT_VERSION_EXPIRATION_DAYS},
    }]


# 进程内"已确保存在"缓存——避免 map-raw 的每一次轨迹/事件写入都先打两个
# 网络往返（head_bucket + put_bucket_lifecycle_configuration）。真正的
# 幂等性由下面 ensure_buckets() 调用的 object_storage 原语保证（head-then-
# create、lifecycle PUT 是覆盖式写入），这层缓存只是省重复调用，不是幂等
# 语义本身的来源——``_reset_for_tests()`` 清空它之后重复调用
# ``ensure_buckets()`` 应该继续成功，这正是 test_lake.py 要验的东西。
_ensured: set[str] = set()


async def ensure_buckets(buckets: tuple[str, ...] = ALL_BUCKETS) -> None:
    """幂等建桶 + 应用生命周期规则。谁在第一次真正要写某个桶之前调用它
    （见模块 docstring「ensure_buckets() 与幂等」一节的调用时机说明）。"""
    for bucket in buckets:
        if bucket in _ensured:
            continue
        await object_storage.ensure_bucket(bucket)
        await object_storage.put_bucket_lifecycle(bucket, _lifecycle_rules())
        _ensured.add(bucket)
        log.info("lake bucket ensured: %s", bucket)


def _reset_for_tests() -> None:
    """测试专用：清空「已确保」缓存，让 ensure_buckets() 的下一次调用真的
    再打一遍网络请求——用来验证幂等性验的是"重复调用不报错"而不是"第二次
    调用被进程内缓存短路掉,根本没有真的再问一次 MinIO"。生产路径不调用。
    """
    _ensured.clear()
