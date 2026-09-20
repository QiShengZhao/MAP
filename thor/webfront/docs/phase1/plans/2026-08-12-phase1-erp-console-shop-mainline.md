# 阶段 1：ERP / 管理端 / Shop 三端主干打通 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 打通三端主干——前台语言跟随、语种码统一、上架校验、缓存失效与商品事件、管理端门禁修复、console 接入平台商城运营。

**Architecture:** 后端两处小改（simple_cache 定向失效 + shop_common 语种别名）加 shop_erp/shop_catalog/console 三端接线；前端 shopfront 注入 lang、ERP 语种清单统一、console 新增商城运营页面组（复用后端已就绪的 `/v1/platform/*` 接口）。

**Tech Stack:** Python/FastAPI/SQLAlchemy（backend + services）、React 18 + TanStack Query + Vite（webfront）、pytest（aiosqlite + ASGITransport）。

**Spec:** `docs/superpowers/specs/2026-08-12-erp-console-shop-integration-design.md` 阶段 1（1.1–1.6）。

**验证基线（开工前跑一次确认当前绿）:** `python -m pytest backend/tests -x -q --timeout=300`（在仓库根目录）。

---

## 任务总览

| # | 任务 | 涉及文件 |
|---|---|---|
| 1 | simple_cache 定向失效 | `backend/app/infra/simple_cache.py` + 新测试 |
| 2 | 语种别名归一 + _localized 改造 | `services/shop_common.py` + `services/shop_catalog/api.py` + 新测试 |
| 3 | shopfront 请求注入 lang | `webfront/apps/shopfront/src/api/client.ts` |
| 4 | shopfront 增加 ms/he 语种 + EN 字典修复 + seo 键 | `webfront/apps/shopfront/src/i18n/*` |
| 5 | SEO locale/title/desc 跟随语言 | `webfront/apps/shopfront/src/seo/useSeo.ts` |
| 6 | ERP 刊登语种清单统一 | `webfront/apps/erp/src/pages/ListingPage.tsx` |
| 7 | shop_erp 上架校验 | `services/shop_erp/api.py` + `backend/tests/test_erp_api.py` |
| 7b | ERP 创建表单草稿/上架选项 | `webfront/apps/erp/src/pages/ProductsPage.tsx` |
| 8 | 平台商品上架校验 | `backend/app/api/routes_platform.py` + 新测试 |
| 9 | 商品域事件 + 缓存失效 | `services/shop_erp/api.py` + `backend/tests/test_erp_api.py` |
| 10 | console 门禁修复 | `webfront/apps/console/src/App.tsx` |
| 11 | adminApi 平台商城 client 方法 + 类型 | `webfront/packages/shared/src/api/endpoints.ts` + `types.ts` |
| 12 | console 商城运营页面（5 页 + 导航） | `webfront/apps/console/src/pages/*` + `App.tsx` + `Layout.tsx` |

---

## Task 1: simple_cache 定向失效

**Files:**
- Modify: `backend/app/infra/simple_cache.py`（在 `clear()` 后追加）
- Test: `backend/tests/test_simple_cache.py`（新建）

- [ ] **Step 1: 写失败测试**

```python
"""simple_cache 定向失效测试（Redis 不可用时走进程内后端）。"""
import pytest

pytestmark = pytest.mark.asyncio


async def test_invalidate_prefix_only_matching():
    from app.infra import simple_cache

    await simple_cache.set("cat:list:t1:a", {"x": 1})
    await simple_cache.set("cat:list:t1:b", {"x": 2})
    await simple_cache.set("cat:tree:t1", {"x": 3})
    await simple_cache.set("other:key", {"x": 4})
    assert await simple_cache.get("cat:list:t1:a") == {"x": 1}

    await simple_cache.invalidate_prefix("cat:list:t1:")
    assert await simple_cache.get("cat:list:t1:a") is None
    assert await simple_cache.get("cat:list:t1:b") is None
    # 不匹配前缀的键不受影响
    assert await simple_cache.get("cat:tree:t1") == {"x": 3}
    assert await simple_cache.get("other:key") == {"x": 4}
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest backend/tests/test_simple_cache.py -v`
Expected: FAIL，`AttributeError: module 'app.infra.simple_cache' has no attribute 'invalidate_prefix'`

- [ ] **Step 3: 实现 invalidate_prefix**

在 `clear()` 之后追加：

```python
async def invalidate_prefix(prefix: str) -> None:
    """定向失效：删除键名以 prefix 开头的缓存条目（不含 map:cache: 前缀）。

    Redis 后端跨实例共享、删除即时生效；内存后端按进程前缀清理。
    """
    r = _backend()
    if r is not None:
        try:
            keys = await r.keys(_PREFIX + prefix + "*")
            if keys:
                await r.delete(*keys)
            return
        except Exception:
            pass  # Redis 异常降级内存
    async with _lock:
        for k in [k for k in list(_entries) if k.startswith(prefix)]:
            del _entries[k]
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest backend/tests/test_simple_cache.py -v`
Expected: PASS（1 passed）

- [ ] **Step 5: 提交**

```bash
git add backend/app/infra/simple_cache.py backend/tests/test_simple_cache.py
git commit -m "feat(cache): simple_cache.invalidate_prefix 定向失效（Redis/内存双后端）"
```

---

## Task 2: 语种别名归一 + _localized 别名展开

**Files:**
- Modify: `services/shop_common.py`
- Modify: `services/shop_catalog/api.py:203-211`（`_localized`）
- Test: `backend/tests/test_shop_localization.py`（新建）

- [ ] **Step 1: 写失败测试**

```python
"""_localized 多语言回落 + 语种别名归一测试。"""
from services.shop_catalog.api import _localized


def test_localized_exact_and_fallback():
    d = {"en": "Tea cup", "ja": "茶碗"}
    assert _localized(d, "ja", "cup") == "茶碗"
    assert _localized(d, "ko", "cup") == "Tea cup"
    assert _localized(d, "", "cup") == "cup"
    assert _localized(None, "ja", "cup") == "cup"


def test_localized_alias_canonical():
    # 存储侧历史码 pt-BR / zh-TW，读取侧 pt / zh-Hant，均能命中
    d = {"pt-BR": "Xícara", "zh-TW": "繁體"}
    assert _localized(d, "pt", "cup") == "Xícara"
    assert _localized(d, "pt-BR", "cup") == "Xícara"
    assert _localized(d, "zh-Hant", "name") == "繁體"
    assert _localized(d, "zh-hant", "name") == "繁體"


def test_localized_case_insensitive_key():
    d = {"zh-cn": "简体"}
    assert _localized(d, "zh-CN", "name") == "简体"


def test_localized_base_lang_fallback():
    d = {"ja": "茶碗"}
    assert _localized(d, "ja-JP", "cup") == "茶碗"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest backend/tests/test_shop_localization.py -v`
Expected: FAIL（`test_localized_alias_canonical` 断言不满足——现有实现精确 key 匹配）

- [ ] **Step 3: shop_common.py 增加别名常量**

在 `services/shop_common.py` 文件末尾追加：

```python
# 语种码别名：存储侧（ERP 生成/历史数据）与读取侧（前台请求）不一致时归一映射。
# 小写规范键 → 规范码。例如 ERP 曾用 zh-Hant/pt-BR，前台规范是 zh-TW/pt。
LOCALE_ALIASES = {"zh-hant": "zh-tw", "pt-br": "pt"}


def normalize_locale(lang: str) -> str:
    """语种码归一：小写化 + 别名映射（zh-Hant → zh-TW、pt-BR → pt）。"""
    key = (lang or "").strip().lower()
    return LOCALE_ALIASES.get(key, key)
```

- [ ] **Step 4: 改造 `_localized`（services/shop_catalog/api.py）**

将现有 `_localized`（api.py:203-211）整体替换为：

```python
def _localized(d: dict | None, lang: str, fallback: str) -> str:
    """JSONB 多语言查找：精确 locale → 别名/主语言 → en → 原值。

    键大小写容忍；zh-Hant/pt-BR 等历史码经 normalize_locale 归一后与
    规范码（zh-TW/pt）互相命中。
    """
    if not lang or not isinstance(d, dict) or not d:
        return fallback
    from services.shop_common import normalize_locale
    keymap: dict[str, tuple] = {}
    for k, v in d.items():
        keymap.setdefault(normalize_locale(str(k)), (k, v))
    base = normalize_locale(lang)
    cands = [base]
    if "-" in base:
        cands.append(base.split("-")[0])
    cands.append("en")
    for c in cands:
        hit = keymap.get(c)
        if hit and hit[1]:
            return hit[1]
    return fallback
```

- [ ] **Step 5: 运行测试确认通过**

Run: `python -m pytest backend/tests/test_shop_localization.py -v`
Expected: PASS（4 passed）

- [ ] **Step 6: 回归相关测试**

Run: `python -m pytest backend/tests/test_ga_shopfront.py backend/tests/test_db_boundaries.py -q`
Expected: PASS（shopfront 读取路径不受影响）

- [ ] **Step 7: 提交**

```bash
git add services/shop_common.py services/shop_catalog/api.py backend/tests/test_shop_localization.py
git commit -m "feat(i18n): 语种码别名归一（zh-Hant→zh-TW、pt-BR→pt），_localized 历史码可命中"
```

---

## Task 3: shopfront 请求注入 lang

**Files:**
- Modify: `webfront/apps/shopfront/src/api/client.ts`

- [ ] **Step 1: 增加 currentLang 与注入**

在 `client.ts` 的 `req()` 函数（第 74 行 `async function req<...>` 之前）追加：

