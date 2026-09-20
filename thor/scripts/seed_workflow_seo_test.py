"""电商 AI SEO 运营 skill 可用性验证：创建编排引用已安装的 SEO skill 并运行。

用法：python scripts/seed_workflow_seo_test.py   # 播种 + 触发 + 轮询
"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402

B = os.environ.get("WF_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
TOKEN = os.environ.get("PLATFORM_TOKEN", "")


def req(client, method, path, **kw):
    headers = kw.pop("headers", {})
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    r = client.request(method, f"{B}{path}", headers=headers, **kw)
    if r.status_code >= 400:
        raise SystemExit(f"{method} {path} failed: {r.status_code} {r.text}")
    return r


def upsert(client, list_path, create_path, put_fmt, payload, label):
    rows = req(client, "GET", list_path).json()
    hit = next((x for x in rows if x.get("name") == payload["name"]), None)
    if hit:
        req(client, "PUT", put_fmt.format(id=hit["id"]), json=payload)
        print(f"updated {label}: {payload['name']} ({hit['id']})")
        return hit["id"]
    r = req(client, "POST", create_path, json=payload)
    print(f"created {label}: {payload['name']} ({r.json()['id']})")
    return r.json()["id"]


def main():
    global TOKEN
    if not TOKEN:
        r = req(httpx.Client(), "POST", "/v1/auth/login",
                json={"email": "wf-console@x.com", "password": "E2eTest@123456"})
        TOKEN = r.json()["access_token"]
    client = httpx.Client(timeout=60)

    agent_id = upsert(client, "/v1/agents", "/v1/agents", "/v1/agents/{id}", {
        "name": "seo_optimizer",
        "description": "电商 SEO 优化专员：按 SEO 审计框架与电商元数据 SOP 优化商品",
        "instructions": (
            "你是电商 SEO 优化专员。必须严格遵循注入的 skill 框架执行：\n"
            "1. 按 seo-audit 框架先做诊断（技术/页面/内容三层）。\n"
            "2. 按 shopify-seo-metadata 原则生成标题与 meta（fill blanks, never overwrite）。\n"
            "3. 输出 JSON：{\"diagnosis\": str, \"seo_title\": str, "
            "\"meta_description\": str, \"schema_type\": str}"
        ),
        "model": "gpt-4o",
        "tools": [],
        "handoffs": [],
    }, "agent")

    wf_id = upsert(client, "/v1/workflows", "/v1/workflows", "/v1/workflows/{id}", {
        "name": "电商 SEO 运营验证",
        "description": "验证 GitHub 导入的 SEO skill 在 agent 节点中生效（seo-audit + "
                       "shopify-seo-metadata + shopify-json-ld + aeo）。",
        "nodes": [
            {"id": "n1", "name": "SEO 优化专员", "type": "agent",
             "agent_name": "seo_optimizer",
             "prompt": ("为以下商品做 SEO 优化：\n"
                        "商品：便携蓝牙音箱（1688 供货）\n"
                        "价格：$29.90，评价 4.8 分，关键词：蓝牙音箱、便携、防水\n"
                        "请结合注入的 SEO skill 输出优化方案 JSON。"),
             "skills": ["seo-audit", "shopify-seo-metadata",
                        "shopify-json-ld", "aeo"],
             "mcp": False, "max_turns": 6, "retry": 1,
             "position": {"x": 60, "y": 120}},
        ],
        "edges": [],
        "enabled": True,
    }, "workflow")

    r = req(client, "POST", f"/v1/workflows/{wf_id}/runs",
            json={"payload": {"source": "seo-skill-test"}})
    run_id = r.json()["run_id"]
    print(f"triggered run: {run_id}")

    for i in range(30):
        d = req(client, "GET", f"/v1/workflow-runs/{run_id}").json()
        st = d.get("status")
        print(f"[{i*10}s] run={st}", flush=True)
        if st in ("completed", "failed", "cancelled"):
            for n in d.get("nodes") or []:
                print(f"== {n.get('node_id')} {n.get('status')} "
                      f"err={str(n.get('error') or '')[:120]}")
                out = n.get("output")
                if out:
                    txt = out if isinstance(out, str) else json.dumps(
                        out, ensure_ascii=False)
                    print(f"   out: {txt[:800]}")
            break
        time.sleep(10)


if __name__ == "__main__":
    main()
