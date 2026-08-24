# 3E/3G 本地模型生命周期验证

日期：2026-08-24
状态：**LOCAL PASS / EXTERNAL WORKER AND GATEWAY PENDING**

ContinuousTraining 首次提交会在持久化并回读 queued Run 后返回
`training_queued`，不会继续调用 model evaluation 或 shadow。外部 worker 独立写入
succeeded authority receipt 后，`LocalModelLifecycleAdapters` 才提供
`model_eval` 与 `shadow` stage adapter。它只接受独立 completion authority 返回的
精确 `CompletedTrainingRunReceipt(status=succeeded)`，随后要求：

1. Registry authority 将同一 tenant/env/run/model/artifact 精确绑定，并返回
   `status=evaluated`、`is_routable=true` 和 admission SHA-256；
2. shadow authority 返回同一 ModelVersion 的完成观察，且
   `serving_enabled=false`；
3. lineage authority 将 TriggerEvent、TrainingRun、ModelVersion 与 shadow
   experiment 精确绑定并返回持久摘要。

同一适配器仅允许 `distilled` 和 `reward` 两种 model kind，因此 Reward Model 不再
需要旁路式的本地生命周期。任何 scope 漂移、额外/缺失 receipt 字段、truthy 非布尔值、
未成功 run、serving shadow 或 prod 事件均失败关闭，且不会继续调用下游 authority。

验证命令：

```bash
cd backend
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_local_model_lifecycle_adapters.py \
  tests/test_continuous_training.py
```

结果：`30 passed`。

该验证不启动训练 worker/GPU，不伪造 worker succeeded，不连接真实 Model Registry、
对象存储、Gateway 或生产流量；这些仍是部署边界。
