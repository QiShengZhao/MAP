# 阶段 3：内容运营 + 平台数据面 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 平台内容运营（banner/公告/CMS 页）、平台经营仪表盘、外部渠道发布失败可见、分库绑定、提现/拒绝小修。

**Architecture:** 新 `PlatformContent` 模型（CATALOG 域）承载三态内容，管理端 `/v1/platform/content` 写入、`/v1/shop/content` 只读（带缓存与失效）；shopfront 公告条/首页 banner/`/pages/:handle`；console 仪表盘接 `/v1/platform/overview?by_tenant=1`；distribution 审批失败聚合进 run 状态；shop_erp 全部 DB 依赖切 `get_db_for(CATALOG)`。

**Tech Stack:** Python/FastAPI/SQLAlchemy、alembic、React 18 + TanStack Query + Vite、pytest。

**Spec:** `docs/superpowers/specs/2026-08-12-erp-console-shop-integration-design.md` 阶段 3（3.1–3.5）。

**测试运行约定:** 后端测试从 `/Users/feifei/MAP/backend` 执行 `../.venv-test/bin/python -m pytest <target> -q -p no:cacheprovider`。

---

## 任务总览

| # | 任务 | 涉及文件 |
|---|---|---|
| 1 | PlatformContent 模型 + 迁移 + 管理/只读 API | `models.py`、迁移、`routes_platform.py`、`shop_catalog/api.py` + 测试 |
| 2 | console 内容管理页 | `endpoints.ts`、`CommerceContentPage.tsx`、`App.tsx`、`Layout.tsx` |
| 3 | shopfront 内容渲染（公告/banner/CMS 页） | `client.ts`、`hooks.ts`、`layout.tsx`、`home.tsx`、`CmsPage.tsx`、`App.tsx`、i18n |
| 4 | 平台经营仪表盘 | `endpoints.ts`、`DashboardPage.tsx` |
| 5 | 渠道发布失败可见 | `shop_erp/api.py` + `webfront/apps/erp/src/pages/AgentPage.tsx` + 测试 |
| 6 | 分库绑定（shop_erp → CATALOG） | `db_bindings.py`、`shop_erp/*.py`、`events.py` + 测试 |
| 7 | 小修：提现提示 + 店铺拒绝软删 | `routes_platform.py`、`shop_erp/api.py`、console 两页 + 测试 |

---

## Task 1: PlatformContent 模型 + 迁移 + 管理/只读 API

**Files:**
- Modify: `backend/app/domain/models.py`
- Modify: `backend/app/infra/db_bindings.py`（`platform_contents` → CATALOG）
- Create: `backend/alembic/versions/20260812_0079_platform_content.py`
- Modify: `backend/app/api/routes_platform.py`（content CRUD）
- Modify: `services/shop_catalog/api.py`（`/v1/shop/content`）
- Test: `backend/tests/test_platform_content.py`（新建）

- [ ] **Step 1: 写失败测试**

新建 `backend/tests/test_platform_content.py`：

```python
"""平台内容实体（banner/公告/CMS 页）测试。"""
import pytest
from sqlalchemy import select

from app.domain.models import User

pytestmark = pytest.mark.asyncio


async def _padm(client, db_session, email="content-adm@x.com"):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": "content-adm"})
    u = await db_session.scalar(select(User).where(User.email == email))
    u.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def test_platform_content_crud_and_public(client, db_session):
    h = await _padm(client, db_session)

    r = await client.post("/v1/platform/content", headers=h, json={
        "content_type": "announcement", "handle": "global-shipping",
        "titles": {"en": "Free shipping over $50", "zh-CN": "满 50 美元免运费"},
        "bodies": {}, "sort_order": 1, "active": True})
    assert r.status_code == 200, r.text
    cid = r.json()["id"]

    r = await client.post("/v1/platform/content", headers=h, json={
        "content_type": "banner", "handle": "spring", "image_url": "https://x/b.png",
        "link_url": "/collection/sale", "sort_order": 0, "active": True})
    assert r.status_code == 200

    r = await client.post("/v1/platform/content", headers=h, json={
        "content_type": "cms_page", "handle": "about-new",
        "titles": {"en": "New About", "zh-CN": "新关于页"},
        "bodies": {"en": "Paragraph one\n\nParagraph two",
                   "zh-CN": "第一段\n\n第二段"}, "active": True})
    assert r.status_code == 200

    # 列表 + 类型筛选
    r = await client.get("/v1/platform/content", headers=h)
    assert r.status_code == 200 and len(r.json()["items"]) == 3
    r = await client.get("/v1/platform/content?type=banner", headers=h)
    assert len(r.json()["items"]) == 1

    # 前台只读（带 lang 本地化）
    r = await client.get("/v1/shop/content?type=announcement&lang=zh-CN")
    assert r.status_code == 200
    items = r.json()["items"]
    assert items[0]["title"] == "满 50 美元免运费"

    r = await client.get("/v1/shop/content?type=cms_page&lang=en")
    page = r.json()["items"][0]
    assert page["handle"] == "about-new"
    assert page["title"] == "New About"
    assert "Paragraph two" in page["body"]

    # 停用后前台不可见
    r = await client.put(f"/v1/platform/content/{cid}", headers=h,
                         json={"active": False})
    assert r.status_code == 200
    r = await client.get("/v1/shop/content?type=announcement")
    assert r.json()["items"] == []

    # 删除
    r = await client.delete(f"/v1/platform/content/{cid}", headers=h)
    assert r.status_code == 200
```

（若 `/v1/shop/content` 响应字段命名与测试不符，以最终实现为准调整断言——但字段名：`items`，每项含 `id/handle/content_type/title/body/image_url/link_url`。）

- [ ] **Step 2: 运行测试确认失败**

Run: `../.venv-test/bin/python -m pytest tests/test_platform_content.py -v`
Expected: FAIL（路由不存在 → 404/405）

- [ ] **Step 3: 模型 + 绑定 + 迁移**

`models.py` 末尾（`ShopBlogPost` 之后）追加：