```ts
/** 当前 UI 语种（localStorage mapshop_lang，与 i18n 模块同源） */
export function currentLang(): string {
  try {
    return localStorage.getItem("mapshop_lang") || "";
  } catch {
    return "";
  }
}
```

将 `req()` 的 query 构建与 headers 构建改为（替换原第 82-101 行）：

```ts
  const { method = "GET", query, body, auth } = opts;
  const l = currentLang();
  const fullQuery = { ...(query ?? {}), lang: l || undefined };
  let url = path;
  if (fullQuery) {
    const sp = new URLSearchParams();
    for (const [k, v] of Object.entries(fullQuery)) {
      if (v !== undefined && v !== null && v !== "") sp.set(k, String(v));
    }
    const s = sp.toString();
    if (s) url += (url.includes("?") ? "&" : "?") + s;
  }
  const headers: Record<string, string> = {};
  if (body) headers["Content-Type"] = "application/json";
  if (l) headers["Accept-Language"] = l;
```

- [ ] **Step 2: 让 hooks.ts 复用 currentLang（消除重复）**

在 `webfront/apps/shopfront/src/api/hooks.ts` 中删除本地 `currentLang()` 定义（第 7-13 行），并把第 3 行 import 改为：

```ts
import { shopApi, currentLang, wishlistStore } from "./client";
```

- [ ] **Step 3: 类型检查与构建**

Run: `cd webfront && npx tsc -p apps/shopfront/tsconfig.json --noEmit`
Expected: 无错误

- [ ] **Step 4: 提交**

```bash
git add webfront/apps/shopfront/src/api/client.ts webfront/apps/shopfront/src/api/hooks.ts
git commit -m "feat(shopfront): 全部 /v1/shop 请求注入 lang 参数与 Accept-Language，UI 语言跟随生效"
```

---

## Task 4: shopfront 增加 ms/he 语种 + EN 字典中文残留修复 + seo 键

**Files:**
- Create: `webfront/apps/shopfront/src/i18n/ms.ts`、`webfront/apps/shopfront/src/i18n/he.ts`
- Modify: `webfront/apps/shopfront/src/i18n/index.tsx`
- Modify: `webfront/apps/shopfront/src/i18n/en.ts`、`webfront/apps/shopfront/src/i18n/zh-CN.ts`

- [ ] **Step 1: 新建 ms/he 字典（以 en 为底，后续再翻译）**

```bash
cp webfront/apps/shopfront/src/i18n/en.ts webfront/apps/shopfront/src/i18n/ms.ts
cp webfront/apps/shopfront/src/i18n/en.ts webfront/apps/shopfront/src/i18n/he.ts
```

- [ ] **Step 2: index.tsx 注册新语种**

修改 `webfront/apps/shopfront/src/i18n/index.tsx`：

1. import 区追加（在第 21 行 `import hi from "./hi";` 之后）：

```ts
import ms from "./ms";
import he from "./he";
```

2. `LANGS` 数组末尾（`{ code: "hi", ... }` 之后）追加：

```ts
  { code: "ms", name: "Bahasa Melayu" },
  { code: "he", name: "עברית" },
```

3. `dicts` 对象（第 54-55 行）改为：

```ts
const dicts: Record<Lang, Record<string, string>> = {
  en, "zh-CN": zh, "zh-TW": zhTW, ja, ko, de, fr, es, pt, it, nl, ru, pl, sv, tr, ar, th, vi, id, hi, ms, he,
};
```

- [ ] **Step 3: en.ts 修复中文残留 + 新增 seo 键**

在 `en.ts` 中：
1. 第 144 行 `"home.ed1Title": "青花新章 · 当季精选",` → `"home.ed1Title": "Qinghua New Chapter · Season's Picks",`
2. 第 146 行 `"home.ed1Cta": "查看新品",` → `"home.ed1Cta": "Shop New Arrivals",`
3. 第 150 行 `"home.ed2Cta": "了解配送",` → `"home.ed2Cta": "Learn About Delivery",`
4. 文件末尾（`"account.logout": "Sign out",` 之后、`};` 之前）追加：

```ts
  "seo.title": "MAP Shop — Cross-border marketplace",
  "seo.desc": "Global marketplace with transparent pricing, prepaid duties, and door-to-door tracking.",
```

`zh-CN.ts` 末尾（同样的 `};` 位置前）追加：

```ts
  "seo.title": "MAP Shop · 青花瓷跨境商城",
  "seo.desc": "MAP Shop 跨境多商家商城 —— 全球好物，青花瓷般典雅呈现。透明报价、预付税费、门到门实时追踪。",
```

- [ ] **Step 4: 类型检查**

Run: `cd webfront && npx tsc -p apps/shopfront/tsconfig.json --noEmit`
Expected: 无错误

- [ ] **Step 5: 提交**

```bash
git add webfront/apps/shopfront/src/i18n/
git commit -m "feat(shopfront): 新增 ms/he 语种、修复 EN 字典中文残留、新增 seo.title/desc 键"
```

---

## Task 5: SEO locale/title/desc 跟随语言

**Files:**
- Modify: `webfront/apps/shopfront/src/seo/useSeo.ts`

- [ ] **Step 1: useSeo 接入 i18n**

修改 `webfront/apps/shopfront/src/seo/useSeo.ts`：

1. 文件顶部 import 追加：

```ts
import { useI18n } from "@/i18n";
```

2. `useSeo` 函数体开头（`const jsonLdKey = ...` 之前）追加：

```ts
  const { lang, t } = useI18n();
```

3. 第 32-35 行改为：

```ts
    const title = props.title ? `${props.title} · ${SITE.name}` : t("seo.title");
    const pageUrl = `${SITE.url}${SITE.basePath}${pathname}`;
    const canonical = props.canonical ?? pageUrl;
    const desc = props.description ?? t("seo.desc");
```

4. 第 51 行改为：

```ts
    setMeta({ property: "og:locale", content: lang.replace("-", "_") });
```

5. useEffect 依赖数组末尾追加 `lang`。

- [ ] **Step 2: 类型检查与构建**

Run: `cd webfront && npx tsc -p apps/shopfront/tsconfig.json --noEmit`
Expected: 无错误

- [ ] **Step 3: 提交**

```bash
git add webfront/apps/shopfront/src/seo/useSeo.ts
git commit -m "feat(shopfront): SEO title/desc/og:locale 跟随 UI 语言"
```

---

## Task 6: ERP 刊登语种清单统一

**Files:**
- Modify: `webfront/apps/erp/src/pages/ListingPage.tsx:7-15`

- [ ] **Step 1: 替换 LANGS 为规范 22 语**

将 `ListingPage.tsx` 第 7-15 行的 `LANGS` 数组整体替换为（与 shopfront LANGS 完全一致）：

```ts
const LANGS: Array<[string, string]> = [
  ["en", "English"], ["zh-CN", "简体中文"], ["zh-TW", "繁體中文"],
  ["ja", "日本語"], ["ko", "한국어"], ["de", "Deutsch"], ["fr", "Français"],
  ["es", "Español"], ["pt", "Português"], ["it", "Italiano"],
  ["nl", "Nederlands"], ["ru", "Русский"], ["pl", "Polski"],
  ["sv", "Svenska"], ["tr", "Türkçe"], ["ar", "العربية"], ["th", "ไทย"],
  ["vi", "Tiếng Việt"], ["id", "Bahasa Indonesia"], ["hi", "हिन्दी"],
  ["ms", "Bahasa Melayu"], ["he", "עברית"],
];
```

- [ ] **Step 2: 类型检查**

Run: `cd webfront && npx tsc -p apps/erp/tsconfig.json --noEmit`
Expected: 无错误

- [ ] **Step 3: 提交**

```bash
git add webfront/apps/erp/src/pages/ListingPage.tsx
git commit -m "feat(erp): 刊登语种清单与 shopfront 规范 22 语对齐（pt-BR→pt，补 sv/hi/ms/he）"
```

---

## Task 7: shop_erp 上架校验

**Files:**
- Modify: `services/shop_erp/api.py`（`ProductCreate` 约 959 行、`create_product` 约 977 行、`batch_products` 约 1150 行）
- Test: `backend/tests/test_erp_api.py`

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_erp_api.py` 末尾追加：

```python
async def test_erp_product_listing_validation(client):
    """上架商品必须售价>0 且有分类；草稿（active=False）不受限。"""
    reg, h = await _register(client, "erp4@x.com", "erp4")
    # 0 元上架 → 422
    r = await client.post("/v1/erp/products", headers=h,
                          json={"name": "零元商品", "price_cents": 0})
    assert r.status_code == 422
    # 无分类上架 → 422
    r = await client.post("/v1/erp/products", headers=h,
                          json={"name": "无分类商品", "price_cents": 100})
    assert r.status_code == 422
    # 草稿不受上架校验限制
    r = await client.post("/v1/erp/products", headers=h,
                          json={"name": "草稿商品", "price_cents": 0,
                                "active": False})
    assert r.status_code == 200
    # 完整上架成功
    r = await client.post("/v1/erp/products", headers=h,
                          json={"name": "正式商品", "price_cents": 100,
                                "category_id": "c1"})
    assert r.status_code == 200
    # 批量上架：缺售价/分类的商品被拒绝
    async with db_mod.SessionLocal() as s:
        bad = Product(tenant_id=reg["tenant_id"], name="残缺商品",
                      price_cents=0, active=False)
        s.add(bad)
        await s.commit()
        bad_id = bad.id
    r = await client.post("/v1/erp/products/batch", headers=h,
                          json={"action": "activate", "ids": [bad_id]})
    assert r.status_code == 422
