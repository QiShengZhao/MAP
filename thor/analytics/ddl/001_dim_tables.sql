-- 3A2-2 · 维度表（plan.md §7.1，12 维，一张不少）。
--
-- 分层前缀：dim_（batch3A-plan §9.3 硬规则，从第一张 DDL 起执行）。
-- 全部 Unique Key(id)、小表、单桶（"小表 broadcast"——Doris 现代版本的
-- 优化器按数据量自动选 broadcast join，DDL 侧不需要额外声明）。
-- replication_num=1：本机单 BE 起步（ADR-01），未来加 BE 再调。
--
-- 上游就绪度（如实分列，见 backend/analytics/README 或 ADR-02）：
--   实时/分钟级批同步（PG→Doris，backend/analytics/ingest/pg_sync.py）：
--     dim_tenant / dim_user / dim_agent / dim_agent_version /
--     dim_workflow_version / dim_skill
--   空表先建，3A 无可用上游（batch3A-plan §9「后续批次钩子」同精神，
--   dim_experiment 本身就是该表明确点名的钩子；dim_model/dim_model_version/
--   dim_prompt_version/dim_tool/dim_application 是本任务在 3A2-2 实测后
--   新识别的同类缺口，随 ADR-02 记录）：
--     dim_model / dim_model_version / dim_prompt_version / dim_tool /
--     dim_application / dim_experiment

USE thor_analytics;

-- dim_tenant ← PG tenants（PLATFORM 库）
CREATE TABLE IF NOT EXISTS dim_tenant (
  id           VARCHAR(36)  NOT NULL COMMENT '= PG tenants.id',
  name         VARCHAR(128) COMMENT '租户名',
  slug         VARCHAR(64)  COMMENT 'URL 标识',
  plan         VARCHAR(32)  COMMENT '订阅套餐',
  created_at   DATETIME     COMMENT 'PG 侧创建时间',
  synced_at    DATETIME     COMMENT '本行最近一次批同步写入时间'
) ENGINE=OLAP
UNIQUE KEY(id)
DISTRIBUTED BY HASH(id) BUCKETS 1
PROPERTIES ("replication_num" = "1");

-- dim_user ← PG users（PLATFORM 库；分析侧只留 ID + 分层属性，不落 PII 明细
-- ——治理 §15.1：email/phone 本表不同步，需要用户身份时经 dim_user.id 反查
-- OLTP，不在 Doris 侧留一份可搜索的联系方式副本）。
CREATE TABLE IF NOT EXISTS dim_user (
  id                 VARCHAR(36) NOT NULL COMMENT '= PG users.id',
  is_platform_admin  BOOLEAN     COMMENT '平台管理员标记',
  disabled           BOOLEAN     COMMENT 'disabled_at 是否非空',
  created_at         DATETIME    COMMENT 'PG 侧创建时间',
  synced_at          DATETIME    COMMENT '本行最近一次批同步写入时间'
) ENGINE=OLAP
UNIQUE KEY(id)
DISTRIBUTED BY HASH(id) BUCKETS 4
PROPERTIES ("replication_num" = "1");

-- dim_agent ← PG agent_defs（PLATFORM 库）
CREATE TABLE IF NOT EXISTS dim_agent (
  id           VARCHAR(36)  NOT NULL COMMENT '= PG agent_defs.id',
  tenant_id    VARCHAR(36)  COMMENT '所属租户',
  name         VARCHAR(64)  COMMENT 'Agent 名',
  model        VARCHAR(64)  COMMENT '默认模型',
  as_tool      BOOLEAN      COMMENT '是否可被其它 agent 当工具调用',
  is_default   BOOLEAN      COMMENT '租户默认 agent',
  enabled      BOOLEAN      COMMENT '是否启用',
  synced_at    DATETIME     COMMENT '本行最近一次批同步写入时间'
) ENGINE=OLAP
UNIQUE KEY(id)
DISTRIBUTED BY HASH(id) BUCKETS 4
PROPERTIES ("replication_num" = "1");