```python
class PlatformContent(Base):
    """平台前台内容实体：banner（首页轮播）/ announcement（顶部公告）/
    cms_page（落地页）。titles/bodies 为 {locale: 文案} 多语言。"""
    __tablename__ = "platform_contents"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    content_type: Mapped[str] = mapped_column(String(24), index=True)
    handle: Mapped[str] = mapped_column(String(128), default="")
    titles: Mapped[dict] = mapped_column(JSON, default=dict)
    bodies: Mapped[dict] = mapped_column(JSON, default=dict)
    image_url: Mapped[str] = mapped_column(String(512), default="")
    link_url: Mapped[str] = mapped_column(String(512), default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(default=True)
    start_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    end_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
```

`db_bindings.py` 表映射追加：`"platform_contents": CATALOG,  # 平台前台内容，目录域只读消费`

迁移 `backend/alembic/versions/20260812_0079_platform_content.py`（先 `alembic heads` 确认 down_revision，沿用 0077/0078 的 `_has_column` 守卫模式，因 0001 用 create_all）：

```python
"""add platform_contents table.

Revision ID: 0079
Revises: 0078
"""
import sqlalchemy as sa
from alembic import op

revision = "0079"
down_revision = "0078"
branch_labels = None
depends_on = None


def _has_column(table: str, column: str) -> bool:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    return column in [c["name"] for c in insp.get_columns(table)]


def upgrade() -> None:
    if _has_column("platform_contents", "id"):
        return
    op.create_table(
        "platform_contents",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("content_type", sa.String(24), nullable=False, index=True),
        sa.Column("handle", sa.String(128), nullable=False, default=""),
        sa.Column("titles", sa.JSON(), nullable=True),
        sa.Column("bodies", sa.JSON(), nullable=True),
        sa.Column("image_url", sa.String(512), nullable=False, default=""),
        sa.Column("link_url", sa.String(512), nullable=False, default=""),
        sa.Column("sort_order", sa.Integer(), nullable=False, default=0),
        sa.Column("active", sa.Boolean(), nullable=False, default=True),
        sa.Column("start_at", sa.DateTime(), nullable=True),
        sa.Column("end_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("platform_contents")
```

- [ ] **Step 4: 管理端 API（routes_platform.py）**

文件末尾追加（`_invalidate_catalog` 附近有平台租户解析模式可复用）：

```python
# ---------- 平台内容实体（banner / 公告 / CMS 页） ----------
class ContentIn(BaseModel):
    content_type: Literal["banner", "announcement", "cms_page"]
    handle: str = ""
    titles: dict = Field(default_factory=dict)
    bodies: dict = Field(default_factory=dict)
    image_url: str = ""
    link_url: str = ""
    sort_order: int = Field(0, ge=0)
    active: bool = True
    start_at: str | None = None
    end_at: str | None = None


class ContentPatchIn(ContentIn):
    content_type: Literal["banner", "announcement", "cms_page"] | None = None


def _content_admin(c: PlatformContent) -> dict:
    return {"id": c.id, "content_type": c.content_type, "handle": c.handle,
            "titles": c.titles or {}, "bodies": c.bodies or {},
            "image_url": c.image_url, "link_url": c.link_url,
            "sort_order": c.sort_order, "active": c.active,
            "start_at": c.start_at.isoformat() if c.start_at else None,
            "end_at": c.end_at.isoformat() if c.end_at else None,
            "created_at": c.created_at.isoformat(),
            "updated_at": c.updated_at.isoformat()}


@router.get("/content")
async def admin_list_content(content_type: str = "", active: bool | None = None,
                             auth: AuthContext = padm, db=Depends(get_db)):
    from services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    q = select(PlatformContent).where(PlatformContent.tenant_id == ptid)
    if content_type:
        q = q.where(PlatformContent.content_type == content_type)
    if active is not None:
        q = q.where(PlatformContent.active.is_(active))
    rows = (await db.scalars(q.order_by(PlatformContent.sort_order,
                                        PlatformContent.created_at.desc()))).all()
    return {"items": [_content_admin(c) for c in rows]}


@router.post("/content")
async def admin_create_content(req: ContentIn,
                               auth: AuthContext = padm, db=Depends(get_db)):
    from services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    c = PlatformContent(tenant_id=ptid, **req.model_dump(exclude_none=True))
    db.add(c)
    await db.commit()
    await _invalidate_catalog(db, ptid)
    return _content_admin(c)


@router.put("/content/{content_id}")
async def admin_update_content(content_id: str, req: ContentPatchIn,
                               auth: AuthContext = padm, db=Depends(get_db)):
    from services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    c = await db.get(PlatformContent, content_id)
    if not c or c.tenant_id != ptid:
        raise HTTPException(404, "content not found")
    for k, v in req.model_dump(exclude_none=True).items():
        setattr(c, k, v)
    await db.commit()
    await _invalidate_catalog(db, ptid)
    return _content_admin(c)


@router.delete("/content/{content_id}")
async def admin_delete_content(content_id: str,
                               auth: AuthContext = padm, db=Depends(get_db)):
    from services.shop_common import platform_tenant_id
    ptid = await platform_tenant_id(db)
    c = await db.get(PlatformContent, content_id)
    if not c or c.tenant_id != ptid:
        raise HTTPException(404, "content not found")
    await db.delete(c)
    await db.commit()
    await _invalidate_catalog(db, ptid)
    return {"ok": True}
```

（`PlatformContent`/`ContentIn` 需 import：PlatformContent 已在 models import 列表追加；`Literal` 已 import。`_invalidate_catalog` 目前只清 `cat:*`——本任务扩展它同时清 `ctn:*`：见 Step 6。）

- [ ] **Step 5: 前台只读 API（shop_catalog/api.py）**

在文件末尾追加：