```

（注意：`db_mod` 已在 `test_erp_products_and_extra` 中 `from app.infra import db as db_mod` 局部导入，此处需在函数开头同样导入：`from app.infra import db as db_mod`。若文件中已有该导入则在测试函数内补。）

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest backend/tests/test_erp_api.py::test_erp_product_listing_validation -v`
Expected: FAIL（创建 0 元商品返回 200）

- [ ] **Step 3: ProductCreate 增加 active 字段 + 校验 helper**

`ProductCreate`（api.py:959-975）增加字段：

```python
    active: bool = True            # False 为草稿（不校验上架条件）
```

在 `create_product` 之前追加：

```python
def _validate_listing_ready(*, name: str, price_cents: int,
                            category_id: str, active: bool) -> None:
    """上架前置校验：售价与分类为硬性条件；草稿不校验。"""
    if not active:
        return
    if price_cents <= 0:
        raise HTTPException(422, "上架商品必须填写售价（大于 0）")
    if not (category_id or "").strip():
        raise HTTPException(422, "上架商品必须选择分类")
```

- [ ] **Step 4: create_product 接入**

`create_product`（api.py:977-997）改为：

```python
@router.post("/products")
async def create_product(body: ProductCreate,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db)):
    """新建商品：active=True 需通过上架校验（售价>0 且有分类），
    否则 422；active=False 存为草稿。同时写入 ERP 扩展属性。"""
    tid = auth.tenant_id
    await _require_supplier(db, tid, body.supplier_id)
    _validate_listing_ready(name=body.name, price_cents=body.price_cents,
                            category_id=body.category_id, active=body.active)
    p = Product(tenant_id=tid, name=body.name, description=body.description,
                names=body.names, descriptions=body.descriptions,
                price_cents=body.price_cents, currency=body.currency,
                stock=body.stock, safety_stock=body.safety_stock,
                weight_g=body.weight_g, category_id=body.category_id,
                option_names=body.option_names, active=body.active)
    db.add(p)
    await db.flush()
    e = await _ensure_extra(db, tid, p.id)
    e.barcode = body.barcode
    e.purchase_price_cents = body.purchase_price_cents
    e.supplier_id = body.supplier_id
    await db.commit()
    return {"ok": True, "id": p.id}
```

- [ ] **Step 5: batch activate 接入**

`batch_products`（api.py:1163-1166）中 activate 分支改为：

```python
        if body.action == "activate":
            _validate_listing_ready(name=p.name, price_cents=p.price_cents,
                                    category_id=p.category_id,
                                    active=True)
            p.active = True
```

- [ ] **Step 6: 运行测试确认通过**

Run: `python -m pytest backend/tests/test_erp_api.py -v`
Expected: PASS（新增 1 个 + 存量全过）

- [ ] **Step 7: 提交**

```bash
git add services/shop_erp/api.py backend/tests/test_erp_api.py
git commit -m "feat(erp): 上架校验——售价>0 且分类必填，支持草稿（active=False）"
```

---

## Task 7b: ERP 创建表单草稿/上架选项 + 校验提示

**Files:**
- Modify: `webfront/apps/erp/src/pages/ProductsPage.tsx`（创建弹窗 342-374 行）

- [ ] **Step 1: 创建表单增加"直接上架/保存草稿"选项**

`webfront/apps/erp/src/pages/ProductsPage.tsx` 四处修改：

1. 第 7 行 `NewProduct` 接口与第 9 行 `emptyNew` 增加 `active` 字段：

```ts
interface NewProduct { name: string; price_cents: string; currency: string; category_id: string; option_names: string; stock: string; safety_stock: string; purchase_price_cents: string; barcode: string; description: string; active: boolean }
const emptyNew: NewProduct = { name: "", price_cents: "0", currency: "USD", category_id: "", option_names: "", stock: "0", safety_stock: "5", purchase_price_cents: "0", barcode: "", description: "", active: true };
```

2. 第 117-124 行 `create` mutation 的请求体追加 `active: newForm.active`：

```ts
    mutationFn: () => erpApi(api).createProduct({
      name: newForm.name, price_cents: Number(newForm.price_cents),
      currency: newForm.currency, category_id: newForm.category_id,
      option_names: newForm.option_names.split(/[,，]/).map((s) => s.trim()).filter(Boolean),
      stock: Number(newForm.stock), safety_stock: Number(newForm.safety_stock),
      purchase_price_cents: Number(newForm.purchase_price_cents),
      barcode: newForm.barcode, description: newForm.description,
      active: newForm.active,
    }),
```

3. 创建弹窗内"商品描述"字段（第 367-368 行）之后追加上架方式选择与校验提示：

```tsx
          <div className="col-span-2 flex items-center gap-3 text-xs text-dim">
            <label className="flex items-center gap-1.5">
              <input type="radio" checked={newForm.active}
                onChange={() => setNewForm({ ...newForm, active: true })} />
              直接上架（需售价 > 0 且有分类）
            </label>
            <label className="flex items-center gap-1.5">
              <input type="radio" checked={!newForm.active}
                onChange={() => setNewForm({ ...newForm, active: false })} />
              保存草稿（不校验上架条件）
            </label>
          </div>
          {newForm.active && (!Number(newForm.price_cents) || !newForm.category_id) && (
            <p className="col-span-2 text-xs text-err">直接上架要求售价大于 0 且已选择分类</p>
          )}
```

- [ ] **Step 2: 类型检查**

Run: `cd webfront && npx tsc -p apps/erp/tsconfig.json --noEmit`
Expected: 无错误

- [ ] **Step 3: 提交**

```bash
git add webfront/apps/erp/src/pages/ProductsPage.tsx
git commit -m "feat(erp): 商品创建表单支持草稿/直接上架选择与校验提示"
```

---

## Task 8: 平台商品上架校验

**Files:**
- Modify: `backend/app/api/routes_platform.py`（`_validate_product_compliance` 约 584 行）
- Test: `backend/tests/test_platform_listing_validation.py`（新建）

- [ ] **Step 1: 写失败测试**

新建 `backend/tests/test_platform_listing_validation.py`：

```python
"""平台商品上架校验测试。"""
import pytest

from sqlalchemy import select

from app.domain.models import User


async def _padm_headers(client, db_session):
    """注册用户 → 标记平台管理员 → 登录取 token（沿用 test_platform_admin_auth 模式）。"""
    cred = {"email": "plat-listing@x.com", "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register", json={**cred, "tenant_name": "plat-listing"})
    user = await db_session.scalar(select(User).where(User.email == cred["email"]))
    user.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def test_platform_product_listing_validation(client, db_session):
    h = await _padm_headers(client, db_session)
    r = await client.post("/v1/platform/products", headers=h,
                          json={"name": "零元上架", "price_cents": 0,
                                "active": True})
    assert r.status_code == 422
    r = await client.post("/v1/platform/products", headers=h,
                          json={"name": "无分类上架", "price_cents": 100,
                                "active": True})
    assert r.status_code == 422
    r = await client.post("/v1/platform/products", headers=h,
                          json={"name": "合规上架", "price_cents": 100,
                                "category_id": "c1", "active": True})
    assert r.status_code == 200
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest backend/tests/test_platform_listing_validation.py -v`
Expected: FAIL（当前 0 元上架返回 200）

- [ ] **Step 3: _validate_product_compliance 增加上架校验**

`backend/app/api/routes_platform.py` `_validate_product_compliance`（584 行）函数开头追加：

```python
    if req.active:
        if req.price_cents <= 0:
            raise HTTPException(422, "上架商品必须填写售价（大于 0）")
        if not (req.category_id or "").strip():
            raise HTTPException(422, "上架商品必须选择分类")
```

- [ ] **Step 4: 运行测试确认通过**

Run: `python -m pytest backend/tests/test_platform_listing_validation.py -v`
Expected: PASS（3 passed）

- [ ] **Step 5: 回归**

Run: `python -m pytest backend/tests/test_platform_api.py backend/tests/test_platform_admin_auth.py -q`
Expected: PASS

- [ ] **Step 6: 提交**

```bash
git add backend/app/api/routes_platform.py backend/tests/test_platform_listing_validation.py
git commit -m "feat(platform): 平台商品上架校验——售价>0 且分类必填"
```

---

## Task 9: 商品域事件 + 缓存失效

**Files:**
- Modify: `services/shop_erp/api.py`（import 区约 69 行、`create_product`、`update_product`、`batch_products`、`import_products`、`_create_listing_task`）
- Test: `backend/tests/test_erp_api.py`

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_erp_api.py` 末尾追加：

```python
async def test_erp_product_events_and_cache_invalidation(client):
    """商品写路径落 outbox 事件并定向失效前台缓存。"""
    from app.domain.erp_models import ErpOutboxEvent
    from app.infra import simple_cache
    from sqlalchemy import select

    reg, h = await _register(client, "erp5@x.com", "erp5")
    tid = reg["tenant_id"]
    # 预置一条假缓存，验证创建后被清掉
    await simple_cache.set(f"cat:list:{tid}:x", {"n": 1})
    await simple_cache.set("cat:tree:any", {"n": 1})

    r = await client.post("/v1/erp/products", headers=h,
                          json={"name": "事件商品", "price_cents": 100,
                                "category_id": "c1"})
    assert r.status_code == 200
    pid = r.json()["id"]

    async with db_mod.SessionLocal() as s:
        ev = await s.scalar(select(ErpOutboxEvent).where(
            ErpOutboxEvent.tenant_id == tid,
            ErpOutboxEvent.event_type == "product.created"))
        assert ev is not None
        assert ev.payload.get("product_id") == pid

    assert await simple_cache.get(f"cat:list:{tid}:x") is None
    assert await simple_cache.get("cat:tree:any") is None

    # 更新触发 product.updated
    r = await client.put(f"/v1/erp/products/{pid}", headers=h,
                         json={"price_cents": 200})
    assert r.status_code == 200
    async with db_mod.SessionLocal() as s:
        ev = await s.scalar(select(ErpOutboxEvent).where(
            ErpOutboxEvent.tenant_id == tid,
            ErpOutboxEvent.event_type == "product.updated"))
        assert ev is not None
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python -m pytest backend/tests/test_erp_api.py::test_erp_product_events_and_cache_invalidation -v`
Expected: FAIL（无 product.created 事件）

- [ ] **Step 3: import invalidate_prefix**

`services/shop_erp/api.py` import 区（`from app.infra.object_storage import object_storage` 之后）追加：

```python
from app.infra.simple_cache import invalidate_prefix
```

- [ ] **Step 4: create_product 发事件 + 失效**

`create_product` 的提交段（Task 7 已改为）：

```python
    e.barcode = body.barcode
    e.purchase_price_cents = body.purchase_price_cents
    e.supplier_id = body.supplier_id
    await enqueue_event(db, tenant_id=tid, event_type="product.created",
                        idempotency_key=f"product:{p.id}:created",
                        aggregate_type="product", aggregate_id=p.id,
                        payload={"product_id": p.id, "active": p.active})
    await db.commit()
    await invalidate_prefix(f"cat:list:{tid}:")
    await invalidate_prefix("cat:tree:")
    return {"ok": True, "id": p.id}
