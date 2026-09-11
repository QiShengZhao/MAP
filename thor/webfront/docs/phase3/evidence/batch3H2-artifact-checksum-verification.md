# Batch 3H2-1 Training Artifact Checksum Boundary（PARTIAL）

范围：训练产物到模型 artifact store 的 checksum declaration，以及一个默认禁用、
显式注入的 ObjectStorage byte-read authority。该 evidence 不把 fake storage
interface 的本地测试称为真实 MinIO/S3 或最小权限验证。

`agent/intelligence/training/artifact_checksum.py` 新增纯校验的
`ArtifactChecksumDeclaration` 与 `ArtifactChecksumValidator`：声明必须精确绑定
tenant、`sim`/`prod`、model version、training run、bounded `s3://`/`minio://`
artifact URI 和小写 64 位 SHA-256。URI 的 userinfo、query、fragment、
credential-shaped 内容和不受支持 scheme 均 fail-closed；mapping schema 必须精确，
scope mismatch 不能跨 tenant/env/model/run。返回报告明确
`object_store_verified=false`，且该结论字段不可由 public constructor 覆写；
tenant/model/run identity 同样拒绝 credential marker、URL/userinfo、控制字符和
超长值。URI 还拒绝根路径、反斜杠和控制字符，因此不会伪造 object-store 读取或
checksum 成功。

本地验证：

```text
cd /Users/feifei/MAP/backend
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_training_artifact_checksum.py tests/test_training_models.py \
  tests/test_model_registry.py
```

结果：**48 passed，2 warnings**。其中新增 checksum 专项为 24 项断言用例；
其余为既有 training/model metadata 回归。

纯 declaration 边界本身仍不读对象；其状态保持 **PARTIAL**。实际对象读取仅由
下面的显式 authority 完成，且尚未连接真实 MinIO/S3、模型桶最小权限、训练
provider/GPU、artifact/model Registry 的持久化关联或 HA/恢复演练。

## Injected object-store verification authority seam

`agent/intelligence/training/artifact_verification.py` 只调用注入 authority 的
`verify_artifact(declaration)`，不包含 S3/MinIO client、凭据或 byte read。它要求
authority 回执精确绑定同一 tenant/env/model version/training run/URI/SHA-256，
`verified is True`、aware `verified_at`、secret-free authority/version；缺 authority、
异常、boolean/raw mapping、extra 字段、scope/time/credential-shaped 回执均返回
未验证且不回显 authority 内容。仅 strict receipt 可令
`object_store_verified=true`；public report 不能以构造器伪造该结论。

该 seam 的测试使用 fake authority，仅证明 receipt 边界，**不**证明 MinIO/S3
已读取对象字节或验证 checksum，整体仍为 **PARTIAL**。

```text
cd /Users/feifei/MAP/backend
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_training_artifact_verification.py
```

结果：**12 passed，2 warnings**。

## Explicit ObjectStorage byte authority

`agent/intelligence/training/artifact_object_storage_authority.py` 提供
`ArtifactObjectStorageVerificationAuthority`。它没有 module-level storage、默认
bucket 或凭据：只有调用方显式注入现有 `ObjectStorage`-shaped `get` interface、
固定 `map-models`-style bucket 和 clock 后才可用；原
`ArtifactObjectStoreVerificationService(None)` 仍保持 disabled/fail-closed。

对每个 declaration，它只接受 `s3://` 或 `minio://` 的固定 bucket，且 URI 必须
逐字映射为唯一 canonical key：
`models/{tenant}/env/{env}/versions/{model_version}/runs/{training_run}/artifact.bin`。
authority 只发一次 exact `get(key, bucket=...)`，从不 list/prefix scan，也没有
bucket fallback。它拒绝跨 tenant/env/model/run、其他 object name、空对象、非
`bytes`、超限 bytes、读取失败（缺失/ACL/网络统一不泄密）和 SHA-256 mismatch；
成功才构造既有严格、aware-time、secret-free `ArtifactVerificationReceipt`。
这里的 GET 是一次性把对象完整读入内存后再算 SHA-256；`max_object_bytes` 是读完
之后的 fail-closed 上限检查，并非 streaming 限流或提前中止读取。读取/ACL/网络
和 clock authority failure 回到既有 `artifact_verification_authority_unavailable`
（可重试/告警语义）；URI/scope/type/checksum 等数据错误维持
`artifact_verification_receipt_invalid`。