```python
@router.get("/content")
async def list_content(content_type: str | None = Query(None),
                       lang: str | None = Query(None),
                       request: Request = None,
                       db=Depends(get_db)):
    """平台内容实体（免登录）：banner / announcement / cms_page。

    只返回 active 且在生效窗口内的内容；titles/bodies 按 lang 本地化。
    结果缓存 60s（`ctn:{type}:{lang}`），管理端写路径失效。
    """
    from app.domain.models import PlatformContent
    shop_id = await resolve_shop_id(db, None)
    lng = _resolve_lang(request, lang)
    key = f"ctn:{content_type or '*'}:{lng}"

    async def _load():
        now_dt = datetime.utcnow()
        q = select(PlatformContent).where(
            PlatformContent.tenant_id == shop_id,
            PlatformContent.active.is_(True),
            or_(PlatformContent.start_at.is_(None),
                PlatformContent.start_at <= now_dt),
            or_(PlatformContent.end_at.is_(None),
                PlatformContent.end_at >= now_dt))
        if content_type:
            q = q.where(PlatformContent.content_type == content_type)
        rows = (await db.scalars(q.order_by(
            PlatformContent.sort_order,
            PlatformContent.created_at.desc()))).all()
        out = []
        for c in rows:
            titles = getattr(c, "titles", None) or {}
            bodies = getattr(c, "bodies", None) or {}
            out.append({
                "id": c.id, "content_type": c.content_type,
                "handle": c.handle,
                "title": _localized(titles, lng, ""),
                "body": _localized(bodies, lng, ""),
                "image_url": c.image_url, "link_url": c.link_url,
                "sort_order": c.sort_order,
            })
        return {"items": out}

    return await _cached(key, _CACHE_TTL, _load)
```

（`datetime` 需已 import（文件顶部有 `from datetime import ...`？若无则补）。）

- [ ] **Step 6: _invalidate_catalog 扩展清 ctn**

`routes_platform.py` 的 `_invalidate_catalog` 追加：

```python
    await invalidate_prefix("ctn:")
```

- [ ] **Step 7: 运行测试确认通过 + 回归**

Run: `../.venv-test/bin/python -m pytest tests/test_platform_content.py -v` — PASS
Run: `../.venv-test/bin/python -m pytest tests/test_platform_api.py tests/test_migrations.py -q` — PASS

- [ ] **Step 8: 提交**

```bash
git add backend/app/domain/models.py backend/app/infra/db_bindings.py backend/alembic/versions/20260812_0079_platform_content.py backend/app/api/routes_platform.py services/shop_catalog/api.py backend/tests/test_platform_content.py
git commit -m "feat(platform): 内容实体 PlatformContent（banner/公告/CMS）+ 管理/只读 API + 缓存失效"
```

---

## Task 2: console 内容管理页

**Files:**
- Modify: `webfront/packages/shared/src/types.ts`（AdminContent）
- Modify: `webfront/packages/shared/src/api/endpoints.ts`（content CRUD）
- Create: `webfront/apps/console/src/pages/CommerceContentPage.tsx`
- Modify: `webfront/apps/console/src/App.tsx`、`components/Layout.tsx`、`packages/shared/src/i18n.tsx`（nav 键）

- [ ] **Step 1: 类型 + client**

`types.ts` 追加：

```ts
export interface AdminContent {
  id: string;
  content_type: "banner" | "announcement" | "cms_page";
  handle: string;
  titles: Record<string, string>;
  bodies: Record<string, string>;
  image_url: string;
  link_url: string;
  sort_order: number;
  active: boolean;
  start_at: string | null;
  end_at: string | null;
  created_at: string;
  updated_at: string;
}
```

`endpoints.ts` adminApi 追加：

```ts
    platformContent: (params?: { type?: string; active?: boolean }) =>
      api.get<{ items: AdminContent[] }>("/v1/platform/content", params),
    createPlatformContent: (body: Partial<AdminContent>) =>
      api.post<AdminContent>("/v1/platform/content", body),
    updatePlatformContent: (id: string, body: Partial<AdminContent>) =>
      api.put<AdminContent>(`/v1/platform/content/${id}`, body),
    deletePlatformContent: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/platform/content/${id}`),
```

（import 类型追加 `AdminContent`。）

- [ ] **Step 2: CommerceContentPage**

创建 `webfront/apps/console/src/pages/CommerceContentPage.tsx`（完整代码，模式同 CommerceBlogPage）：

```tsx
// 平台内容实体：banner / 公告 / CMS 页面（多语言）
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, EmptyState, Spinner, useAuth, type AdminContent } from "@map/shared";

const LANGS = ["en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it", "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he"];
const TYPE_LABEL: Record<string, string> = {
  banner: "首页轮播图", announcement: "顶部公告", cms_page: "落地页",
};

interface FormState {
  content_type: string; handle: string; image_url: string; link_url: string;
  sort_order: string; active: boolean;
  titles: Record<string, string>; bodies: Record<string, string>;
}