```

- [ ] **Step 5: update_product 发事件 + 失效**

`update_product`（api.py:1128-1139）改为：

```python
@router.put("/products/{product_id}")
async def update_product(product_id: str, body: ProductUpdate,
                         auth: AuthContext = Depends(_erp_operator),
                         db=Depends(get_db)):
    """编辑商品基本信息（部分字段更新）；写路径发事件并失效前台缓存。"""
    tid = auth.tenant_id
    p = await _product_or_404(db, tid, product_id)
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(p, field, value)
    p.updated_at = _now()
    await enqueue_event(db, tenant_id=tid, event_type="product.updated",
                        idempotency_key=f"product:{product_id}:updated",
                        aggregate_type="product", aggregate_id=product_id,
                        payload={"product_id": product_id,
                                 "active": p.active})
    await db.commit()
    await invalidate_prefix(f"cat:list:{tid}:")
    await invalidate_prefix("cat:tree:")
    return {"ok": True}
```

- [ ] **Step 6: batch_products 发事件 + 失效**

`batch_products` 提交段（api.py:1191-1192）改为：

```python
    await enqueue_event(db, tenant_id=tid, event_type="product.batch",
                        idempotency_key=f"product-batch:{tid}:{_now().timestamp()}",
                        aggregate_type="product",
                        payload={"action": body.action, "ids": body.ids,
                                 "updated": updated})
    await db.commit()
    await invalidate_prefix(f"cat:list:{tid}:")
    await invalidate_prefix("cat:tree:")
    return {"ok": True, "updated": updated, "action": body.action}
```

- [ ] **Step 7: import_products 发事件 + 失效**

`import_products` 提交段（api.py:1319-1320）改为：

```python
    await enqueue_event(db, tenant_id=tid, event_type="product.imported",
                        idempotency_key=f"product-import:{tid}:{_now().timestamp()}",
                        aggregate_type="product",
                        payload={"created": created, "updated": updated,
                                 "skipped": skipped})
    await db.commit()
    await invalidate_prefix(f"cat:list:{tid}:")
    await invalidate_prefix("cat:tree:")
    return {"ok": True, "created": created, "updated": updated, "skipped": skipped}
```

- [ ] **Step 8: shop_erp 站点 i18n 语种码 zh-Hant → zh-TW（spec 1.2）**

`services/shop_erp/api.py` 第 4738-4739 行改为：

```python
_WEBSITE_LOCALES = ["en", "zh-TW", "ko", "ja", "vi", "ar"]
_WEBSITE_LOCALE_NAMES = {"en": "英语", "zh-TW": "繁体中文", "ko": "韩语",
```

（`backend/app/domain/erp_models.py:782` 的注释 `# en/zh-Hant/ko/ja/vi/ar` 同步改为 `# en/zh-TW/ko/ja/vi/ar`；存量 `zh-Hant` 数据由 Task 2 的 `normalize_locale` 别名在读取侧兼容，无需数据迁移。）

- [ ] **Step 9: _create_listing_task 发布/下架后失效**

`_create_listing_task` 成功路径（api.py:3518 `await db.commit()` 之后）追加：

```python
        await invalidate_prefix(f"cat:list:{tid}:")
        await invalidate_prefix("cat:tree:")
```

- [ ] **Step 10: 运行测试确认通过**

Run: `python -m pytest backend/tests/test_erp_api.py -v`
Expected: PASS（新增 1 个 + 存量全过）

- [ ] **Step 11: 提交**

```bash
git add services/shop_erp/api.py backend/tests/test_erp_api.py
git commit -m "feat(erp): 商品写路径发 product.* 域事件 + 定向失效前台目录缓存"
```

---

## Task 10: console 门禁修复

**Files:**
- Modify: `webfront/apps/console/src/App.tsx`

- [ ] **Step 1: 门禁改为平台管理员**

`App.tsx` 第 39 行 `const { session, isAdmin } = useAuth();` 改为：

```tsx
  const { session, isPlatformAdmin } = useAuth();
```

第 50-52 行改为：

```tsx
  if (!isPlatformAdmin) {
    return <NoAdminNotice />;
  }
```

`NoAdminNotice` 文案（第 27-30 行）改为：

```tsx
      <h1 className="text-2xl font-semibold">无平台管理员权限</h1>
      <p className="max-w-md text-sm text-dim">
        当前账号不是平台管理员（JWT 缺少 padm 声明），无法进入平台管理后台。
        请联系平台所有者将账号设为平台管理员。
      </p>
```

- [ ] **Step 2: 类型检查**

Run: `cd webfront && npx tsc -p apps/console/tsconfig.json --noEmit`
Expected: 无错误

- [ ] **Step 3: 提交**

```bash
git add webfront/apps/console/src/App.tsx
git commit -m "fix(console): 管理端门禁对齐后端 padm（isPlatformAdmin），杜绝租户管理员 403 误入"
```

---

## Task 11: adminApi 平台商城 client 方法 + 类型

**Files:**
- Modify: `webfront/packages/shared/src/types.ts`
- Modify: `webfront/packages/shared/src/api/endpoints.ts`

- [ ] **Step 1: types.ts 追加平台商城类型**

在 `AdminShopSettlement` 接口之后追加：

```ts
export interface AdminProduct {
  id: string;
  name: string;
  description: string;
  image_url: string;
  price_cents: number;
  currency: string;
  stock: number;
  safety_stock: number;
  weight_g: number;
  option_names: string[];
  category_id: string;
  zone_id: string | null;
  active: boolean;
  compliance_required: boolean;
  battery: boolean;
  certifications: unknown[];
  payment_provider: string;
  waffo_product_id: string;
  names: Record<string, string>;
  descriptions: Record<string, string>;
  compare_at_price_cents: number;
  tags: string[];
  created_at: string;
}
export interface AdminCategory {
  id: string;
  slug: string;
  name: string;
  description: string;
  parent_id: string;
  sort_order: number;
  active: boolean;
}
export interface AdminOrderItem { product_name: string; qty: number; unit_price_cents: number }
export interface AdminOrder {
  id: string;
  order_no: string;
  status: string;
  is_test: boolean;
  subtotal_cents: number;
  shipping_fee_cents: number;
  discount_cents: number;
  coupon_code: string;
  total_cents: number;
  currency: string;
  buyer_email: string;
  is_guest: boolean;
  address: Record<string, string>;
  items: AdminOrderItem[];
  shipment: { id: string; carrier: string; tracking_no: string; status: string } | null;
  paid_at: string | null;
  created_at: string;
}
export interface AdminCoupon {
  id: string;
  code: string;
  kind: "percent" | "fixed";
  value: number;
  min_subtotal_cents: number;
  max_uses: number;
  used_count: number;
  expires_at: string | null;
  active: boolean;
}
export interface AdminBlogPost {
  id: string;
  slug: string;
  title: string;
  excerpt: string;
  body: string;
  cover_url: string;
  author: string;
  tag: string;
  status: string;
  titles: Record<string, string>;
  excerpts: Record<string, string>;
  bodies: Record<string, string>;
  published_at: string | null;
  created_at: string;
  updated_at: string;
}
```

- [ ] **Step 2: endpoints.ts 追加平台商城方法**

`adminApi` 的 `shopSettlement` 之后（第 223 行后、`};` 前）追加：

```ts
    // 平台商城运营（/v1/platform/*，padm）
    platformProducts: () =>
      api.get<{ products: AdminProduct[]; low_stock_threshold: number }>("/v1/platform/products"),
    createPlatformProduct: (body: Partial<AdminProduct>) =>
      api.post<AdminProduct>("/v1/platform/products", body),
    updatePlatformProduct: (id: string, body: Partial<AdminProduct>) =>
      api.put<AdminProduct>(`/v1/platform/products/${id}`, body),
    deletePlatformProduct: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/platform/products/${id}`),
    platformCategories: () =>
      api.get<{ categories: AdminCategory[] }>("/v1/platform/categories"),
    createPlatformCategory: (body: Partial<AdminCategory>) =>
      api.post<{ ok: boolean }>("/v1/platform/categories", body),
    updatePlatformCategory: (id: string, body: Partial<AdminCategory>) =>
      api.put<{ ok: boolean }>(`/v1/platform/categories/${id}`, body),
    deletePlatformCategory: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/platform/categories/${id}`),
    platformOrders: (params?: { status?: string; q?: string }) =>
      api.get<{ orders: AdminOrder[] }>("/v1/platform/orders", params),
    platformCoupons: () =>
      api.get<{ coupons: AdminCoupon[] }>("/v1/platform/coupons"),
    createPlatformCoupon: (body: Partial<AdminCoupon>) =>
      api.post<AdminCoupon>("/v1/platform/coupons", body),
    updatePlatformCoupon: (id: string, body: Partial<AdminCoupon>) =>
      api.put<AdminCoupon>(`/v1/platform/coupons/${id}`, body),
    deletePlatformCoupon: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/platform/coupons/${id}`),
    platformBlogPosts: () =>
      api.get<{ posts: AdminBlogPost[] }>("/v1/platform/shop/blog"),
    createPlatformBlogPost: (body: Partial<AdminBlogPost>) =>
      api.post<{ ok: boolean; id: string }>("/v1/platform/shop/blog", body),
    updatePlatformBlogPost: (id: string, body: Partial<AdminBlogPost>) =>
      api.put<{ ok: boolean }>(`/v1/platform/shop/blog/${id}`, body),
    deletePlatformBlogPost: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/platform/shop/blog/${id}`),
```

