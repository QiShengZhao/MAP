#!/bin/bash
# Refresh only the checkpoint settings owned by this entrypoint on restart.
set -euo pipefail
URI="${FLINK_CHECKPOINT_URI:-file:///opt/flink/checkpoints}"
CONF=/opt/flink/conf/flink-conf.yaml
sed -i '/^# BEGIN MAP checkpoints$/,/^# END MAP checkpoints$/d' "$CONF"
cat >> "$CONF" <<EOF
# BEGIN MAP checkpoints
state.backend: rocksdb
state.checkpoints.dir: ${URI}
execution.checkpointing.interval: 30s
EOF

# 3A4-2：checkpoint 迁 S3（MinIO）——只在 URI 真是 s3:// 时才追加 s3.* 配置，
# 不污染本地 file:// 开发/测试路径（避免给不需要 S3 的场景强行要求凭据）。
# Dockerfile 已启用 Flink 自带的 flink-s3-fs-hadoop 插件。这里的键名
# （s3.endpoint / s3.path.style.access / s3.access-key / s3.secret-key）是
# Flink 文档里 flink-s3-fs-hadoop 认的配置项，内部会转译成对应的 Hadoop S3A
# 属性（fs.s3a.*）。use_path_style 必须开——同 ADR-02 记录的 Doris 冷存储
# S3 Resource 那个坑：不开的话请求会按 AWS 默认的 virtual-hosted 寻址把桶名
# 拼进主机名，MinIO 没有对应通配 DNS，直接 UnknownHostException。
if [[ "${URI}" == s3://* ]]; then
  cat >> "$CONF" <<EOF
s3.endpoint: ${FLINK_S3_ENDPOINT:-http://minio:9000}
s3.path.style.access: true
s3.access-key: ${FLINK_S3_ACCESS_KEY:-minioadmin}
s3.secret-key: ${FLINK_S3_SECRET_KEY:-minioadmin}
EOF
fi
echo '# END MAP checkpoints' >> "$CONF"

exec /docker-entrypoint.sh "$@"
