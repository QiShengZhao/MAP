# ADR-10 · RewardSpec 整表纳入 L-X 保护，terms 为计算权威

状态：**已定案**（2026-08-17）· 批次：3B（3B3-1/2/3）· 出口验收 #6/#7 对应项

## 决策

1. **改 reward = 改优化目标 = 人审**。`reward_specs` 整表纳入 L-X：不存在「普通编辑」
   子集（与 Eval 拆 Suite/Threshold 两表不同——reward 定义的任何内容变更都改变
   优化目标）。唯一写入口 `reward_repo.apply_reward_update` 强制
   `RewardApprovalCredential`（非空审批人 + 可追溯 proposal_ref）；
   `ProtectedResource.REWARD_SPEC` 使 RSI 对该资源**无论方向一律拒绝**。
   首个模板落库同样走凭据闸，无种子豁免。
2. **`terms` 结构是计算权威，`objective_expr` 是审计文本**。计算（`intelligence/
   reward/compute.py`）只走 terms；expr 保留供人工对照。两份表达的漂移由
   `validate_expr_terms_consistency` 在落版本前强制拦截（文本级规范化比对，
   不是数值等价——这是审计一致性检查）。该校验上线首日即抓出默认模板自身的
   格式漂移（"0.20"≠"0.2"），按「修数据不放松判据」处置。
3. **确定性**：同 RewardVersion 同输入同输出（纯函数，缺失信号收集全量后显式抛
   `MissingSignalError`，不落 0 不落 None）；`reward_records` 幂等键
   `(decision_id, spec_key, reward_version)`，`reward_version` 列是 3F RM 训练
   按版本切数据的前提。

## 实现锚点

commits 91a4385 / 71d3b15 / 3a025d6；测试 `test_reward_registry.py`（无凭据被拦 +
RSI 全改动类型被 guard 拒）、`test_reward_compute.py`、`test_reward_consistency.py`。
Process Reward 契约（`engine/reward/contracts.py`，H6 冻结物）step 形态刻意留
自由 dict，待 3F 定稿——锁死会逼出变更单。

## 待决项

- 凭据真实性核验（proposal_ref 对审批记录的查证）是转-5 存储层强制的一部分，
  3C6/3H2 落地；当前凭据守「形状」（非空 + 可追溯引用），与 EvalRegistry
  Threshold 同一过渡态。
- Process Reward step 结构化：3F 定稿后升 dataclass（记变更单）。