同时把 import 区（第 2-33 行）追加类型引用：`AdminProduct, AdminCategory, AdminOrder, AdminCoupon, AdminBlogPost`。

- [ ] **Step 3: 类型检查**

Run: `cd webfront && npx tsc -p packages/shared/tsconfig.json --noEmit`
Expected: 无错误（若 packages/shared 无独立 tsconfig，则跑 `npx tsc -p apps/console/tsconfig.json --noEmit`）

- [ ] **Step 4: 提交**

```bash
git add webfront/packages/shared/src/types.ts webfront/packages/shared/src/api/endpoints.ts
git commit -m "feat(console): adminApi 补全平台商城 client（商品/分类/订单/优惠券/博客）"
```

---

## Task 12: console 商城运营页面

**Files:**
- Create: `webfront/apps/console/src/pages/CommerceProductsPage.tsx`
- Create: `webfront/apps/console/src/pages/CommerceCategoriesPage.tsx`
- Create: `webfront/apps/console/src/pages/CommerceOrdersPage.tsx`
- Create: `webfront/apps/console/src/pages/CommerceCouponsPage.tsx`
- Create: `webfront/apps/console/src/pages/CommerceBlogPage.tsx`
- Modify: `webfront/apps/console/src/components/Layout.tsx`（导航）
- Modify: `webfront/apps/console/src/App.tsx`（路由）

- [ ] **Step 1: CommerceProductsPage（商品列表 + 创建/编辑抽屉 + 多语言）**

```tsx
// 平台自营店商品管理：列表 / 创建 / 编辑（含多语言）/ 上下架 / 删除
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, EmptyState, Spinner, useAuth, type AdminCategory, type AdminProduct } from "@map/shared";

const LANGS = ["en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it", "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he"];

interface FormState {
  name: string; description: string; image_url: string; price_cents: string;
  currency: string; stock: string; safety_stock: string; weight_g: string;
  category_id: string; active: boolean; names: Record<string, string>;
  descriptions: Record<string, string>;
}

const emptyForm: FormState = {
  name: "", description: "", image_url: "", price_cents: "", currency: "USD",
  stock: "0", safety_stock: "5", weight_g: "0", category_id: "", active: true,
  names: {}, descriptions: {},
};

export function CommerceProductsPage() {
  const { admin } = useAuth();
  const qc = useQueryClient();
  const [keyword, setKeyword] = useState("");
  const [err, setErr] = useState("");
  const [editing, setEditing] = useState<AdminProduct | null>(null);
  const [form, setForm] = useState<FormState>(emptyForm);
  const [newOpen, setNewOpen] = useState(false);

  const productsQ = useQuery({
    queryKey: ["admin-products", keyword],
    queryFn: () => admin.platformProducts(),
  });
  const catsQ = useQuery({
    queryKey: ["admin-categories"],
    queryFn: () => admin.platformCategories(),
  });
  const cats = catsQ.data?.categories ?? [];
  const products = (productsQ.data?.products ?? []).filter((p) =>
    !keyword || p.name.toLowerCase().includes(keyword.toLowerCase()));

  const invalidate = () => qc.invalidateQueries({ queryKey: ["admin-products"] });
  const onErr = (e: unknown) => setErr(e instanceof ApiClientError ? e.message : "操作失败");

  const save = useMutation({
    mutationFn: () => {
      const body = {
        name: form.name, description: form.description, image_url: form.image_url,
        price_cents: Number(form.price_cents), currency: form.currency,
        stock: Number(form.stock), safety_stock: Number(form.safety_stock),
        weight_g: Number(form.weight_g), category_id: form.category_id,
        active: form.active,
        names: Object.fromEntries(Object.entries(form.names).filter(([, v]) => v)),
        descriptions: Object.fromEntries(Object.entries(form.descriptions).filter(([, v]) => v)),
      };
      return editing
        ? admin.updatePlatformProduct(editing.id, body)
        : admin.createPlatformProduct(body);
    },
    onSuccess: () => { setErr(""); setNewOpen(false); setEditing(null); invalidate(); },
    onError: onErr,
  });
  const toggleActive = useMutation({
    mutationFn: (p: AdminProduct) => admin.updatePlatformProduct(p.id, { active: !p.active }),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: onErr,
  });
  const del = useMutation({
    mutationFn: (p: AdminProduct) => admin.deletePlatformProduct(p.id),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: onErr,
  });

  const openEdit = (p: AdminProduct) => {
    setEditing(p);
    setForm({
      name: p.name, description: p.description, image_url: p.image_url,
      price_cents: String(p.price_cents), currency: p.currency,
      stock: String(p.stock), safety_stock: String(p.safety_stock),
      weight_g: String(p.weight_g), category_id: p.category_id, active: p.active,
      names: { ...(p.names ?? {}) }, descriptions: { ...(p.descriptions ?? {}) },
    });
    setNewOpen(true);
  };
  const openNew = () => {
    setEditing(null);
    setForm(emptyForm);
    setNewOpen(true);
  };
  const setLang = (lang: string, field: "names" | "descriptions", value: string) =>
    setForm((f) => ({ ...f, [field]: { ...f[field], [lang]: value } }));

  const inputCls = "w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent";

  return (
    <div className="mx-auto max-w-6xl overflow-y-auto p-6">
      <div className="mb-4 flex items-center justify-between">
        <div>
          <h2 className="mb-1 text-lg font-semibold">平台商品</h2>
          <p className="text-sm text-dim">平台自营店商品 · 上架 / 多语言 / 编辑</p>
        </div>
        <Button onClick={openNew}>新建商品</Button>
      </div>
      {err && <p className="mb-3 text-sm text-err">{err}</p>}
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <input className={`${inputCls} min-w-[220px]`} placeholder="按名称搜索"
          value={keyword} onChange={(e) => setKeyword(e.target.value)} />
      </div>

      {productsQ.isLoading ? (
        <div className="flex justify-center py-10"><Spinner /></div>
      ) : products.length === 0 ? (
        <EmptyState title="暂无商品" hint="点击右上角「新建商品」开始铺货" />
      ) : (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className="px-4 py-3 text-left">商品</th>
                <th className="px-4 py-3 text-left">售价</th>
                <th className="px-4 py-3 text-left">库存</th>
                <th className="px-4 py-3 text-left">分类</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-left">操作</th>
              </tr>
            </thead>
            <tbody>
              {products.map((p) => {
                const cat = cats.find((c) => c.id === p.category_id);
                return (
                  <tr key={p.id} className="border-t border-border/60">
                    <td className="px-4 py-3">
                      <div className="flex items-center gap-2">
                        {p.image_url
                          ? <img src={p.image_url} alt="" className="h-8 w-8 rounded object-cover" />
                          : <span className="flex h-8 w-8 items-center justify-center rounded bg-surface text-dim">📦</span>}
                        <span className="font-medium">{p.name}</span>
                      </div>
                    </td>
                    <td className="px-4 py-3">{p.price_cents ? `$${(p.price_cents / 100).toFixed(2)}` : "—"}</td>
                    <td className="px-4 py-3">{p.stock}</td>
                    <td className="px-4 py-3 text-dim">{cat?.name ?? "未分类"}</td>
                    <td className="px-4 py-3">
                      <button
                        className={`rounded-full px-2 py-0.5 text-xs ${p.active ? "bg-ok/15 text-ok" : "bg-surface text-dim"}`}
                        onClick={() => toggleActive.mutate(p)}>
                        {p.active ? "在售" : "下架"}
                      </button>
                    </td>
                    <td className="px-4 py-3">
                      <span className="flex flex-wrap gap-2">
                        <button className="text-accent hover:underline" onClick={() => openEdit(p)}>编辑</button>
                        <button className="text-err hover:underline"
                          onClick={() => { if (confirm(`删除「${p.name}」？`)) del.mutate(p); }}>删除</button>
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {newOpen && (
        <div className="fixed inset-0 z-30 animate-fade-in bg-black/40" onClick={() => { setNewOpen(false); setEditing(null); }}>
          <div className="absolute inset-y-0 right-0 flex max-h-full w-full animate-slide-in-right flex-col rounded-l-[20px] border border-border/60 bg-white/85 shadow-2xl backdrop-blur-2xl max-w-xl" onClick={(e) => e.stopPropagation()}>
            <header className="flex shrink-0 items-center justify-between px-6 py-4">
              <h3 className="text-sm font-semibold">{editing ? `编辑 · ${editing.name}` : "新建商品"}</h3>
              <button onClick={() => { setNewOpen(false); setEditing(null); }} className="flex h-7 w-7 items-center justify-center rounded-full text-dim hover:bg-surface hover:text-text">✕</button>
            </header>
            <div className="flex-1 overflow-y-auto px-6 pb-6">
              <div className="grid grid-cols-2 gap-3">
                <label className="col-span-2 block text-xs text-dim">商品名 *
                  <input className={inputCls} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
                </label>
                <label className="block text-xs text-dim">售价（分）*
                  <input type="number" className={inputCls} value={form.price_cents}
                    onChange={(e) => setForm({ ...form, price_cents: e.target.value })} />
                </label>
                <label className="block text-xs text-dim">币种
                  <select className={inputCls} value={form.currency}
                    onChange={(e) => setForm({ ...form, currency: e.target.value })}>
                    {["USD", "EUR", "JPY", "GBP", "HKD", "CNY"].map((c) => <option key={c}>{c}</option>)}
                  </select>
                </label>
                <label className="block text-xs text-dim">分类 *
                  <select className={inputCls} value={form.category_id}
                    onChange={(e) => setForm({ ...form, category_id: e.target.value })}>
                    <option value="">未分类</option>
                    {cats.map((c: AdminCategory) => <option key={c.id} value={c.id}>{c.name}</option>)}
                  </select>
                </label>
                <label className="block text-xs text-dim">库存
                  <input type="number" className={inputCls} value={form.stock}
                    onChange={(e) => setForm({ ...form, stock: e.target.value })} />
                </label>
                <label className="block text-xs text-dim">安全库存
                  <input type="number" className={inputCls} value={form.safety_stock}
                    onChange={(e) => setForm({ ...form, safety_stock: e.target.value })} />
                </label>
                <label className="block text-xs text-dim">重量（g）
                  <input type="number" className={inputCls} value={form.weight_g}
                    onChange={(e) => setForm({ ...form, weight_g: e.target.value })} />
                </label>
                <label className="col-span-2 block text-xs text-dim">主图 URL
                  <input className={inputCls} value={form.image_url}
                    onChange={(e) => setForm({ ...form, image_url: e.target.value })} />
                </label>
                <label className="col-span-2 block text-xs text-dim">描述（默认语言）
                  <textarea rows={2} className={inputCls} value={form.description}
                    onChange={(e) => setForm({ ...form, description: e.target.value })} />
                </label>
                <div className="col-span-2 flex items-center gap-2 text-xs text-dim">
                  <input type="checkbox" checked={form.active}
                    onChange={(e) => setForm({ ...form, active: e.target.checked })} />
                  上架（在售）
                </div>
                <div className="col-span-2">
                  <div className="mb-1 text-xs text-dim">多语言（可选，仅填需要覆盖的语种）</div>
                  <details className="rounded-lg border border-border">
                    <summary className="cursor-pointer px-3 py-2 text-xs text-dim">展开 22 语种编辑</summary>
                    <div className="max-h-72 overflow-y-auto p-3">
                      {LANGS.map((l) => (
                        <div key={l} className="mb-2">
                          <div className="mb-0.5 text-[11px] text-dim">{l}</div>
                          <input className={inputCls} placeholder="标题"
                            value={form.names[l] ?? ""} onChange={(e) => setLang(l, "names", e.target.value)} />
                          <textarea rows={1} className={`${inputCls} mt-1`} placeholder="描述"
                            value={form.descriptions[l] ?? ""} onChange={(e) => setLang(l, "descriptions", e.target.value)} />
                        </div>
                      ))}
                    </div>
                  </details>
                </div>
              </div>
              <div className="mt-4 flex justify-end gap-2">
                <Button variant="ghost" onClick={() => { setNewOpen(false); setEditing(null); }}>取消</Button>
                <Button disabled={!form.name.trim() || save.isPending}
                  onClick={() => save.mutate()}>{save.isPending ? "保存中…" : "保存"}</Button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
```

