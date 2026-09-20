# 商城物流适配器 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将商城物流轮询从 17TRACK 专用流程升级为可扩展的承运商适配器，同时修复注册幂等、状态同步、轨迹去重和订单详情容错问题。

**Architecture:** 新增统一 `CarrierAdapter` 协议和适配器工厂；17TRACK 适配器负责外部 API 与状态标准化，调度器只处理标准化结果和数据库写入。未知承运商继续允许手工发货，但不会调用外部物流 API。

**Tech Stack:** Python 3.12、FastAPI、SQLAlchemy async、pytest/pytest-asyncio、httpx。

---

### Task 1: 建立适配器接口与 17TRACK 实现

**Files:**
- Create: `app/platform_services/carriers.py`
- Modify: `app/platform_services/tracking17.py`
- Test: `tests/test_shop.py`

- [ ] **Step 1: 写失败测试**

新增测试验证适配器选择、未知承运商降级、17TRACK 已注册幂等结果，以及标准状态映射：

```python
async def test_carrier_adapter_selection_and_status_mapping(monkeypatch):
    from app.platform_services.carriers import (
        get_carrier_adapter, normalize_carrier_status)
    assert get_carrier_adapter("DHL") is None
    assert normalize_carrier_status("intransit") == "in_transit"
    assert normalize_carrier_status("Delivered") == "delivered"
```

- [ ] **Step 2: 运行测试确认失败**

运行：

```bash
pytest tests/test_shop.py::test_carrier_adapter_selection_and_status_mapping -v
```

预期：因 `carriers.py` 不存在而失败。

- [ ] **Step 3: 实现最小适配器边界**

`carriers.py` 提供 `CarrierAdapter`、`TrackInfo`、`get_carrier_adapter()` 和 `normalize_carrier_status()`；将 17TRACK 客户端包装为该接口，保留 `register()`、`get_track_info()` 与 `BATCH_LIMIT`。

- [ ] **Step 4: 运行测试确认通过**

运行同一测试，预期 PASS。

- [ ] **Step 5: 提交**

```bash
git add app/platform_services/carriers.py app/platform_services/tracking17.py tests/test_shop.py
git commit -m "feat: 增加商城承运商适配器边界"
```

### Task 2: 修复注册幂等和调度器查询流程

**Files:**
- Modify: `app/platform_services/tracking17.py`
- Modify: `app/scheduling/scheduler.py`
- Modify: `app/api/routes_platform.py`
- Test: `tests/test_shop.py`

- [ ] **Step 1: 写失败测试**

增加 Fake 适配器测试：注册号存在时使用注册号查询；适配器返回“已注册”不重复注册；一个批次失败不影响其他批次。

- [ ] **Step 2: 运行测试确认失败**

```bash
pytest tests/test_shop.py -k "carrier or tracking" -v
```

预期：当前调度器始终导入 `Track17Client`，且已注册返回 `None` 后会持续重试。

- [ ] **Step 3: 实现调度器适配器调用**

调度器按 `shipment.carrier` 获取适配器：

```python
adapter = get_carrier_adapter(shipment.carrier)
if adapter is None:
    continue
query_number = shipment.track17_num or shipment.tracking_no
```

注册返回幂等成功时设置本地注册标志；查询按适配器批次执行，单批异常记录日志并继续下一批。

- [ ] **Step 4: 运行物流测试确认通过**

```bash
pytest tests/test_shop.py -k "carrier or tracking or ship" -v
```

预期：全部 PASS。

- [ ] **Step 5: 提交**

```bash
git add app/platform_services/tracking17.py app/scheduling/scheduler.py app/api/routes_platform.py tests/test_shop.py
git commit -m "fix: 加固商城物流注册和轮询"
```

### Task 3: 加固状态同步、轨迹去重和 API 容错

**Files:**
- Modify: `app/scheduling/scheduler.py`
- Modify: `app/api/routes_shop.py`
- Modify: `app/api/routes_platform.py`
- Modify: `app/static/js/shop.js`
- Test: `tests/test_shop.py`

- [ ] **Step 1: 写失败测试**

覆盖运输中、妥投、异常和旧响应不回退；缺失 `shipped_at` 的订单详情不返回 500；缺失时间和重复事件只保存一条。

- [ ] **Step 2: 运行测试确认失败**

```bash
pytest tests/test_shop.py -k "tracking or detail" -v
```

预期：缺失 `shipped_at` 时当前代码在 `.isoformat()` 处失败，状态别名和回退规则当前未覆盖。

- [ ] **Step 3: 实现标准化和容错**

使用状态优先级 `shipped < in_transit < delivered`，异常只更新运单；事件去重键为规范化时间、地点、描述。订单和物流响应统一对可空时间使用条件序列化。

- [ ] **Step 4: 更新前端状态文案**

在 `shop.js` 增加适配器状态别名的中文文案，并在无轨迹时展示等待更新，不把空结果显示为异常。

- [ ] **Step 5: 运行测试确认通过**

```bash
pytest tests/test_shop.py -k "tracking or detail" -v
```

预期：新增测试和原有物流测试全部 PASS。

- [ ] **Step 6: 提交**

```bash
git add app/scheduling/scheduler.py app/api/routes_shop.py app/api/routes_platform.py app/static/js/shop.js tests/test_shop.py
git commit -m "fix: 完善商城物流状态和轨迹容错"
```

### Task 4: 全量验证

**Files:**
- Verify: `app/platform_services/carriers.py`
- Verify: `app/platform_services/tracking17.py`
- Verify: `app/scheduling/scheduler.py`
- Verify: `app/api/routes_shop.py`
- Verify: `app/api/routes_platform.py`
- Verify: `app/static/js/shop.js`
- Test: `tests/test_shop.py`

- [ ] **Step 1: 安装项目依赖**

```bash
python -m pip install -r requirements-dev.txt
```

- [ ] **Step 2: 运行商城全量测试**

```bash
pytest -q tests/test_shop.py
```

预期：无 `ModuleNotFoundError`，测试全部通过。

- [ ] **Step 3: 运行全量测试**

```bash
pytest -q
```

预期：现有测试无回归。

- [ ] **Step 4: 检查修改文件 lint**

使用 Cursor `ReadLints` 检查所有修改的 Python 和 JavaScript 文件；若有明确可修复的错误，修复后重新运行对应测试。

- [ ] **Step 5: 提交最终验证**

```bash
git status --short
git log -3 --oneline
```

预期：工作区只包含预期修改，最近提交包含物流适配器及可靠性修复。
