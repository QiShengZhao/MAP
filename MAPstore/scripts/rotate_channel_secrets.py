#!/usr/bin/env python
"""Re-encrypt Commerce payment-channel credentials with the current keyring.

The command defaults to a read-only dry run. ``--apply`` updates ciphertexts;
plaintext is never printed. Keep previous keys configured until verification.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys


async def amain() -> int:
    parser = argparse.ArgumentParser(
        description="Re-encrypt Commerce payment channel secrets")
    parser.add_argument("--apply", action="store_true",
                        help="persist re-encrypted ciphertext (default: dry-run)")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args()

    from MAPstore.core.database import session_for
    from MAPstore.core.db_bindings import ORDER
    from MAPstore.backend.platform_services.payment.channels import rotate_channel_secrets
    from MAPstore.core.secret_box import SecretBoxError

    try:
        async with session_for(ORDER) as db:
            report = await rotate_channel_secrets(db, apply=args.apply)
    except SecretBoxError as exc:
        print(f"[refuse] {exc}", file=sys.stderr)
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