- [ ] **Step 2: CommerceCategoriesPage（分类管理 + 多语言）**

```tsx
// 平台分类管理：两级树 + 多语言名称
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, EmptyState, Spinner, useAuth, type AdminCategory } from "@map/shared";

export function CommerceCategoriesPage() {
  const { admin } = useAuth();
  const qc = useQueryClient();
  const [err, setErr] = useState("");
  const [editing, setEditing] = useState<AdminCategory | null>(null);
  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [parentId, setParentId] = useState("");
  const [names, setNames] = useState<Record<string, string>>({});

  const { data, isLoading } = useQuery({
    queryKey: ["admin-categories"],
    queryFn: () => admin.platformCategories(),
  });
  const cats = data?.categories ?? [];
  const invalidate = () => qc.invalidateQueries({ queryKey: ["admin-categories"] });
  const onErr = (e: unknown) => setErr(e instanceof ApiClientError ? e.message : "操作失败");

  const save = useMutation({
    mutationFn: () => {
      const body = {
        slug: slug.trim() || name.trim().toLowerCase().replace(/\s+/g, "-"),
        name, parent_id: parentId,
        names: Object.fromEntries(Object.entries(names).filter(([, v]) => v)),
        active: true,
      };
      return editing
        ? admin.updatePlatformCategory(editing.id, body)
        : admin.createPlatformCategory(body);
    },
    onSuccess: () => { setErr(""); reset(); invalidate(); },
    onError: onErr,
  });
  const del = useMutation({
    mutationFn: (c: AdminCategory) => admin.deletePlatformCategory(c.id),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: onErr,
  });
  const reset = () => {
    setEditing(null); setName(""); setSlug(""); setParentId(""); setNames({});
  };
  const openEdit = (c: AdminCategory) => {
    setEditing(c); setName(c.name); setSlug(c.slug); setParentId(c.parent_id);
    setNames({ ...(c as any).names ?? {} });
  };

  const inputCls = "w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent";

  return (
    <div className="mx-auto max-w-4xl overflow-y-auto p-6">
      <h2 className="mb-1 text-lg font-semibold">商品分类</h2>
      <p className="mb-4 text-sm text-dim">平台导航分类 · 两级结构 + 多语言名称</p>
      {err && <p className="mb-3 text-sm text-err">{err}</p>}

      <div className="mb-4 flex flex-wrap items-end gap-3 rounded-lg border border-border p-4">
        <label className="block text-xs text-dim">名称 *
          <input className={inputCls} value={name} onChange={(e) => setName(e.target.value)} />
        </label>
        <label className="block text-xs text-dim">Slug（留空自动生成）
          <input className={inputCls} value={slug} onChange={(e) => setSlug(e.target.value)} />
        </label>
        <label className="block text-xs text-dim">父分类（空为一级）
          <select className={inputCls} value={parentId} onChange={(e) => setParentId(e.target.value)}>
            <option value="">（一级）</option>
            {cats.filter((c) => !c.parent_id && c.id !== editing?.id).map((c) => (
              <option key={c.id} value={c.id}>{c.name}</option>
            ))}
          </select>
        </label>
        <Button disabled={!name.trim() || save.isPending} onClick={() => save.mutate()}>
          {editing ? "保存修改" : "新增分类"}
        </Button>
        {editing && <Button variant="ghost" onClick={reset}>取消编辑</Button>}
      </div>

      <details className="mb-4 rounded-lg border border-border px-3 py-2">
        <summary className="cursor-pointer text-xs text-dim">多语言名称（22 语，仅填需要覆盖的）</summary>
        <div className="mt-2 grid max-h-64 grid-cols-2 gap-2 overflow-y-auto">
          {["en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it", "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he"].map((l) => (
            <label key={l} className="block text-[11px] text-dim">{l}
              <input className={inputCls} value={names[l] ?? ""}
                onChange={(e) => setNames({ ...names, [l]: e.target.value })} />
            </label>
          ))}
        </div>
      </details>

      {isLoading ? (
        <div className="flex justify-center py-10"><Spinner /></div>
      ) : cats.length === 0 ? (
        <EmptyState title="暂无分类" hint="先创建一级分类，再添加子分类" />
      ) : (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className="px-4 py-3 text-left">名称</th>
                <th className="px-4 py-3 text-left">Slug</th>
                <th className="px-4 py-3 text-left">层级</th>
                <th className="px-4 py-3 text-left">操作</th>
              </tr>
            </thead>
            <tbody>
              {cats.filter((c) => !c.parent_id).map((c) => (
                <CategoryRow key={c.id} cat={c} childrenCats={cats} onEdit={openEdit} onDelete={del} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function CategoryRow({ cat, childrenCats, onEdit, onDelete }: {
  cat: AdminCategory;
  childrenCats: AdminCategory[];
  onEdit: (c: AdminCategory) => void;
  onDelete: { mutate: (c: AdminCategory) => void };
}) {
  const kids = childrenCats.filter((c) => c.parent_id === cat.id);
  return (
    <>
      <tr className="border-t border-border/60">
        <td className="px-4 py-3 font-medium">{cat.name}</td>
        <td className="px-4 py-3 font-mono text-xs text-dim">/{cat.slug}</td>
        <td className="px-4 py-3 text-dim">一级</td>
        <td className="px-4 py-3">
          <span className="flex gap-2">
            <button className="text-accent hover:underline" onClick={() => onEdit(cat)}>编辑</button>
            <button className="text-err hover:underline"
              onClick={() => { if (confirm(`删除分类「${cat.name}」？`)) onDelete.mutate(cat); }}>删除</button>
          </span>
        </td>
      </tr>
      {kids.map((k) => (
        <tr key={k.id} className="border-t border-border/60">
          <td className="px-4 py-3 pl-8 text-dim">└ {k.name}</td>
          <td className="px-4 py-3 font-mono text-xs text-dim">/{k.slug}</td>
          <td className="px-4 py-3 text-dim">二级</td>
          <td className="px-4 py-3">
            <span className="flex gap-2">
              <button className="text-accent hover:underline" onClick={() => onEdit(k)}>编辑</button>
              <button className="text-err hover:underline"
                onClick={() => { if (confirm(`删除分类「${k.name}」？`)) onDelete.mutate(k); }}>删除</button>
            </span>
          </td>
        </tr>
      ))}
    </>
  );
}
```

