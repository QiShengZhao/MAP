#!/usr/bin/env python
"""二期批次 A · N4 验收：从轨迹归档重建 (context, action, outcome) 训练样本。

**这个脚本本身就是验收标准**（docs/phase2/batch0-plan.md §4.2 第 3 点 / §4.3）：
「写一个脚本，从任意一天的归档重建出 N 条训练样本——跑通才算验收。」

为什么把重建脚本当验收：光把 JSONL 写进 S3 不能证明格式可用。只有真的从归档
反向拼出训练样本，才知道当初存的字段够不够、缺没缺关键项。等两年后要蒸馏时
才发现格式不对，那批数据就白存了。

用法::

    # 从 S3 归档重建（按天）
    python scripts/rebuild_trajectory_samples.py --env prod --date 2026-08-12

    # 从库里的 agent_trajectories 重建（S3 未配置时的等价路径）
    python scripts/rebuild_trajectory_samples.py --from-db --limit 100

    # 只看统计，不输出样本
    python scripts/rebuild_trajectory_samples.py --from-db --stats-only
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def samples_from_steps(steps: list[dict]) -> list[dict]:
    """step 序列 → (context, action, outcome) 三元组样本。

    只有**带动作的** step 能成样本：没有 tool_call 的终局 step 描述的是结论
    而非决策，拿它训练等于教模型「不做动作」。

    ``outcome.verdict`` 为 None 表示尚未结算——这类样本可以用于行为克隆，但
    不能用于带奖励的训练。调用方要按 verdict 分流，所以这里如实透出而不是
    悄悄填一个默认值。
    """
    out: list[dict] = []
    for s in steps:
        call = s.get("tool_call")
        if not call:
            continue
        result = s.get("tool_result") or {}
        out.append({
            "run_id": s.get("run_id", ""),
            "step": s.get("step"),
            "ts": s.get("ts", ""),
            "context": {
                **(s.get("context_digest") or {}),
                "model": s.get("model", ""),
                "prompt_tokens": s.get("prompt_tokens", 0),
            },
            "action": {
                "name": call.get("name", ""),
                # 版本必须随样本走：不同版本的同名工具语义可能完全不同
                "version": call.get("version"),
                "args": call.get("args", {}),
            },
            "outcome": {
                "ok": result.get("ok"),
                "output": result.get("output", ""),
                "verdict": s.get("outcome_verdict"),
            },
        })
    return out


async def _steps_from_db(limit: int, env: str) -> list[list[dict]]:
    from sqlalchemy import select

    from thor.domain.models import AgentTrajectory
    from thor_platform import db as db_mod

    async with db_mod.session_factory() as db:
        rows = (await db.scalars(
            select(AgentTrajectory)
            .where(AgentTrajectory.env == env)
            .order_by(AgentTrajectory.created_at.desc())
            .limit(limit))).all()
    return [list(r.turns or []) for r in rows]


async def _steps_from_s3(env: str, date: str, tenant: str) -> list[list[dict]]:
    from thor_platform.config import settings
    from thor_platform.object_storage import object_storage

    yyyy, mm, dd = date.split("-")
    prefix = f"trajectories/{env}/"
    if tenant:
        prefix += f"{tenant}/{yyyy}/{mm}/{dd}/"
    runs: list[list[dict]] = []
    async with object_storage._client() as s3:
        paginator = s3.get_paginator("list_objects_v2")
        async for page in paginator.paginate(Bucket=settings.S3_BUCKET,
                                             Prefix=prefix):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                if (not key.endswith(".jsonl")
                        or f"/{yyyy}/{mm}/{dd}/" not in key):
                    continue
                raw = await object_storage.get(key)
                runs.append([json.loads(ln)
                             for ln in raw.decode("utf-8").splitlines() if ln])
    return runs


async def amain() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--env", default="prod", help="sim | prod")
    ap.add_argument("--date", default="", help="YYYY-MM-DD（S3 模式必填）")
    ap.add_argument("--tenant", default="", help="限定租户（S3 模式可选）")
    ap.add_argument("--from-db", action="store_true",
                    help="从 agent_trajectories 读，而非 S3")
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--out", default="", help="输出 JSONL 路径；缺省写 stdout")
    ap.add_argument("--stats-only", action="store_true")
    args = ap.parse_args()

    if args.from_db:
        runs = await _steps_from_db(args.limit, args.env)
    else:
        if not args.date:
            ap.error("S3 模式需要 --date YYYY-MM-DD（或改用 --from-db）")
        runs = await _steps_from_s3(args.env, args.date, args.tenant)

    samples = [s for steps in runs for s in samples_from_steps(steps)]
    labelled = sum(1 for s in samples if s["outcome"]["verdict"] is not None)

    print(f"runs={len(runs)} steps={sum(len(r) for r in runs)} "
          f"samples={len(samples)} labelled={labelled}", file=sys.stderr)
    if not samples:
        # 明确区分「没有数据」与「重建失败」——前者是正常的冷启动状态
        print("no samples rebuilt (归档为空或该日无已完成 run)", file=sys.stderr)
        return 0
    if args.stats_only:
        return 0

    lines = "\n".join(json.dumps(s, ensure_ascii=False) for s in samples)
    if args.out:
        Path(args.out).write_text(lines + "\n", encoding="utf-8")
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(lines)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(amain()))