-- dim_agent_version ← PG agent_versions（P4 版本表，3A0-4）
CREATE TABLE IF NOT EXISTS dim_agent_version (
  id               VARCHAR(36)  NOT NULL COMMENT '= PG agent_versions.id',
  tenant_id        VARCHAR(36)  COMMENT '所属租户',
  entity_id        VARCHAR(200) COMMENT '= agent_defs.id',
  version          INT          COMMENT '版本号（entity_id 内自增）',
  content_snapshot STRING       COMMENT '内容快照，JSON 序列化为字符串',
  created_by       VARCHAR(36)  COMMENT '操作人',
  change_reason    STRING       COMMENT '变更原因',
  created_at       DATETIME     COMMENT 'PG 侧创建时间',
  synced_at        DATETIME     COMMENT '本行最近一次批同步写入时间'
) ENGINE=OLAP
UNIQUE KEY(id)
DISTRIBUTED BY HASH(id) BUCKETS 4
PROPERTIES ("replication_num" = "1");

-- dim_model ← Model Registry 主档；3E 前无落地表，空表先建（占位钩子）。
CREATE TABLE IF NOT EXISTS dim_model (
  id           VARCHAR(64)  NOT NULL COMMENT '模型主键（provider/model 形式，占位约定）',
  provider     VARCHAR(64)  COMMENT '供应商（openai/anthropic/... ）',
  model_name   VARCHAR(128) COMMENT '模型名',
  synced_at    DATETIME     COMMENT '本行最近一次批同步写入时间'
) ENGINE=OLAP
UNIQUE KEY(id)
DISTRIBUTED BY HASH(id) BUCKETS 1
PROPERTIES ("replication_num" = "1");

-- dim_model_version ← Model Registry 版本；3E 前无落地表，空表先建。
CREATE TABLE IF NOT EXISTS dim_model_version (
  id           VARCHAR(64)  NOT NULL COMMENT '版本主键，占位约定',
  model_id     VARCHAR(64)  COMMENT '= dim_model.id',
  version      VARCHAR(32)  COMMENT '版本标识',
  synced_at    DATETIME     COMMENT '本行最近一次批同步写入时间'
) ENGINE=OLAP
UNIQUE KEY(id)
DISTRIBUTED BY HASH(id) BUCKETS 1
PROPERTIES ("replication_num" = "1");

-- dim_prompt_version ← PromptVariant 谱系；text_path.py 已有版本语义但未
-- 持久化到 PG，3A 无可同步上游，空表先建。
CREATE TABLE IF NOT EXISTS dim_prompt_version (
  id           VARCHAR(64)  NOT NULL COMMENT '版本主键，占位约定',
  tenant_id    VARCHAR(36)  COMMENT '所属租户',
  prompt_key   VARCHAR(128) COMMENT 'Prompt 标识',
  version      VARCHAR(32)  COMMENT '版本标识',
  synced_at    DATETIME     COMMENT '本行最近一次批同步写入时间'
) ENGINE=OLAP
UNIQUE KEY(id)
DISTRIBUTED BY HASH(id) BUCKETS 1
PROPERTIES ("replication_num" = "1");

-- dim_workflow_version ← PG workflow_versions（P4 版本表，3A0-4）
CREATE TABLE IF NOT EXISTS dim_workflow_version (
  id               VARCHAR(36)  NOT NULL COMMENT '= PG workflow_versions.id',
  tenant_id        VARCHAR(36)  COMMENT '所属租户',
  entity_id        VARCHAR(200) COMMENT '= workflow_defs.id',
  version          INT          COMMENT '版本号（entity_id 内自增）',
  content_snapshot STRING       COMMENT '内容快照，JSON 序列化为字符串',
  created_by       VARCHAR(36)  COMMENT '操作人',
  change_reason    STRING       COMMENT '变更原因',
  created_at       DATETIME     COMMENT 'PG 侧创建时间',
  synced_at        DATETIME     COMMENT '本行最近一次批同步写入时间'
) ENGINE=OLAP
UNIQUE KEY(id)
DISTRIBUTED BY HASH(id) BUCKETS 4
PROPERTIES ("replication_num" = "1");