- [ ] **Step 3: CommerceOrdersPage（订单列表）**

```tsx
// 平台全渠道订单列表
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { EmptyState, Spinner, useAuth, type AdminOrder } from "@map/shared";

const STATUS: Record<string, { l: string; cls: string }> = {
  pending: { l: "待支付", cls: "bg-yellow-500/15 text-yellow-500" },
  paid: { l: "已支付", cls: "bg-accent/15 text-accent" },
  fulfilled: { l: "已发货", cls: "bg-ok/15 text-ok" },
  completed: { l: "已完成", cls: "bg-ok/15 text-ok" },
  cancelled: { l: "已取消", cls: "bg-err/15 text-err" },
  refunded: { l: "已退款", cls: "bg-err/15 text-err" },
};

export function CommerceOrdersPage() {
  const { admin } = useAuth();
  const [status, setStatus] = useState("");
  const [q, setQ] = useState("");
  const { data, isLoading } = useQuery({
    queryKey: ["admin-orders", status, q],
    queryFn: () => admin.platformOrders({ status: status || undefined, q: q || undefined }),
  });
  const orders = data?.orders ?? [];

  return (
    <div className="mx-auto max-w-6xl overflow-y-auto p-6">
      <h2 className="mb-1 text-lg font-semibold">商城订单</h2>
      <p className="mb-4 text-sm text-dim">全平台订单（/v1/platform/orders）</p>
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <select
          className="rounded-md border border-border bg-panel px-2 py-1.5 text-sm outline-none focus:border-accent"
          value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">全部状态</option>
          {Object.entries(STATUS).map(([k, v]) => <option key={k} value={k}>{v.l}</option>)}
        </select>
        <input
          className="min-w-[220px] rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent"
          placeholder="订单号 / 买家邮箱" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      {isLoading ? (
        <div className="flex justify-center py-10"><Spinner /></div>
      ) : orders.length === 0 ? (
        <EmptyState title="暂无订单" hint="买家下单后会出现在这里" />
      ) : (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className="px-4 py-3 text-left">订单号</th>
                <th className="px-4 py-3 text-left">买家</th>
                <th className="px-4 py-3 text-left">金额</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-left">时间</th>
              </tr>
            </thead>
            <tbody>
              {orders.map((o: AdminOrder) => {
                const st = STATUS[o.status] ?? { l: o.status, cls: "bg-surface text-dim" };
                return (
                  <tr key={o.id} className="border-t border-border/60">
                    <td className="px-4 py-3 font-mono text-xs">{o.order_no}</td>
                    <td className="px-4 py-3">{o.buyer_email || "访客"}</td>
                    <td className="px-4 py-3">${(o.total_cents / 100).toFixed(2)}</td>
                    <td className="px-4 py-3">
                      <span className={`rounded-full px-2 py-0.5 text-xs ${st.cls}`}>{st.l}</span>
                    </td>
                    <td className="px-4 py-3 text-xs text-dim">{new Date(o.created_at).toLocaleString()}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
```

- [ ] **Step 4: CommerceCouponsPage（优惠券管理）**

```tsx
// 平台优惠券管理
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, EmptyState, Spinner, useAuth, type AdminCoupon } from "@map/shared";

export function CommerceCouponsPage() {
  const { admin } = useAuth();
  const qc = useQueryClient();
  const [err, setErr] = useState("");
  const [form, setForm] = useState({ code: "", kind: "percent" as "percent" | "fixed", value: "10", min_subtotal_cents: "0", max_uses: "0", active: true });

  const { data, isLoading } = useQuery({
    queryKey: ["admin-coupons"],
    queryFn: () => admin.platformCoupons(),
  });
  const coupons = data?.coupons ?? [];
  const invalidate = () => qc.invalidateQueries({ queryKey: ["admin-coupons"] });
  const onErr = (e: unknown) => setErr(e instanceof ApiClientError ? e.message : "操作失败");

  const save = useMutation({
    mutationFn: () => admin.createPlatformCoupon({
      code: form.code, kind: form.kind, value: Number(form.value),
      min_subtotal_cents: Number(form.min_subtotal_cents),
      max_uses: Number(form.max_uses), active: form.active,
    }),
    onSuccess: () => { setErr(""); setForm({ code: "", kind: "percent", value: "10", min_subtotal_cents: "0", max_uses: "0", active: true }); invalidate(); },
    onError: onErr,
  });
  const toggle = useMutation({
    mutationFn: (c: AdminCoupon) => admin.updatePlatformCoupon(c.id, { active: !c.active }),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: onErr,
  });
  const del = useMutation({
    mutationFn: (c: AdminCoupon) => admin.deletePlatformCoupon(c.id),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: onErr,
  });

  const inputCls = "w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent";

  return (
    <div className="mx-auto max-w-4xl overflow-y-auto p-6">
      <h2 className="mb-1 text-lg font-semibold">优惠券</h2>
      <p className="mb-4 text-sm text-dim">平台优惠券 · 折扣 / 满减</p>
      {err && <p className="mb-3 text-sm text-err">{err}</p>}
      <div className="mb-4 flex flex-wrap items-end gap-3 rounded-lg border border-border p-4">
        <label className="block text-xs text-dim">券码 *
          <input className={inputCls} value={form.code}
            onChange={(e) => setForm({ ...form, code: e.target.value.toUpperCase() })} />
        </label>
        <label className="block text-xs text-dim">类型
          <select className={inputCls} value={form.kind}
            onChange={(e) => setForm({ ...form, kind: e.target.value as "percent" | "fixed" })}>
            <option value="percent">百分比折扣</option>
            <option value="fixed">固定金额</option>
          </select>
        </label>
        <label className="block text-xs text-dim">{form.kind === "percent" ? "折扣（%）" : "金额（分）"}
          <input type="number" className={inputCls} value={form.value}
            onChange={(e) => setForm({ ...form, value: e.target.value })} />
        </label>
        <label className="block text-xs text-dim">满减门槛（分）
          <input type="number" className={inputCls} value={form.min_subtotal_cents}
            onChange={(e) => setForm({ ...form, min_subtotal_cents: e.target.value })} />
        </label>
        <label className="block text-xs text-dim">上限次数（0 不限）
          <input type="number" className={inputCls} value={form.max_uses}
            onChange={(e) => setForm({ ...form, max_uses: e.target.value })} />
        </label>
        <Button disabled={!form.code.trim() || save.isPending} onClick={() => save.mutate()}>
          {save.isPending ? "保存中…" : "新增券"}
        </Button>
      </div>
      {isLoading ? (
        <div className="flex justify-center py-10"><Spinner /></div>
      ) : coupons.length === 0 ? (
        <EmptyState title="暂无优惠券" hint="在上方创建第一张券" />
      ) : (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className="px-4 py-3 text-left">券码</th>
                <th className="px-4 py-3 text-left">面额</th>
                <th className="px-4 py-3 text-left">门槛</th>
                <th className="px-4 py-3 text-left">已用/上限</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-left">操作</th>
              </tr>
            </thead>
            <tbody>
              {coupons.map((c) => (
                <tr key={c.id} className="border-t border-border/60">
                  <td className="px-4 py-3 font-mono text-xs">{c.code}</td>
                  <td className="px-4 py-3">{c.kind === "percent" ? `${c.value}%` : `$${(c.value / 100).toFixed(2)}`}</td>
                  <td className="px-4 py-3 text-dim">${(c.min_subtotal_cents / 100).toFixed(2)}</td>
                  <td className="px-4 py-3 text-dim">{c.used_count}/{c.max_uses || "∞"}</td>
                  <td className="px-4 py-3">
                    <button
                      className={`rounded-full px-2 py-0.5 text-xs ${c.active ? "bg-ok/15 text-ok" : "bg-surface text-dim"}`}
                      onClick={() => toggle.mutate(c)}>
                      {c.active ? "启用" : "停用"}
                    </button>
                  </td>
                  <td className="px-4 py-3">
                    <button className="text-err hover:underline"
                      onClick={() => { if (confirm(`删除券「${c.code}」？`)) del.mutate(c); }}>删除</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
```

- [ ] **Step 5: CommerceBlogPage（博客管理 + 多语言）**

