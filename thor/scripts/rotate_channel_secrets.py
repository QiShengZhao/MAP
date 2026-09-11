#!/usr/bin/env python
"""二期批次 B · B6-7：把 payment_channels 密文滚到当前主密钥。

``SECRET_ENCRYPTION_KEYS`` 逗号分隔、新钥在前。本脚本用当前盒子
``reencrypt()`` 把每行密文滚到新钥上，滚完之后才能从 env 里摘掉旧钥。

默认 dry-run，只报告会改几行。``--apply`` 才写库。

明文永不打印。主密钥未配置直接失败，不装成轮换成功。

用法::

    python scripts/rotate_channel_secrets.py
    python scripts/rotate_channel_secrets.py --apply
    python scripts/rotate_channel_secrets.py --json --apply
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


async def amain() -> int:
    ap = argparse.ArgumentParser(
        description="Re-encrypt payment_channels secrets onto the current master key")
    ap.add_argument("--apply", action="store_true",
                    help="write re-encrypted ciphertext (default: dry-run)")
    ap.add_argument("--json", action="store_true", dest="as_json")
    args = ap.parse_args()

    from thor_platform.db import session_for
    from thor_platform.db_bindings import ORDER
    from MAPstore.backend.platform_services.payment.channels import rotate_channel_secrets
    from thor.security.secret_box import SecretBoxError

    try:
        async with session_for(ORDER) as db:
            report = await rotate_channel_secrets(db, apply=args.apply)
    except SecretBoxError as e:
        print(f"[refuse] {e}", file=sys.stderr)
        return 2

    if args.as_json:
        print(json.dumps(report, ensure_ascii=False))
        return 1 if report["failed"] else 0

    mode = "dry-run" if report["dry_run"] else "applied"
    print(f"[{mode}] would_rotate={report['would_rotate']} "
          f"rotated={report['rotated']} failed={len(report['failed'])}")
    for item in report["failed"]:
        print(f"  fail {item['provider']}: {item['error']}", file=sys.stderr)
    if report["dry_run"] and report["would_rotate"]:
        print("re-run with --apply to write", file=sys.stderr)
    return 1 if report["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(amain()))
