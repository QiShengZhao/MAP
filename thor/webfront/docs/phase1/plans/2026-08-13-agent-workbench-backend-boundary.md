# Agent 工作台后端边界 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 Agent 工作台补齐后端边界：ERP 商户通过 `/v1/erp/agent/*` 消费 workflow，Admin 通过 `/v1/platform/agent/*` 做跨租户控制。

**Architecture:** 复用现有 `WorkflowEngine`、`RunQueue`、`WorkflowDef/WorkflowRun`。新增薄路由层，不改执行引擎。ERP 写接口使用租户 `require_admin`，平台控制接口使用 `require_platform_admin`。

**Tech Stack:** FastAPI, SQLAlchemy async, pytest, fakeredis, httpx.

---

## Scope

本计划先完成后端 API 边界与测试。前端 ERP 工作台迁移、console 控制面改版在本计划验证通过后单独规划。

### Task 1: 创建 feature 分支

**Files:**
- No file changes.

- [ ] **Step 1: 创建分支**

```bash
cd /Users/feifei/MAP
git switch -c feat/agent-workbench-backend-boundary
```

- [ ] **Step 2: 确认分支**

```bash
git branch --show-current
```

Expected: `feat/agent-workbench-backend-boundary`

---

### Task 2: 新增 ERP workflow 薄路由

**Files:**
- Create: `services/shop_erp/workflow_api.py`
- Modify: `services/shop_erp/main.py`
- Modify: `backend/app/main.py`

- [ ] **Step 1: 写失败测试**

Create `backend/tests/test_agent_workbench_boundary.py`：

```python
"""Agent 工作台后端边界：ERP 商户 API 与平台控制 API。"""
from sqlalchemy import select
from app.domain.models import User, TenantMember
from app.infra import db as db_mod


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register", json={**cred, "tenant_name": tenant_name})
    login = await client.post("/v1/auth/login", json=cred)
    tok = login.json()["access_token"]
    return {"email": email, "token": tok,
            "headers": {"Authorization": f"Bearer {tok}"},
            "reg": login.json()}


async def _make_member(client, db_session, email, tenant_name, role="member"):
    reg = await _register(client, email, tenant_name)
    async with db_mod.SessionLocal() as db:
        user = await db.scalar(select(User).where(User.email == email))
        member = await db.scalar(select(TenantMember).where(
            TenantMember.tenant_id == reg["reg"]["tenant_id"],
            TenantMember.user_id == user.id))
        member.role = role
        await db.commit()
    login = await client.post("/v1/auth/login", json={
        "email": email, "password": "Str0ng!Passw0rd"})
    tok = login.json()["access_token"]
    return {"token": tok, "headers": {"Authorization": f"Bearer {tok}"},
            "reg": reg["reg"]}


async def test_erp_workflow_create_and_list_tenant_scoped(client, db_session):
    owner = await _make_member(client, db_session, "wf-owner@x.com", "wf-owner", "owner")
    other = await _make_member(client, db_session, "wf-other@x.com", "wf-other", "owner")

    r = await client.post("/v1/erp/agent/workflows", headers=owner["headers"], json={
        "name": "owner-wf", "description": "owner flow", "nodes": [], "edges": [],
        "enabled": True, "on_complete": [],
    })
    assert r.status_code == 201, r.text

    owner_list = (await client.get("/v1/erp/agent/workflows", headers=owner["headers"])).json()
    other_list = (await client.get("/v1/erp/agent/workflows", headers=other["headers"])).json()
    assert len(owner_list) == 1
    assert owner_list[0]["name"] == "owner-wf"
    assert other_list == []


async def test_erp_member_cannot_create_workflow(client, db_session):
    member = await _make_member(client, db_session, "wf-member@x.com", "wf-member", "member")
    r = await client.post("/v1/erp/agent/workflows", headers=member["headers"], json={
        "name": "no", "nodes": [], "edges": [], "enabled": True, "on_complete": [],
    })
    assert r.status_code == 403


async def test_platform_agent_workflows_require_padm(client, db_session):
    owner = await _make_member(client, db_session, "wf-padm@x.com", "wf-padm", "owner")
    r = await client.get("/v1/platform/agent/workflows", headers=owner["headers"])
    assert r.status_code == 403
```

Run:

```bash
cd /Users/feifei/MAP/backend
../.venv-test/bin/python -m pytest tests/test_agent_workbench_boundary.py -q -p no:cacheprovider --no-cov
```

Expected: FAIL, route not found / 404.

- [ ] **Step 2: 创建 ERP workflow 路由**

Create `services/shop_erp/workflow_api.py`:

```python
"""ERP 商户 Agent 工作台 workflow 薄路由。"""
from fastapi import APIRouter, Depends

from app.api import routes_workflow as base
from app.api.deps import get_auth, get_db, require_admin

router = APIRouter(prefix="/v1/erp/agent", tags=["erp-agent-workflow"])


@router.post("/workflows", status_code=201)
async def create_workflow(req: base.WorkflowReq, auth=Depends(require_admin),
                          db=Depends(get_db)):
    return await base.create_workflow(req, auth, db)


@router.get("/workflows")
async def list_workflows(auth=Depends(get_auth), db=Depends(get_db)):
    return await base.list_workflows(auth, db)


@router.get("/workflows/{workflow_id}")
async def get_workflow(workflow_id: str, auth=Depends(get_auth),
                       db=Depends(get_db)):
    return await base.get_workflow(workflow_id, auth, db)


@router.put("/workflows/{workflow_id}")
async def update_workflow(workflow_id: str, req: base.WorkflowReq,
                          auth=Depends(require_admin), db=Depends(get_db)):
    return await base.update_workflow(workflow_id, req, auth, db)


@router.delete("/workflows/{workflow_id}")
async def delete_workflow(workflow_id: str, auth=Depends(require_admin),
                          db=Depends(get_db)):
    return await base.delete_workflow(workflow_id, auth, db)


@router.post("/workflows/{workflow_id}/validate")
async def validate_workflow(workflow_id: str, req: base.WorkflowReq | None = None,
                            auth=Depends(require_admin), db=Depends(get_db)):
    return await base.validate_workflow(workflow_id, req, auth, db)


@router.post("/workflows/{workflow_id}/runs", status_code=202)
async def trigger_workflow(workflow_id: str, req: base.WorkflowTriggerReq,
                           auth=Depends(get_auth), db=Depends(get_db)):
    return await base.trigger_workflow(workflow_id, req, auth, db)


@router.get("/workflow-runs")
async def list_workflow_runs(workflow_id: str | None = None,
                             status: str | None = None,
                             limit: int = 20, offset: int = 0,
                             auth=Depends(get_auth), db=Depends(get_db)):
    return await base.list_workflow_runs(workflow_id, status, limit, offset,
                                         auth, db)


@router.get("/workflow-runs/{run_id}")
async def get_workflow_run(run_id: str, auth=Depends(get_auth),
                           db=Depends(get_db)):
    return await base.get_workflow_run(run_id, auth, db)


@router.post("/workflow-runs/{run_id}/cancel")
async def cancel_workflow_run(run_id: str, auth=Depends(get_auth),
                              db=Depends(get_db)):
    return await base.cancel_workflow_run(run_id, auth, db)


@router.post("/workflow-runs/{run_id}/resume")
async def resume_workflow_run(run_id: str, auth=Depends(require_admin),
                              db=Depends(get_db)):
    return await base.resume_workflow_run(run_id, auth, db)
```

- [ ] **Step 3: 注册到 shop-erp 独立进程**

Modify `services/shop_erp/main.py`:

```python
from services.shop_erp import workflow_api as erp_workflow_api
...
app.include_router(erp_workflow_api.router)
```

- [ ] **Step 4: 注册到主后端聚合进程**

Modify `backend/app/main.py`:

```python
from services.shop_erp import workflow_api as micro_erp_workflow
...
app.include_router(micro_erp_workflow.router)
```

- [ ] **Step 5: 跑测试确认通过**

Run:

```bash
cd /Users/feifei/MAP/backend
../.venv-test/bin/python -m pytest tests/test_agent_workbench_boundary.py -q -p no:cacheprovider --no-cov
```

Expected: PASS.

---

### Task 3: 新增平台 workflow 控制路由

**Files:**
- Create: `backend/app/api/routes_platform_agent.py`
- Modify: `backend/app/main.py`

- [ ] **Step 1: 写失败测试**

Append to `backend/tests/test_agent_workbench_boundary.py`:

```python
async def _padm(client, db_session):
    owner = await _make_member(client, db_session, "wf-padm2@x.com", "wf-padm2", "owner")
    async with db_mod.SessionLocal() as db:
        user = await db.scalar(select(User).where(User.email == "wf-padm2@x.com"))
        user.is_platform_admin = True
        await db.commit()
    login = await client.post("/v1/auth/login", json={
        "email": "wf-padm2@x.com", "password": "Str0ng!Passw0rd"})
    tok = login.json()["access_token"]
    return {"headers": {"Authorization": f"Bearer {tok}"}}


async def test_platform_agent_can_list_and_disable_workflow(client, db_session):
    owner = await _make_member(client, db_session, "wf-ctrl-owner@x.com", "wf-ctrl-owner", "owner")
    padm = await _padm(client, db_session)

    created = (await client.post("/v1/erp/agent/workflows", headers=owner["headers"], json={
        "name": "control-wf", "nodes": [], "edges": [], "enabled": True,
        "on_complete": [],
    })).json()

    listed = (await client.get("/v1/platform/agent/workflows", headers=padm["headers"])).json()
    assert any(w["id"] == created["id"] for w in listed)

    r = await client.post(
        f"/v1/platform/agent/workflows/{created['id']}/disable",
        headers=padm["headers"])
    assert r.status_code == 200

    detail = (await client.get("/v1/erp/agent/workflows", headers=owner["headers"])).json()
    assert detail[0]["enabled"] is False
```