```tsx
// 平台博客管理：列表 + 编辑（多语言 titles/excerpts/bodies）
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, EmptyState, Spinner, useAuth, type AdminBlogPost } from "@map/shared";

export function CommerceBlogPage() {
  const { admin } = useAuth();
  const qc = useQueryClient();
  const [err, setErr] = useState("");
  const [editing, setEditing] = useState<AdminBlogPost | null>(null);
  const [form, setForm] = useState({ slug: "", title: "", excerpt: "", body: "", status: "draft" as string, titles: {} as Record<string, string>, excerpts: {} as Record<string, string>, bodies: {} as Record<string, string> });

  const { data, isLoading } = useQuery({
    queryKey: ["admin-blog"],
    queryFn: () => admin.platformBlogPosts(),
  });
  const posts = data?.posts ?? [];
  const invalidate = () => qc.invalidateQueries({ queryKey: ["admin-blog"] });
  const onErr = (e: unknown) => setErr(e instanceof ApiClientError ? e.message : "操作失败");

  const save = useMutation({
    mutationFn: () => {
      const body = {
        slug: form.slug.trim(), title: form.title, excerpt: form.excerpt,
        body: form.body, status: form.status,
        titles: Object.fromEntries(Object.entries(form.titles).filter(([, v]) => v)),
        excerpts: Object.fromEntries(Object.entries(form.excerpts).filter(([, v]) => v)),
        bodies: Object.fromEntries(Object.entries(form.bodies).filter(([, v]) => v)),
      };
      return editing
        ? admin.updatePlatformBlogPost(editing.id, body)
        : admin.createPlatformBlogPost(body);
    },
    onSuccess: () => { setErr(""); setEditing(null); invalidate(); },
    onError: onErr,
  });
  const del = useMutation({
    mutationFn: (p: AdminBlogPost) => admin.deletePlatformBlogPost(p.id),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: onErr,
  });
  const openEdit = (p: AdminBlogPost) => {
    setEditing(p);
    setForm({
      slug: p.slug, title: p.title, excerpt: p.excerpt, body: p.body,
      status: p.status, titles: { ...p.titles }, excerpts: { ...p.excerpts }, bodies: { ...p.bodies },
    });
  };
  const setLang = (field: "titles" | "excerpts" | "bodies", lang: string, value: string) =>
    setForm((f) => ({ ...f, [field]: { ...f[field], [lang]: value } }));

  const inputCls = "w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent";

  return (
    <div className="mx-auto max-w-5xl overflow-y-auto p-6">
      <div className="mb-4 flex items-center justify-between">
        <div>
          <h2 className="mb-1 text-lg font-semibold">博客文章</h2>
          <p className="text-sm text-dim">平台品牌志 · 多语言</p>
        </div>
        <Button onClick={() => { setEditing(null); setForm({ slug: "", title: "", excerpt: "", body: "", status: "draft", titles: {}, excerpts: {}, bodies: {} }); }}>新建文章</Button>
      </div>
      {err && <p className="mb-3 text-sm text-err">{err}</p>}
      {isLoading ? (
        <div className="flex justify-center py-10"><Spinner /></div>
      ) : posts.length === 0 ? (
        <EmptyState title="暂无文章" hint="点击右上角「新建文章」开始创作" />
      ) : (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className="px-4 py-3 text-left">标题</th>
                <th className="px-4 py-3 text-left">Slug</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-left">操作</th>
              </tr>
            </thead>
            <tbody>
              {posts.map((p) => (
                <tr key={p.id} className="border-t border-border/60">
                  <td className="px-4 py-3 font-medium">{p.title}</td>
                  <td className="px-4 py-3 font-mono text-xs text-dim">/{p.slug}</td>
                  <td className="px-4 py-3">
                    <span className={`rounded-full px-2 py-0.5 text-xs ${p.status === "published" ? "bg-ok/15 text-ok" : "bg-yellow-500/15 text-yellow-500"}`}>
                      {p.status === "published" ? "已发布" : "草稿"}
                    </span>
                  </td>
                  <td className="px-4 py-3">
                    <span className="flex gap-2">
                      <button className="text-accent hover:underline" onClick={() => openEdit(p)}>编辑</button>
                      <button className="text-err hover:underline"
                        onClick={() => { if (confirm(`删除「${p.title}」？`)) del.mutate(p); }}>删除</button>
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
              <h3 className="text-sm font-semibold">编辑 · {form.title || editing.slug}</h3>
              <button onClick={() => setEditing(null)} className="flex h-7 w-7 items-center justify-center rounded-full text-dim hover:bg-surface hover:text-text">✕</button>
            </header>
            <div className="flex-1 overflow-y-auto px-6 pb-6">
              <div className="grid grid-cols-2 gap-3">
                <label className="block text-xs text-dim">标题 *
                  <input className={inputCls} value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} />
                </label>
                <label className="block text-xs text-dim">Slug *
                  <input className={inputCls} value={form.slug} onChange={(e) => setForm({ ...form, slug: e.target.value })} />
                </label>
                <label className="block text-xs text-dim">状态
                  <select className={inputCls} value={form.status}
                    onChange={(e) => setForm({ ...form, status: e.target.value })}>
                    <option value="draft">草稿</option>
                    <option value="published">发布</option>
                  </select>
                </label>
                <label className="col-span-2 block text-xs text-dim">摘要
                  <textarea rows={2} className={inputCls} value={form.excerpt}
                    onChange={(e) => setForm({ ...form, excerpt: e.target.value })} />
                </label>
                <label className="col-span-2 block text-xs text-dim">正文（默认语言）
                  <textarea rows={6} className={inputCls} value={form.body}
                    onChange={(e) => setForm({ ...form, body: e.target.value })} />
                </label>
                <details className="col-span-2 rounded-lg border border-border">
                  <summary className="cursor-pointer px-3 py-2 text-xs text-dim">多语言（22 语，仅填需要覆盖的）</summary>
                  <div className="max-h-80 overflow-y-auto p-3">
                    {["en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it", "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he"].map((l) => (
                      <div key={l} className="mb-3">
                        <div className="mb-0.5 text-[11px] text-dim">{l}</div>
                        <input className={inputCls} placeholder="标题" value={form.titles[l] ?? ""}
                          onChange={(e) => setLang("titles", l, e.target.value)} />
                        <input className={`${inputCls} mt-1`} placeholder="摘要" value={form.excerpts[l] ?? ""}
                          onChange={(e) => setLang("excerpts", l, e.target.value)} />
                        <textarea rows={2} className={`${inputCls} mt-1`} placeholder="正文"
                          value={form.bodies[l] ?? ""} onChange={(e) => setLang("bodies", l, e.target.value)} />
                      </div>
                    ))}
                  </div>
                </details>
              </div>
              <div className="mt-4 flex justify-end gap-2">
                <Button variant="ghost" onClick={() => setEditing(null)}>取消</Button>
                <Button disabled={!form.title.trim() || !form.slug.trim() || save.isPending}
                  onClick={() => save.mutate()}>{save.isPending ? "保存中…" : "保存"}</Button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
```

- [ ] **Step 6: Layout 导航增加商城运营组**

`webfront/apps/console/src/components/Layout.tsx` 的 `NAV` 数组（第 16-17 行 `nav_shops`/`nav_payouts` 之后）追加：

```ts
  { to: "/commerce/products", key: "nav_commerce_products", icon: "📦" },
  { to: "/commerce/categories", key: "nav_commerce_categories", icon: "🗂️" },
  { to: "/commerce/orders", key: "nav_commerce_orders", icon: "🧾" },
  { to: "/commerce/coupons", key: "nav_commerce_coupons", icon: "🎟️" },
  { to: "/commerce/blog", key: "nav_commerce_blog", icon: "📰" },
```

- [ ] **Step 7: App.tsx 注册路由**

`webfront/apps/console/src/App.tsx` import 区追加：

```tsx
import { CommerceProductsPage } from "./pages/CommerceProductsPage";
import { CommerceCategoriesPage } from "./pages/CommerceCategoriesPage";
import { CommerceOrdersPage } from "./pages/CommerceOrdersPage";
import { CommerceCouponsPage } from "./pages/CommerceCouponsPage";
import { CommerceBlogPage } from "./pages/CommerceBlogPage";
```

`<Route path="/payouts" ...>` 之后追加：

```tsx
        <Route path="/commerce/products" element={<CommerceProductsPage />} />
        <Route path="/commerce/categories" element={<CommerceCategoriesPage />} />
        <Route path="/commerce/orders" element={<CommerceOrdersPage />} />
        <Route path="/commerce/coupons" element={<CommerceCouponsPage />} />
        <Route path="/commerce/blog" element={<CommerceBlogPage />} />
```

- [ ] **Step 8: 类型检查 + 构建**

Run: `cd webfront && npx tsc -p apps/console/tsconfig.json --noEmit`
Expected: 无错误（若 `useMutation` 被 CategoryRow 误引用导致未用告警，删除多余 import）

Run: `cd webfront && npm run build --workspace=console`（或仓库现有 console 构建脚本，见 `webfront/package.json`）
Expected: 构建成功

- [ ] **Step 9: 提交**

```bash
git add webfront/apps/console/src/
git commit -m "feat(console): 商城运营页面——平台商品/分类/订单/优惠券/博客（含多语言）"
```

---

## 阶段 1 完成验证

- [ ] **后端全量回归**

Run: `python -m pytest backend/tests -q --timeout=300`
Expected: 全绿

- [ ] **前端三端构建**

Run: `cd webfront && npm run build`（或各 workspace 构建脚本）
Expected: shopfront / erp / console 全部构建成功

- [ ] **手工验收（可选，需本地起服务）**

1. shopfront 切到日语 → 商品标题变日语（商品需有 names.ja）
2. ERP 刊登勾选 pt/ms/he/hi/sv → 前台对应语言可命中
3. ERP 新建 0 元商品 → 422 提示；存草稿 → 成功
4. ERP 改价 → 前台列表 10 秒内更新
5. console 用平台管理员登录 → 可进；租户管理员 → 被挡
6. console 商城运营 → 商品新建/编辑（含多语言）、分类、订单、优惠券、博客

## 阶段边界

本计划只覆盖 spec 阶段 1。阶段 2（库存回流、原子库存、人工多语编辑、分类/店铺多语、SEO SSR、店铺页）与阶段 3（内容实体、平台仪表盘、渠道失败可见、分库绑定、提现/拒绝小修）在阶段 1 验收通过后另行制定计划。
