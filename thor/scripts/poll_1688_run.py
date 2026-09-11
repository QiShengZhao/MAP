"""1688 找货上架编排：轮询运行 + 自动审批 approval 节点。

用法：python scripts/poll_1688_run.py <run_id>
"""
import json
import sys
import time

import httpx

B = "http://127.0.0.1:8000"
tok = open("/tmp/e2e_tok.txt").read().strip()
h = {"Authorization": f"Bearer {tok}"}
run_id = sys.argv[1] if len(sys.argv) > 1 else ""

for i in range(50):
    r = httpx.get(f"{B}/v1/workflow-runs/{run_id}", headers=h, timeout=15)
    d = r.json()
    st = d.get("status")
    nodes = d.get("nodes") or []
    line = " | ".join(f"{n.get('node_id')}={n.get('status')}" for n in nodes)
    print(f"[{i*10}s] run={st} {line}", flush=True)
    if st == "awaiting_approval":
        apprs = httpx.get(f"{B}/v1/approvals", headers=h, timeout=15).json()
        for a in apprs:
            if a.get("run_id") == run_id:
                args = a.get("args") or {}
                print(f"   -> approving {a['id'][:8]} "
                      f"title={str(args.get('title', ''))[:40]}", flush=True)
                httpx.post(f"{B}/v1/approvals/{a['id']}/decide", headers=h,
                           json={"approved": True, "reason": "e2e auto-approve"},
                           timeout=15)
    if st in ("completed", "failed", "cancelled"):
        print("== FINAL ==")
        for n in nodes:
            print(f"== {n.get('node_id')} {n.get('status')} "
                  f"err={str(n.get('error') or '')[:150]}")
            out = n.get("output")
            if out:
                txt = out if isinstance(out, str) else json.dumps(
                    out, ensure_ascii=False)
                print(f"   out: {txt[:600]}")
        break
    time.sleep(10)
