-- ADR-01「冷存储指向 MinIO」+ plan.md §7.2「Hot/Cold」：Doris 冷热分层指向
-- MinIO（本地 SSD 热 → S3 冷），与 Lake 共用对象存储。
--
-- 本文件只建资源 + 策略（基础设施就绪），**不在任何表上启用**——
-- plan.md §7.2「Compaction」把冷热分层调优明确划进 3H（"先通再硬化"）；
-- 3A6-2 才是 Retention 落地（Doris 分区 TTL + Lake 生命周期）任务本体。
-- 提前把策略挂上单节点/单副本的表，一旦触发 cooldown 迁移，在本机验证阶段
-- 反而会把简单问题复杂化（S3 迁移失败模式多、观测不到）。ADR-02 记录此
-- 「建而不用」的裁定。
--
-- MinIO 用 docker-compose.yml 里 minio 服务的既有账密（minioadmin/
-- minioadmin），bucket 需要先手工/脚本建好（本文件不建 bucket，Doris
-- CREATE RESOURCE 不负责建桶——CREATE RESOURCE 本身会主动 pingS3 验证
-- 连通性，桶不存在会直接建资源失败，是实测验证出来的行为，不是猜测）。
-- 本机验证：`docker exec map-minio-1 mc alias set local http://localhost:9000
-- minioadmin minioadmin && docker exec map-minio-1 mc mb local/map-doris-cold`。

USE thor_analytics;

-- use_path_style=true 是实测踩出来的：不加这个，Doris 按 AWS 默认的
-- virtual-hosted 寻址把 bucket 名拼进主机名（请求
-- "map-doris-cold.minio:9000"），MinIO 没有对应的通配 DNS，
-- CREATE RESOURCE 直接报 pingS3 failed / UnknownHostException——
-- MinIO 官方文档明确要求走 path-style（"http://minio:9000/bucket"）。
CREATE RESOURCE IF NOT EXISTS "doris_cold_minio" PROPERTIES (
  "type" = "s3",
  "s3.endpoint" = "http://minio:9000",
  "s3.region" = "us-east-1",
  "s3.root.path" = "doris-cold",
  "s3.access_key" = "minioadmin",
  "s3.secret_key" = "minioadmin",
  "s3.bucket" = "map-doris-cold",
  "s3.connection.maximum" = "50",
  "s3.connection.request.timeout" = "3000",
  "s3.connection.timeout" = "1000",
  "use_path_style" = "true"
);

-- cooldown_ttl=90d 与 plan.md §7.2「明细事实热 90 天」的口径对齐——
-- 一旦 3A6-2/3H 决定挂载本策略，行为即与检索/摄取路径的 90 天热窗一致，
-- 不需要另外记一份不同的数字。
CREATE STORAGE POLICY IF NOT EXISTS map_cold_90d PROPERTIES (
  "storage_resource" = "doris_cold_minio",
  "cooldown_ttl" = "90d"
);