export function CommerceContentPage() {
  const { admin } = useAuth();
  const qc = useQueryClient();
  const [type, setType] = useState("");
  const [err, setErr] = useState("");
  const [editing, setEditing] = useState<AdminContent | null>(null);
  const [form, setForm] = useState<FormState>({
    content_type: "banner", handle: "", image_url: "", link_url: "",
    sort_order: "0", active: true, titles: {}, bodies: {},
  });

  const { data, isLoading } = useQuery({
    queryKey: ["admin-content", type],
    queryFn: () => admin.platformContent({ type: type || undefined }),
  });
  const items = data?.items ?? [];
  const invalidate = () => qc.invalidateQueries({ queryKey: ["admin-content"] });
  const onErr = (e: unknown) => setErr(e instanceof ApiClientError ? e.message : "操作失败");

  const save = useMutation({
    mutationFn: () => {
      const body = {
        content_type: form.content_type, handle: form.handle.trim(),
        image_url: form.image_url, link_url: form.link_url,
        sort_order: Number(form.sort_order), active: form.active,
        titles: Object.fromEntries(Object.entries(form.titles).filter(([, v]) => v.trim())),
        bodies: Object.fromEntries(Object.entries(form.bodies).filter(([, v]) => v.trim())),
      };
      return editing
        ? admin.updatePlatformContent(editing.id, body)
        : admin.createPlatformContent(body);
    },
    onSuccess: () => { setErr(""); setEditing(null); invalidate(); },
    onError: onErr,
  });
  const del = useMutation({
    mutationFn: (c: AdminContent) => admin.deletePlatformContent(c.id),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: onErr,
  });
  const openEdit = (c: AdminContent) => {
    setEditing(c);
    setForm({
      content_type: c.content_type, handle: c.handle, image_url: c.image_url,
      link_url: c.link_url, sort_order: String(c.sort_order), active: c.active,
      titles: { ...c.titles }, bodies: { ...c.bodies },
    });
  };
  const setLang = (field: "titles" | "bodies", lang: string, value: string) =>
    setForm((f) => ({ ...f, [field]: { ...f[field], [lang]: value } }));

  const inputCls = "w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent";

  return (
    <div className="mx-auto max-w-5xl overflow-y-auto p-6">
      <div className="mb-4 flex items-center justify-between">
        <div>
          <h2 className="mb-1 text-lg font-semibold">平台内容</h2>
          <p className="text-sm text-dim">banner 轮播 / 顶部公告 / 落地页（CMS）· 多语言</p>
        </div>
        <Button onClick={() => { setEditing(null); setForm({ content_type: "banner", handle: "", image_url: "", link_url: "", sort_order: "0", active: true, titles: {}, bodies: {} }); }}>新建内容</Button>
      </div>
      {err && <p className="mb-3 text-sm text-err">{err}</p>}
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <select className="rounded-md border border-border bg-panel px-2 py-1.5 text-sm outline-none focus:border-accent"
          value={type} onChange={(e) => setType(e.target.value)}>
          <option value="">全部类型</option>
          {Object.entries(TYPE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </div>
      {isLoading ? (
        <div className="flex justify-center py-10"><Spinner /></div>
      ) : items.length === 0 ? (
        <EmptyState title="暂无内容" hint="点击右上角「新建内容」发布第一条" />
      ) : (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className="px-4 py-3 text-left">类型</th>
                <th className="px-4 py-3 text-left">标题（默认语言）</th>
                <th className="px-4 py-3 text-left">Handle</th>
                <th className="px-4 py-3 text-left">排序</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-left">操作</th>
              </tr>
            </thead>
            <tbody>
              {items.map((c) => (
                <tr key={c.id} className="border-t border-border/60">
                  <td className="px-4 py-3">{TYPE_LABEL[c.content_type] ?? c.content_type}</td>
                  <td className="px-4 py-3 font-medium">{c.titles["zh-CN"] || c.titles["en"] || c.handle}</td>
                  <td className="px-4 py-3 font-mono text-xs text-dim">{c.handle}</td>
                  <td className="px-4 py-3 text-dim">{c.sort_order}</td>
                  <td className="px-4 py-3">
                    <span className={`rounded-full px-2 py-0.5 text-xs ${c.active ? "bg-ok/15 text-ok" : "bg-surface text-dim"}`}>
                      {c.active ? "启用" : "停用"}
                    </span>
                  </td>
                  <td className="px-4 py-3">
                    <span className="flex gap-2">
                      <button className="text-accent hover:underline" onClick={() => openEdit(c)}>编辑</button>
                      <button className="text-err hover:underline"
                        onClick={() => { if (confirm(`删除内容「${c.handle}」？`)) del.mutate(c); }}>删除</button>
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {editing && (
        <div className="fixed inset-0 z-30 animate-fade-in bg-black/40" onClick={() => setEditing(null)}>
          <div className="absolute inset-y-0 right-0 flex max-h-full w-full animate-slide-in-right flex-col rounded-l-[20px] border border-border/60 bg-white/85 shadow-2xl backdrop-blur-2xl max-w-2xl" onClick={(e) => e.stopPropagation()}>
            <header className="flex shrink-0 items-center justify-between px-6 py-4">
              <h3 className="text-sm font-semibold">编辑内容 · {editing.handle || editing.id.slice(0, 8)}</h3>
              <button onClick={() => setEditing(null)} className="flex h-7 w-7 items-center justify-center rounded-full text-dim hover:bg-surface hover:text-text">✕</button>
            </header>
            <div className="flex-1 overflow-y-auto px-6 pb-6">
              <div className="grid grid-cols-2 gap-3">
                <label className="block text-xs text-dim">类型
                  <select className={inputCls} value={form.content_type}
                    onChange={(e) => setForm({ ...form, content_type: e.target.value })}>
                    {Object.entries(TYPE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                  </select>
                </label>
                <label className="block text-xs text-dim">Handle
                  <input className={inputCls} value={form.handle}
                    onChange={(e) => setForm({ ...form, handle: e.target.value })} />
                </label>
                {form.content_type === "banner" && (
                  <>
                    <label className="block text-xs text-dim">图片 URL
                      <input className={inputCls} value={form.image_url}
                        onChange={(e) => setForm({ ...form, image_url: e.target.value })} />
                    </label>
                    <label className="block text-xs text-dim">跳转链接
                      <input className={inputCls} value={form.link_url}
                        onChange={(e) => setForm({ ...form, link_url: e.target.value })} />
                    </label>
                  </>
                )}
                <label className="block text-xs text-dim">排序
                  <input type="number" className={inputCls} value={form.sort_order}
                    onChange={(e) => setForm({ ...form, sort_order: e.target.value })} />
                </label>
                <label className="flex items-center gap-2 text-xs text-dim">
                  <input type="checkbox" checked={form.active}
                    onChange={(e) => setForm({ ...form, active: e.target.checked })} />
                  启用
                </label>
                <label className="col-span-2 block text-xs text-dim">标题（默认语言）
                  <input className={inputCls} value={form.titles["en"] ?? ""}
                    onChange={(e) => setLang("titles", "en", e.target.value)} />
                </label>
                <label className="col-span-2 block text-xs text-dim">正文（默认语言，空行分段）
                  <textarea rows={4} className={inputCls} value={form.bodies["en"] ?? ""}
                    onChange={(e) => setLang("bodies", "en", e.target.value)} />
                </label>
                <details className="col-span-2 rounded-lg border border-border">
                  <summary className="cursor-pointer px-3 py-2 text-xs text-dim">多语言（22 语，仅填需要覆盖的）</summary>
                  <div className="max-h-80 overflow-y-auto p-3">
                    {LANGS.filter((l) => l !== "en").map((l) => (
                      <div key={l} className="mb-3">
                        <div className="mb-0.5 text-[11px] text-dim">{l}</div>
                        <input className={inputCls} placeholder="标题" value={form.titles[l] ?? ""}
                          onChange={(e) => setLang("titles", l, e.target.value)} />
                        <textarea rows={2} className={`${inputCls} mt-1`} placeholder="正文"
                          value={form.bodies[l] ?? ""} onChange={(e) => setLang("bodies", l, e.target.value)} />
                      </div>
                    ))}
                  </div>
                </details>
              </div>
              <div className="mt-4 flex justify-end gap-2">
                <Button variant="ghost" onClick={() => setEditing(null)}>取消</Button>
                <Button disabled={save.isPending} onClick={() => save.mutate()}>
                  {save.isPending ? "保存中…" : "保存"}
                </Button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
```

- [ ] **Step 3: 路由 + 导航 + i18n 键**

`App.tsx`：import + `<Route path="/commerce/content" element={<CommerceContentPage />} />`（/payouts 之后）。
`Layout.tsx` NAV 追加：`{ to: "/commerce/content", key: "nav_commerce_content", icon: "📣" }`。
`packages/shared/src/i18n.tsx`：zh-CN `nav_commerce_content: "内容管理"`；en-US `nav_commerce_content: "Content"`。

- [ ] **Step 4: 类型检查 + 构建**

Run: `cd /Users/feifei/MAP/webfront && npx tsc -p apps/console/tsconfig.json --noEmit` — clean
Run: `npm run build:console` — 成功

- [ ] **Step 5: 提交**

```bash
git add webfront/packages/shared/src/types.ts webfront/packages/shared/src/api/endpoints.ts webfront/apps/console/src/ webfront/packages/shared/src/i18n.tsx
git commit -m "feat(console): 平台内容管理页（banner/公告/落地页 + 多语言）"
```

---

## Task 3: shopfront 内容渲染（公告/banner/CMS 页）

**Files:**
- Modify: `webfront/apps/shopfront/src/api/client.ts`（getContent）、`api/hooks.ts`（useContent）
- Create: `webfront/apps/shopfront/src/components/content.tsx`（AnnouncementBar + BannerCarousel + CmsPage）
- Modify: `webfront/apps/shopfront/src/App.tsx`（公告条 + CMS 路由）
- Modify: `webfront/apps/shopfront/src/components/home.tsx`（banner 区）
- Modify: `webfront/apps/shopfront/src/i18n/en.ts` + `zh-CN.ts`（键）

- [ ] **Step 1: client + hooks**

`client.ts` 追加：

```ts
  getContent: (type?: string) =>
    req<any>(`/v1/shop/content${type ? `?type=${encodeURIComponent(type)}` : ""}`).then((r) => r?.items ?? []),
```

`hooks.ts` 追加：

```ts
export const useContent = (type?: string) =>
  useQuery({
    queryKey: ["content", type, currentLang()],
    queryFn: () => shopApi.getContent(type),
    staleTime: 60_000,
  });
```

- [ ] **Step 2: content.tsx 组件**

创建 `webfront/apps/shopfront/src/components/content.tsx`：

```tsx
// 平台内容渲染：顶部公告条 / 首页 banner 轮播 / CMS 落地页
import { Link } from "react-router-dom";
import { useI18n } from "@/i18n";
import { useContent } from "@/api/hooks";
import { Container } from "@/components/ui";

/** 顶部公告条：只取一条（sort_order 最小），整条可点击 */
export function AnnouncementBar() {
  const { data } = useContent("announcement");
  const item = data?.[0];
  if (!item?.title) return null;
  const inner = (
    <span className="text-sm font-medium">{item.title}</span>
  );
  return (
    <div className="bg-cobalt-700 px-4 py-1.5 text-center text-white">
      {item.link_url ? (
        <Link to={item.link_url} className="hover:underline">{inner}</Link>
      ) : inner}
    </div>
  );
}

/** 首页 banner 轮播：CSS scroll-snap 横向滚动（无第三方依赖） */
export function BannerCarousel() {
  const { data } = useContent("banner");
  const banners = (data ?? []).filter((b) => b.image_url);
  if (banners.length === 0) return null;
  return (
    <Container className="py-4">
      <div className="flex snap-x snap-mandatory gap-3 overflow-x-auto pb-1">
        {banners.map((b) => (
          <a key={b.id} href={b.link_url || undefined}
            className="snap-start shrink-0 basis-[92%] sm:basis-[45%] lg:basis-[30%]">
            <img src={b.image_url} alt={b.title || b.handle}
              className="h-44 w-full rounded-2xl object-cover" loading="lazy" />
            {b.title && <p className="mt-1 text-sm font-medium text-ink">{b.title}</p>}
          </a>
        ))}
      </div>
    </Container>
  );
}

/** CMS 落地页：/pages/:handle */
export function CmsPage() {
  const { t } = useI18n();
  const { handle = "" } = useParams();
  const { data, isLoading } = useContent("cms_page");
  const page = (data ?? []).find((p) => p.handle === handle);
  const paragraphs = (page?.body ?? "").split(/\n\s*\n/).filter(Boolean);
  if (isLoading) return null;
  if (!page) {
    return (
      <Container className="py-20 text-center">
        <p className="text-lg text-ink-dim">{t("content.notFound")}</p>
      </Container>
    );
  }
  return (
    <Container className="py-12">
      <h1 className="font-serif text-3xl text-ink">{page.title}</h1>
      <div className="mt-6 max-w-3xl space-y-4 leading-relaxed text-ink-dim">
        {paragraphs.map((p, i) => <p key={i}>{p}</p>)}
      </div>
    </Container>
  );
}
```

（需 `import { useParams } from "react-router-dom";`；`Container` 从 ui 导入——先读 `components/ui.tsx` 确认导出。）

- [ ] **Step 3: App.tsx 接线**

- `import { AnnouncementBar } from "@/components/content";`；`const CmsPageLazy = lazy(() => import("@/components/content").then((m) => ({ default: m.CmsPage })));`
- 布局中 `<Header />` 之前渲染 `<AnnouncementBar />`（找到 App 的布局 JSX——Header/Outlet/Footer 结构处）。
- 路由追加：`<Route path="/pages/:handle" element={<CmsPageLazy />} />`

- [ ] **Step 4: home.tsx banner**

`HomePage` 组件 JSX 顶部（第一个 section 之前）插入 `<BannerCarousel />`（import 自 `@/components/content`）。

- [ ] **Step 5: i18n 键**

`en.ts` + `zh-CN.ts` 追加：
en: `"content.notFound": "Page not found",`
zh-CN: `"content.notFound": "页面不存在",`

- [ ] **Step 6: 类型检查 + 构建 + 产物**

Run: `cd /Users/feifei/MAP/webfront && npx tsc -p apps/shopfront/tsconfig.json --noEmit` — clean
Run: `npm run build:shopfront` — 成功
Run: `git add backend/app/static/store/ && git commit -m "build(shopfront): 内容渲染构建产物"`

- [ ] **Step 7: 提交**

```bash
git add webfront/apps/shopfront/src/
git commit -m "feat(shopfront): 平台内容渲染——顶部公告条/banner 轮播/CMS 落地页"
```

---

## Task 4: 平台经营仪表盘

**Files:**
- Modify: `webfront/packages/shared/src/api/endpoints.ts`（platformOverview）
- Modify: `webfront/apps/console/src/pages/DashboardPage.tsx`

- [ ] **Step 1: client 方法**

`endpoints.ts` adminApi 追加：

```ts
    platformOverview: (params?: { tenant_id?: string; by_tenant?: number }) =>
      api.get<Record<string, any>>("/v1/platform/overview", params),
```

- [ ] **Step 2: DashboardPage 经营区块**

`DashboardPage.tsx`：先读 `/v1/platform/overview` 的实际返回字段（routes_platform.py:41-192：gmv/orders_today/pending_ship/open_refunds/low_stock/trend/tenants/users；by_tenant=1 时含 by_tenant[]：tenant_id/tenant_name/slug/gmv_cents/orders/low_stock/store_status；trend[]：date/orders/gmv_cents——以实际字段为准）。追加查询与区块：

```tsx
  const overview = useQuery({
    queryKey: ["platform-overview"],
    queryFn: () => admin.platformOverview({ by_tenant: 1 }),
  });
  const ov = overview.data as any;

  // 在现有三卡下方渲染「平台经营」区块
```

渲染（用 Card + 简单 CSS 条形图）：

```tsx
      {ov?.shop && (
        <div className="mt-6">
          <h3 className="mb-3 text-base font-semibold">平台经营</h3>
          <div className="grid gap-4 sm:grid-cols-4">
            <Card><p className="text-xs text-dim">平台 GMV</p>
              <p className="tnum mt-1 text-2xl font-semibold">{(ov.shop.gmv_cents / 100).toFixed(2)}</p></Card>
            <Card><p className="text-xs text-dim">今日订单</p>
              <p className="tnum mt-1 text-2xl font-semibold">{ov.shop.orders_today ?? 0}</p></Card>
            <Card><p className="text-xs text-dim">待发货</p>
              <p className="tnum mt-1 text-2xl font-semibold">{ov.shop.pending_ship ?? 0}</p></Card>
            <Card><p className="text-xs text-dim">低库存</p>
              <p className="tnum mt-1 text-2xl font-semibold">{ov.shop.low_stock ?? 0}</p></Card>
          </div>
          <div className="mt-4 overflow-hidden rounded-lg border border-border">
            <table className="w-full text-sm">
              <thead><tr>
                <th className="px-4 py-3 text-left">商家</th>
                <th className="px-4 py-3 text-left">GMV</th>
                <th className="px-4 py-3 text-left">订单</th>
                <th className="px-4 py-3 text-left">低库存</th>
              </tr></thead>
              <tbody>
                {[...(ov.shop.by_tenant ?? [])].sort((a, b) => b.gmv_cents - a.gmv_cents)
                  .slice(0, 8).map((t: any) => (
                    <tr key={t.tenant_id} className="border-t border-border/60">
                      <td className="px-4 py-3">{t.tenant_name}</td>
                      <td className="px-4 py-3">${(t.gmv_cents / 100).toFixed(2)}</td>
                      <td className="px-4 py-3">{t.orders}</td>
                      <td className="px-4 py-3 text-dim">{t.low_stock}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
```

（字段已按实际返回核对：`shop.gmv_cents`/`orders_today`/`pending_ship`/`low_stock`/`by_tenant[]`（tenant_name/gmv_cents/orders/low_stock），routes_platform.py:145-192。）

- [ ] **Step 3: 类型检查 + 构建**

Run: `cd /Users/feifei/MAP/webfront && npx tsc -p apps/console/tsconfig.json --noEmit` — clean
Run: `npm run build:console` — 成功

- [ ] **Step 4: 提交**

```bash
git add webfront/packages/shared/src/api/endpoints.ts webfront/apps/console/src/pages/DashboardPage.tsx
git commit -m "feat(console): 平台经营仪表盘（GMV/订单/低库存/商家排行）"
```

---

## Task 5: 渠道发布失败可见

**Files:**
- Modify: `services/shop_erp/api.py`（distribution 审批约 746-778）
- Modify: `webfront/apps/erp/src/pages/AgentPage.tsx`（失败展示）
- Test: `backend/tests/test_channel_connectors.py`（追加）

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_channel_connectors.py` 追加：

```python
async def test_distribution_approval_surfaces_failures(client, db_session):
    """分发审批：部分渠道发布失败 → run 标记 failed 且失败明细可见。"""
    from app.domain.erp_models import ErpAgentRun
    from app.domain.models import Product
    from sqlalchemy import select

    reg, h = await _register(client, "dist-fail@x.com", "dist-fail")
    tid = reg["tenant_id"]
    p = Product(tenant_id=tid, name="Fail SKU", price_cents=1990, stock=5,
                category_id="c1", active=False)
    db_session.add(p)
    await db_session.commit()

    # 分发到未配置凭据的外部渠道（amazon）——生成待审批任务
    r = await client.post("/v1/erp/distribution/run", headers=h, json={
        "channel": "amazon", "langs": ["en"], "only_inactive": True})
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]

    # 审批 → 发布失败（缺凭据）→ run 应为 failed 且含失败明细
    r = await client.post(f"/v1/erp/agent/runs/{run_id}/approve", headers=h)
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["status"] == "failed", run
    assert run.get("output_json", {}).get("failed"), run
    assert run["output_json"]["failed"][0]["product_id"] == p.id
```

（先读 test_channel_connectors.py 的现有 helper——它已有 `_register` 与商品造数方式；amazon 渠道在无凭据时应返回失败——确认 ExternalMarketplaceConnector 的 publish_product 在缺凭据时 `res.success=False`，若非则测试改为断言 run.status == "failed" 且 failed 列表含该商品。）

- [ ] **Step 2: 运行测试确认失败**

Run: `../.venv-test/bin/python -m pytest tests/test_channel_connectors.py::test_distribution_approval_surfaces_failures -v`
Expected: FAIL（当前 catch 后 run 仍 completed）

- [ ] **Step 3: distribution 审批失败聚合**

`services/shop_erp/api.py` distribution 审批块（约 746-778）改造：

```python
        items = (run.plan_json or {}).get("items", [])
        published: list[str] = []
        failed: list[dict] = []
        for it in items:
            pid = str(it.get("product_id") or "")
            ch = str(it.get("channel") or "self")
            if not pid:
                continue
            try:
                if ch == "self":
                    await _create_listing_task(
                        ListingCreate(product_id=pid, action="publish"), auth, db)
                else:
                    conn = get_connector(ch)
                    res = await conn.publish_product(
                        db=db, auth=auth, product_id=pid, channel=ch)
                    if not res.success:
                        raise RuntimeError(res.error or "publish failed")
                published.append(pid)
            except Exception as ex:  # noqa: BLE001 —— 单件失败记入明细，不中断整体
                log.warning("distribute publish %s -> %s failed: %s", pid, ch, ex)
                failed.append({"product_id": pid, "channel": ch,
                               "error": str(ex)[:500]})
        run.status = "failed" if failed else "completed"
        run.completed_at = _now()
        run.output_json = {**(run.output_json or {}),
                           "published": published, "failed": failed}
        run.error = ("; ".join(
            f"{f['product_id'][:8]}@{f['channel']}: {f['error']}"
            for f in failed))[:2000] if failed else ""
        record_audit(db, auth, action="agent.distribution.approved",
                     entity_type="agent_run", entity_id=run.id,
                     after={"published": published, "failed": failed})
```

- [ ] **Step 4: AgentPage 失败展示**

`webfront/apps/erp/src/pages/AgentPage.tsx`：运行详情中（renders output_json 处）增加失败明细渲染——找到 run 详情输出区，追加：

```tsx
          {run.output_json?.failed && run.output_json.failed.length > 0 && (
            <div className="mt-2 rounded-lg bg-err/10 p-3">
              <div className="mb-1 text-xs font-semibold text-err">发布失败明细</div>
              {run.output_json.failed.map((f: any, i: number) => (
                <p key={i} className="text-xs text-err">
                  {String(f.product_id ?? "").slice(0, 8)}@{f.channel}: {f.error}
                </p>
              ))}
            </div>
          )}
```

（以 AgentPage 实际渲染结构为准——先读该文件确认 run 详情 JSX 与 output_json 的访问方式。）

- [ ] **Step 5: 运行测试确认通过 + 回归**

Run: `../.venv-test/bin/python -m pytest tests/test_channel_connectors.py -q` — PASS
Run: `../.venv-test/bin/python -m pytest tests/test_erp_api.py tests/test_erp_agent.py -q -p no:cacheprovider` — PASS
Run: `cd /Users/feifei/MAP/webfront && npx tsc -p apps/erp/tsconfig.json --noEmit` — clean

- [ ] **Step 6: 提交**

```bash
git add services/shop_erp/api.py backend/tests/test_channel_connectors.py webfront/apps/erp/src/pages/AgentPage.tsx
git commit -m "feat(erp): 分发审批失败可见——run 标 failed + 失败明细（不再静默成功）"
```

（WIP：shop_erp/api.py 有 ops/health WIP，`git add -p` 只暂存本任务 hunk。）

---

## Task 6: 分库绑定（shop_erp → CATALOG）

**Files:**
- Modify: `backend/app/infra/db_bindings.py`（outbox/audit → CATALOG）
- Modify: `services/shop_erp/api.py`（`get_db` → `get_db_erp`，约 145 处）
- Modify: `services/shop_erp/mcp_server.py`、`agent_runtime.py` 等（若用 `get_db`/`session_factory`，同步切换）
- Modify: `services/shop_erp/events.py`（`publish_pending_events` → `session_for(CATALOG)`）
- Test: `backend/tests/test_db_boundaries.py`（绑定断言更新）

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_db_boundaries.py` 追加（先读该文件现有断言风格）：

```python
async def test_erp_service_bound_to_catalog(client):
    """shop_erp 服务必须绑定 CATALOG 逻辑库（分库灰度不静默断链）。"""
    from app.infra import db as db_mod
    from services.shop_erp import api as erp_api
    # 路由依赖应指向 CATALOG 会话
    for route in erp_api.router.routes:
        for dep in getattr(route, "dependant", None) and \
                route.dependant.dependencies or []:
            fn = dep.call
            if fn and getattr(fn, "__name__", "") == "get_db_erp":
                return
    raise AssertionError("no ERP route binds get_db_erp")
```

（该断言较脆——实现后若难写，退化为：直接断言 `erp_api.get_db_erp` 存在且 `session_maker("catalog")` 可用。以测试文件现有模式为准。）

- [ ] **Step 2: 运行测试确认失败**

Run: `../.venv-test/bin/python -m pytest tests/test_db_boundaries.py -v`
Expected: FAIL（当前 get_db 无 get_db_erp）

- [ ] **Step 3: 绑定调整**

`db_bindings.py`：
- `"erp_outbox_events": PLATFORM,   # 事件总线 outbox，平台基建` → `"erp_outbox_events": CATALOG,   # 事件总线 outbox：随 ERP 域（写方同库）`
- `"erp_audit_events": PLATFORM,    # 审计日志，平台基建` → `"erp_audit_events": CATALOG,    # 审计日志：随 ERP 域（写方同库）`

- [ ] **Step 4: shop_erp 全量切换**

`services/shop_erp/api.py`：
- import 区：`from app.infra.db import get_db, session_factory` → `from app.infra.db import get_db_for, session_factory`，并定义模块级：`get_db_erp = get_db_for(CATALOG)`（`from app.infra.db_bindings import CATALOG`）。
- 全文件 `db=Depends(get_db)` → `db=Depends(get_db_erp)`（sed 全量替换；注意先确认没有其他 `get_db` 语义被误用）。
- `mcp_server.py` / `agent_runtime.py` / `agent_executor.py` / `stock_ops.py` 等：grep 各自 `get_db`/`session_factory` 用法，后台任务会话统一 `session_for(CATALOG)`。

`events.py` `publish_pending_events`：`async with db_mod.session_factory() as db` → `async with db_mod.session_for(CATALOG) as db`。

- [ ] **Step 5: 运行测试确认通过 + 回归**

Run: `../.venv-test/bin/python -m pytest tests/test_db_boundaries.py tests/test_erp_api.py tests/test_erp_agent.py tests/test_erp_shop_modules.py tests/test_channel_connectors.py -q` — PASS
Run: 全量 `../.venv-test/bin/python -m pytest tests -q` — 全绿

- [ ] **Step 6: 提交**

```bash
git add backend/app/infra/db_bindings.py services/shop_erp/ backend/tests/test_db_boundaries.py
git commit -m "refactor(erp): shop_erp 绑定 CATALOG 逻辑库（outbox/audit 随迁），分库灰度不断链"
```

（WIP：shop_erp/api.py 有 ops/health WIP——`git add -p` 或先临时移除再恢复（参考阶段 2 做法：python 摘除 ops/health 块 → 整文件 add → 恢复）。全量 sed 替换会碰 WIP 区域的行吗？WIP 是新增函数不含 `Depends(get_db)`？——检查 ops/health 函数签名，若含则替换后在恢复块中同步替换。）

---

## Task 7: 小修——提现提示 + 店铺拒绝软删

**Files:**
- Modify: `backend/app/api/routes_platform.py`（reject 软删 + PayoutsPage 数据面若无 failed 态则不动后端）
- Modify: `services/shop_erp/api.py`（shop-apply 允许 rejected 重申请）
- Modify: `webfront/apps/console/src/pages/ShopsPage.tsx`（rejected 状态）
- Modify: `webfront/apps/console/src/pages/PayoutsPage.tsx`（刷新提示 + external_ref）
- Test: `backend/tests/test_shop_sellers.py` 或 `test_platform_api.py`（追加）

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_platform_api.py` 追加（或 test_shop_sellers.py，以现有 padm helper 为准）：

```python
async def test_reject_shop_keeps_record(client, db_session):
    """拒绝入驻：状态置 rejected 保留记录，商家可重新申请。"""
    from app.domain.models import SellerShop
    from sqlalchemy import select
    # 注册商家 + 申请
    cred = {"email": "rej@x.com", "password": "Str0ng!Passw0rd"}
    r = await client.post("/v1/auth/register", json={**cred, "tenant_name": "rej"})
    tid = r.json()["tenant_id"]
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    r = await client.post("/v1/erp/shop-apply", headers=h, json={
        "store_name": "Reject Store", "store_slug": "reject-store"})
    assert r.status_code == 200
    # 平台拒绝
    ah = await _padm_headers(client, db_session)  # 复用文件内现有 helper
    r = await client.post(f"/v1/platform/shops/{tid}/reject", headers=ah, json={})
    assert r.status_code == 200
    # 记录保留，状态 rejected
    shop = await db_session.scalar(select(SellerShop).where(
        SellerShop.tenant_id == tid))
    assert shop is not None and shop.status == "rejected"
    # 商家可重新申请
    r = await client.post("/v1/erp/shop-apply", headers=h, json={
        "store_name": "Reject Store 2", "store_slug": "reject-store"})
    assert r.status_code == 200 and r.json()["status"] == "apply"
```

（若 `_padm_headers` 在该文件不存在，用 test_platform_content.py 的 `_padm` 模式自建。）

- [ ] **Step 2: 运行测试确认失败**

Expected: FAIL（reject 删除行 → shop None）

- [ ] **Step 3: reject 软删**

`admin_reject_shop`（routes_platform.py ~2009）：`await db.delete(shop)` → `shop.status = "rejected"`（保留行；`invalidate_shop_id_cache` 调用保留）。

`shop_erp erp_shop_apply`（~5866-5869）：当前 `if shop and shop.status in ("active", "approved"): raise 409`——rejected 状态允许重新申请；`shop.status = "apply"` 分支已覆盖（任意非 active/approved 都置 apply）——确认无 status 枚举校验拦截（SellerShop.status 是自由字符串列，无 CHECK 约束则无需改模型）。

`erp_shop_profile` hint（~5838）：status == "rejected" 时 hint 显示"入驻被拒绝，可重新申请"——在 hint 三元链中补一个分支。

`ShopsPage.tsx` STATUS map 追加 `rejected: { l: "已拒绝", cls: "bg-err/15 text-err" }`；筛选 option 追加；操作列：rejected 状态允许"通过开店"（与 approved 同组，已有条件覆盖 apply/approved/suspended——补 rejected）。

`routes_platform.py` admin_list_shops 状态筛选无需改（status 字符串直接透传）。

- [ ] **Step 4: PayoutsPage 提现提示**

`webfront/apps/console/src/pages/PayoutsPage.tsx`（先读现状）：
- 列表加"刷新"按钮（refetch）。
- 若后端 settle 返回的 payout 有 `external_ref`，在操作列展示（成功打款但 webhook 未回写时提示"打款指令已提交，等待回调确认"）。
- 状态映射补说明：`requested` 的 tooltip 区分"待处理/出金中"——不改后端状态机，仅 UI 提示。

- [ ] **Step 5: 运行测试确认通过 + 回归**

Run: `../.venv-test/bin/python -m pytest tests/test_platform_api.py tests/test_shop_sellers.py -q -p no:cacheprovider` — PASS
Run: `cd /Users/feifei/MAP/webfront && npx tsc -p apps/console/tsconfig.json --noEmit && npm run build:console` — clean

- [ ] **Step 6: 提交**

```bash
git add backend/app/api/routes_platform.py services/shop_erp/api.py backend/tests/test_platform_api.py webfront/apps/console/src/pages/ShopsPage.tsx webfront/apps/console/src/pages/PayoutsPage.tsx
git commit -m "fix(console): 店铺拒绝软删留痕（可重新申请）；提现打款状态提示 + 刷新"
```

---

## 阶段 3 验收标准（对应 spec）

1. console 可发布 banner/公告/CMS 页；前台首页展示公告条与 banner，`/pages/:handle` 可访问且多语 ✓（Task 1/2/3）
2. console 平台经营仪表盘展示 GMV/订单/趋势/商家排行 ✓（Task 4）
3. 外部渠道发布失败在 ERP 任务里可见（不再静默成功）✓（Task 5）
4. `CATALOG_DATABASE_URL` 配置后 ERP 商品链路仍通（分库场景绑定正确）✓（Task 6）
5. 提现失败态可区分；店铺拒绝记录可查 ✓（Task 7）