-- dim_tool ← 统一工具注册表；3A5-2 才接线（替换 _LEGACY_TOOL_VERSION=1），
-- 3A 阶段该注册表本身尚无 PG 持久化落点，空表先建。
CREATE TABLE IF NOT EXISTS dim_tool (
  id           VARCHAR(128) NOT NULL COMMENT '工具主键（name@version 形式，占位约定）',
  name         VARCHAR(64)  COMMENT '工具名',
  version      VARCHAR(32)  COMMENT '版本标识',
  synced_at    DATETIME     COMMENT '本行最近一次批同步写入时间'
) ENGINE=OLAP
UNIQUE KEY(id)
DISTRIBUTED BY HASH(id) BUCKETS 1
PROPERTIES ("replication_num" = "1");

-- dim_skill ← PG skill_versions（P4 版本表，3A0-4；plan.md §7.1 原文写
-- "dim_skill - Skill 版本表(P4)"，upstream 按此字面理解为版本表而非
-- skills 主表——同 dim_agent_version/dim_workflow_version 一个模子，
-- 三者唯独 dim_skill 命名没带 "_version" 后缀，是 plan 原文既有的不对称，
-- 非本任务引入，记入 ADR-02）。
CREATE TABLE IF NOT EXISTS dim_skill (
  id               VARCHAR(36)  NOT NULL COMMENT '= PG skill_versions.id',
  tenant_id        VARCHAR(36)  COMMENT '所属租户',
  entity_id        VARCHAR(200) COMMENT '= skills.id',
  version          INT          COMMENT '版本号（entity_id 内自增）',
  content_snapshot STRING       COMMENT '内容快照，JSON 序列化为字符串',
  created_by       VARCHAR(36)  COMMENT '操作人',
  change_reason    STRING       COMMENT '变更原因',
  created_at       DATETIME     COMMENT 'PG 侧创建时间',
  synced_at        DATETIME     COMMENT '本行最近一次批同步写入时间'
) ENGINE=OLAP
UNIQUE KEY(id)
DISTRIBUTED BY HASH(id) BUCKETS 1
PROPERTIES ("replication_num" = "1");

-- dim_application ← X 应用 / domain pack 注册；3A 无落地注册表，空表先建。
CREATE TABLE IF NOT EXISTS dim_application (
  id           VARCHAR(64)  NOT NULL COMMENT '应用主键，占位约定',
  name         VARCHAR(128) COMMENT '应用名',
  kind         VARCHAR(32)  COMMENT 'x_app / domain_pack',
  synced_at    DATETIME     COMMENT '本行最近一次批同步写入时间'
) ENGINE=OLAP
UNIQUE KEY(id)
DISTRIBUTED BY HASH(id) BUCKETS 1
PROPERTIES ("replication_num" = "1");

-- dim_experiment ← Experiment Service；3D 起有真实上游，先建空表
-- （batch3A-plan §9「后续批次钩子」明确点名）。
CREATE TABLE IF NOT EXISTS dim_experiment (
  id           VARCHAR(36)  NOT NULL COMMENT '实验主键，占位约定',
  tenant_id    VARCHAR(36)  COMMENT '所属租户',
  name         VARCHAR(128) COMMENT '实验名',
  status       VARCHAR(16)  COMMENT '实验状态',
  synced_at    DATETIME     COMMENT '本行最近一次批同步写入时间'
) ENGINE=OLAP
UNIQUE KEY(id)
DISTRIBUTED BY HASH(id) BUCKETS 1
PROPERTIES ("replication_num" = "1");