```text
cd /Users/feifei/MAP/backend
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_training_artifact_object_storage_authority.py \
  tests/test_training_artifact_checksum.py \
  tests/test_training_artifact_verification.py
```

结果：**49 passed，2 warnings**。新增专项先以缺模块 collection failure 证明红灯，
后用真实 ObjectStorage-shaped fake 覆盖 exact GET/bytes、s3/minio URI、canonical
scope、空/错误类型/超限/mismatch、storage exception、strict receipt 与默认禁用。

整体仍为 **PARTIAL**：没有真实 S3/MinIO endpoint、真实 ACL/deny 和 network
failure 注入、bucket IAM 最小权限、Registry admission API、独立 durable receipt，或
真实对象的跨租户 readback。该 authority 不执行 list/prefix、上传、删除或模型发布。

## Registry evaluated admission seam

`agent/intelligence/model_registry/artifact_admission.py` 在既有
`ModelAdmissionService` 的 benchmark/evaluated 状态机外增加唯一的持久化前置：
`ModelRegistryArtifactAdmissionService` 只从 Registry 的精确 tenant/env/
ModelVersion/ModelArtifact 行读取 URI、checksum 和 `lineage.training_run_id`，重建
3H2 declaration，经**显式注入**的 `ArtifactObjectStoreVerificationService` 成功后，
才在同一个 ORM transaction 调用既有 admission 并把 artifact 标为 `verified`。
它不创建 ObjectStorage client，不生成 deployment/audit 行，不调用 router、Gateway
或 serving。Registry URI 必须已经是上述 canonical model key；另一个 artifact 或
training run 的 receipt 不可替代。

authority missing、GET missing/ACL/network/clock 返回既有
`artifact_verification_authority_missing` / `artifact_verification_authority_unavailable`；
invalid receipt、cross-scope、URI/type/checksum 失败返回
`artifact_verification_receipt_invalid`。任一失败均 rollback，保持 ModelVersion
`draft`/non-routable、artifact `pending`、既有 deployment `registered`，不留下 lineage
audit mutation。首个成功会写 exact-field immutable `artifact_checksum` envelope，连同
strict-JSON canonical eval-suite、required benchmarks 及每项 benchmark 的 name/metric/
passed/finite score/threshold/evidence/tenant-env scope projection 与 digest；以后 fresh
SQLite session 的完全同一 replay 直接 durable readback、**零次 byte authority 调用**，
并保留第一次的 `verified_at`。任何 row URI/hash/run/artifact-id、显式 authority
identity、eval suite/required benchmark/benchmark projection，或 envelope
missing/extra/malformed 字段变化，均在 verifier 和状态 mutation 前以 secret-free conflict
拒绝，绝不重绑或覆写首次 envelope；bool、NaN/Inf、非 JSON 或 secret-shaped evidence
也不会被字符串化后接受。这仍是状态幂等，不是生产对象存储或 routing/serving 证明。

```text
cd /Users/feifei/MAP/backend
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_model_registry_artifact_admission.py \
  tests/test_model_registry.py tests/test_model_registry_service.py \
  tests/test_training_artifact_checksum.py \
  tests/test_training_artifact_verification.py \
  tests/test_training_artifact_object_storage_authority.py
```

新增专项先以模块缺失 collection failure 证明红灯，随后在 SQLite + real
ObjectStorage-shaped fake 上覆盖 canonical exact GET bytes、成功 evaluated、fresh
session replay（零 second read 与首次 `verified_at` 不变）、authority
missing/unavailable/invalid-receipt/checksum 分类、无部分 ModelVersion/Artifact/
Deployment/lineage 写入、foreign artifact receipt 拒绝，以及已成功 row 被 ORM
篡改 URI/hash/run/另 artifact/authority identity/envelope schema，或重放时改变 eval
suite、required list、threshold/score/passed/evidence/tenant-env scope 后的 pre-read conflict。
这仍是 **PARTIAL**：无真实 S3/MinIO/IAM/ACL、PostgreSQL RLS/并发锁、Registry HTTP
admission API、持续 evaluator、router/Gateway 或 serving/shadow 流量。