Run and expect FAIL 404.

- [ ] **Step 2: 创建平台控制路由**

Create `backend/app/api/routes_platform_agent.py`:

```python
"""平台级 Agent/Workflow 控制：跨租户查看、停用、恢复。"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from app.api.deps import AuthContext, require_platform_admin
from app.domain.models import WorkflowDef, WorkflowRun
from app.infra.db import get_db

router = APIRouter(prefix="/v1/platform/agent", tags=["platform-agent"])
padm = Depends(require_platform_admin)


def _wf(w: WorkflowDef) -> dict:
    return {
        "id": w.id, "tenant_id": w.tenant_id, "name": w.name,
        "description": w.description, "nodes": w.nodes, "edges": w.edges,
        "enabled": w.enabled, "on_complete": w.on_complete or [],
        "created_at": w.created_at.isoformat() if w.created_at else "",
        "updated_at": w.updated_at.isoformat() if w.updated_at else "",
    }


@router.get("/workflows")
async def list_workflows(auth: AuthContext = padm, db=Depends(get_db)):
    rows = (await db.execute(select(WorkflowDef).order_by(
        WorkflowDef.created_at.desc()).limit(200))).scalars().all()
    return [_wf(w) for w in rows]


@router.get("/workflow-runs")
async def list_workflow_runs(tenant_id: str | None = None,
                             limit: int = 100,
                             auth: AuthContext = padm, db=Depends(get_db)):
    stmt = select(WorkflowRun).order_by(WorkflowRun.created_at.desc()).limit(min(limit, 200))
    if tenant_id:
        stmt = stmt.where(WorkflowRun.tenant_id == tenant_id)
    rows = (await db.execute(stmt)).scalars().all()
    return [{
        "id": r.id, "tenant_id": r.tenant_id, "workflow_id": r.workflow_id,
        "status": r.status, "trigger": r.trigger, "error": r.error,
        "parent_run_id": r.parent_run_id,
        "started_at": r.started_at.isoformat() if r.started_at else "",
        "finished_at": r.finished_at.isoformat() if r.finished_at else "",
        "created_at": r.created_at.isoformat() if r.created_at else "",
    } for r in rows]


async def _get_workflow(db, workflow_id: str) -> WorkflowDef:
    wf = await db.get(WorkflowDef, workflow_id)
    if not wf:
        raise HTTPException(404, "workflow not found")
    return wf


@router.post("/workflows/{workflow_id}/disable")
async def disable_workflow(workflow_id: str, auth: AuthContext = padm,
                           db=Depends(get_db)):
    wf = await _get_workflow(db, workflow_id)
    wf.enabled = False
    await db.commit()
    return {"ok": True, "enabled": False}


@router.post("/workflows/{workflow_id}/enable")
async def enable_workflow(workflow_id: str, auth: AuthContext = padm,
                          db=Depends(get_db)):
    wf = await _get_workflow(db, workflow_id)
    wf.enabled = True
    await db.commit()
    return {"ok": True, "enabled": True}
```

- [ ] **Step 3: 注册路由**

Modify `backend/app/main.py`:

```python
from app.api import routes_platform_agent
...
for r in (..., routes_workflow, routes_mcp, routes_platform_agent):
    app.include_router(r.router)
```

- [ ] **Step 4: 跑测试确认通过**

Run:

```bash
cd /Users/feifei/MAP/backend
../.venv-test/bin/python -m pytest tests/test_agent_workbench_boundary.py -q -p no:cacheprovider --no-cov
```

Expected: PASS.

---

### Task 4: 回归与提交

- [ ] **Step 1: 跑 workflow 相关回归**

```bash
cd /Users/feifei/MAP/backend
../.venv-test/bin/python -m pytest tests/test_workflow.py tests/test_agent_workbench_boundary.py -q -p no:cacheprovider --no-cov
```

Expected: PASS.

- [ ] **Step 2: 提交**

```bash
git -C /Users/feifei/MAP add services/shop_erp/workflow_api.py services/shop_erp/main.py backend/app/main.py backend/app/api/routes_platform_agent.py backend/tests/test_agent_workbench_boundary.py
git -C /Users/feifei/MAP commit -m "feat(agent): 增加 ERP 与平台 workflow 边界 API"
```

---

## Self-Review

- Spec coverage: API 边界、权限矩阵、平台控制已覆盖；前端迁移不在本计划。
- Placeholder scan: 无 TBD/TODO。
- Type consistency: 路由函数名与 base 函数保持一致。
