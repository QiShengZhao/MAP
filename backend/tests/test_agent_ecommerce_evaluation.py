"""Real e-commerce evaluation: agent discovers and calls e-commerce capabilities
through the control-plane bridge, end-to-end.

Three-layer verification:
  Layer 1 — Tool discovery: ``resolve_tool_registry`` discovers e-commerce tools
            from the control plane (Application → Capability → Binding → DataSource → Connector).
  Layer 2 — Tool execution: ``tools.execute`` makes real HTTP calls through
            ``ConnectorRuntime.invoke`` → ``HttpConnectorTransport`` → mock e-commerce API,
            and returns real product/order data.
  Layer 3 — End-to-end: ``Runner.execute`` with a scripted ``FakeRouter`` runs the
            full agent loop — LLM emits tool calls, the bridge dispatches them to the
            e-commerce API, and the agent produces a final response grounded in real data.

This test exists because the direct-contract path in ``_resolve_binding`` was broken
(BindingContext.__post_init__ raised ``ValueError("application_version is required")``
when contracts were passed directly instead of via a binding_id string).  The fix
populates ``application_version``, ``resolved_data_source_id``, and ``resolved_connector_id``
from the contracts themselves; this test proves the fix works end-to-end.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

# --------------------------------------------------------------------------
# Mock e-commerce API — simulates a real cross-border retail backend
# --------------------------------------------------------------------------

_PRODUCTS = [
    {"id": "p001", "name": "UltraBook Pro 14", "price_cents": 129900,
     "currency": "USD", "stock": 45, "category": "laptops",
     "description": "14-inch ultrabook with M3 Pro chip, 18h battery, 2.8K OLED display.",
     "weight_g": 1560, "sku": "UBP-14-M3", "variants": [
         {"sku": "UBP-14-M3-512", "option": "512GB", "price_cents": 129900, "stock": 20},
         {"sku": "UBP-14-M3-1T", "option": "1TB", "price_cents": 149900, "stock": 25},
     ]},
    {"id": "p002", "name": "Wireless Ergonomic Mouse", "price_cents": 2999,
     "currency": "USD", "stock": 200, "category": "accessories",
     "description": "Vertical ergonomic mouse with programmable buttons, USB-C charging.",
     "weight_g": 120, "sku": "WEM-01", "variants": []},
    {"id": "p003", "name": "USB-C Hub 8-in-1", "price_cents": 4999,
     "currency": "USD", "stock": 80, "category": "accessories",
     "description": "8-in-1 USB-C hub with HDMI 4K, PD 100W, Gigabit Ethernet, SD/microSD.",
     "weight_g": 85, "sku": "UCH-81", "variants": []},
    {"id": "p004", "name": "Mechanical Keyboard 75%", "price_cents": 8999,
     "currency": "USD", "stock": 60, "category": "accessories",
     "description": "Hot-swappable 75% mechanical keyboard, gasket-mount, RGB, USB-C/Bluetooth.",
     "weight_g": 980, "sku": "MKB-75", "variants": [
         {"sku": "MKB-75-BROWN", "option": "Brown switches", "price_cents": 8999, "stock": 30},
         {"sku": "MKB-75-RED", "option": "Red switches", "price_cents": 8999, "stock": 30},
     ]},
    {"id": "p005", "name": "4K Monitor 27\"", "price_cents": 39900,
     "currency": "USD", "stock": 30, "category": "displays",
     "description": "27-inch 4K UHD IPS monitor, USB-C 90W PD, height-adjustable stand.",
     "weight_g": 5600, "sku": "4KM-27", "variants": []},
]

_ORDERS = [
    {"order_id": "ORD-2026-0001", "status": "shipped", "total_cents": 132899,
     "currency": "USD", "items": [{"product_id": "p001", "qty": 1, "name": "UltraBook Pro 14"}],
     "shipped_at": "2026-09-08T10:00:00Z", "tracking_no": "YT9876543210"},
    {"order_id": "ORD-2026-0002", "status": "delivered", "total_cents": 7998,
     "currency": "USD", "items": [{"product_id": "p002", "qty": 1, "name": "Wireless Ergonomic Mouse"},
                                  {"product_id": "p003", "qty": 1, "name": "USB-C Hub 8-in-1"}],
     "shipped_at": "2026-09-05T08:00:00Z", "tracking_no": "YT9876543211"},
    {"order_id": "ORD-2026-0003", "status": "pending", "total_cents": 39900,
     "currency": "USD", "items": [{"product_id": "p005", "qty": 1, "name": '4K Monitor 27"'}],
     "shipped_at": None, "tracking_no": None},
]


def _make_mock_shop_app():
    """Build a minimal ASGI app that simulates the e-commerce connector endpoint."""
    received: list[dict] = []

    async def _read_body(receive):
        parts = []
        more = True
        while more:
            msg = await receive()
            if msg["type"] == "http.request":
                parts.append(msg.get("body", b""))
                more = msg.get("more_body", False)
            else:
                break
        return b"".join(parts)

    def _json_response(data, status=200):
        body = json.dumps(data).encode()
        return {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json")],
        }, {"type": "http.response.body", "body": body}

    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        path = scope["path"]
        raw = await _read_body(receive)
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            body = {}
        headers = dict(scope.get("headers") or [])
        auth = (headers.get(b"authorization", b"") or b"").decode()
        received.append({"path": path, "auth": auth, "body": body})

        if not auth.startswith("Bearer "):
            start, resp = _json_response({"error": "missing bearer token"}, 401)
        elif path == "/product.search":
            query = (body.get("query") or "").lower()
            results = ([p for p in _PRODUCTS
                        if query in p["name"].lower() or query in p["category"].lower()]
                       if query else _PRODUCTS)
            start, resp = _json_response({"products": results, "total": len(results)})
        elif path == "/product.detail":
            pid = body.get("product_id", "")
            prod = next((p for p in _PRODUCTS if p["id"] == pid), None)
            if prod:
                start, resp = _json_response({"product": prod})
            else:
                start, resp = _json_response({"error": f"product {pid} not found"}, 404)
        elif path == "/order.list":
            status = body.get("status", "")
            results = ([o for o in _ORDERS if o["status"] == status]
                       if status else _ORDERS)
            start, resp = _json_response({"orders": results, "total": len(results)})
        else:
            start, resp = _json_response({"error": "not found"}, 404)

        await send(start)
        await send(resp)

    return app, received


# --------------------------------------------------------------------------
# Test fixtures
# --------------------------------------------------------------------------

@pytest.fixture()
async def eval_env(monkeypatch):
    """Set up the full evaluation environment: SQLite DB, fakeredis, mock shop API,
    httpx routing, control-plane seed, platform seed."""
    # -- DB setup: single SQLite for both PLATFORM and AGENT_CONTROL ------------
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    session_maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    # Patch SessionLocal so tenant_session / session_for use our test DB.
    import thor_platform.db as db_mod
    monkeypatch.setattr(db_mod, "SessionLocal", session_maker)
    monkeypatch.setattr(db_mod, "_factories", {})  # clear cached factories

    # Configure settings for the test.
    from thor_platform.config import settings
    monkeypatch.setattr(settings, "DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setattr(settings, "DB_ALLOW_SHARED_FALLBACK", True)
    monkeypatch.setattr(settings, "THOR_AGENT_ENV", "sim")
    monkeypatch.setattr(settings, "THOR_CONTROL_PLANE_POLICY_ENABLED", False)

    # Secret resolver must find SHOP_API_TOKEN in the environment.
    os.environ["SHOP_API_TOKEN"] = "mock-token"

    # -- Create all tables ---------------------------------------------------
    from thor.domain.models import Base
    # Import control-plane models so their tables are registered on Base.
    import thor.domain.agent_control_models  # noqa: F401
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # -- fakeredis -----------------------------------------------------------
    import fakeredis.aioredis
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    import thor.execution.runner as runner_mod
    import thor.scheduling.queue as queue_mod
    import thor.platform_services.usage as usage_mod
    import thor_platform.redis_client as redis_mod
    monkeypatch.setattr(runner_mod, "redis_client", fake_redis)
    monkeypatch.setattr(queue_mod, "redis_client", fake_redis)
    monkeypatch.setattr(usage_mod, "redis_client", fake_redis)
    # PauseController and other modules call get_redis() which returns the
    # module-level redis_client — patch the source so all callers get fakeredis.
    monkeypatch.setattr(redis_mod, "redis_client", fake_redis)

    # -- Mock shop API + httpx routing ---------------------------------------
    shop_app, received = _make_mock_shop_app()
    shop_transport = httpx.ASGITransport(app=shop_app)
    _real_init = httpx.AsyncClient.__init__

    def _patched_init(self, *args, **kwargs):
        if "transport" not in kwargs:
            kwargs["transport"] = shop_transport
        _real_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", _patched_init)

    # -- Seed control-plane DB (AGENT_CONTROL) -------------------------------
    from thor.domain.agent_control_models import (
        Application, Capability, Connector, DataSource, AgentBinding,
    )
    from thor.domain.models import uid

    TENANT = "t-eval"
    ENV = "sim"
    APP_ID = "shop"
    APP_VERSION = "1.0.0"
    CONNECTOR_ID = "shop-api"
    SOURCE_ID = "shop-catalog"

    async with session_maker() as session:
        # Application
        session.add(Application(
            id=uid(), application_id=APP_ID, tenant_id=TENANT, env=ENV,
            version=APP_VERSION, name="Cross-Border Shop", contract_version="1",
            status="active", manifest_json={}, lineage={}))
        # Connector — endpoint uses a dot-bearing hostname to pass _endpoint_policy
        session.add(Connector(
            id=uid(), connector_id=CONNECTOR_ID, tenant_id=TENANT, env=ENV,
            version="1.0.0", protocol="http_api",
            endpoint="http://shop-eval.test",
            secret_ref="env://SHOP_API_TOKEN",
            config={}, retry_policy={}, status="active", lineage={}))
        # DataSource linked to connector
        session.add(DataSource(
            id=uid(), source_id=SOURCE_ID, connector_id=CONNECTOR_ID,
            tenant_id=TENANT, env=ENV, version="1.0.0", protocol="http_api",
            endpoint="http://shop-eval.test",
            schema_allowlist=[], table_allowlist=[], field_allowlist=[],
            data_classification="internal", freshness_sla_seconds=0,
            secret_ref="", access_mode="read_only", status="active", lineage={}))
        # Capabilities (all read — no approval needed)
        caps = [
            ("product.search", "product:read"),
            ("product.detail", "product:read"),
            ("order.list", "order:read"),
        ]
        for cap_name, scope in caps:
            session.add(Capability(
                id=uid(), application_id=APP_ID, tenant_id=TENANT, env=ENV,
                version="1.0.0", name=cap_name, access="read",
                operation_scope=[scope], risk_level="low",
                approval_required=False, approval_role="",
                idempotency_key="", input_schema={
                    "type": "object",
                    "properties": {"query": {"type": "string"}} if "search" in cap_name
                    else ({"product_id": {"type": "string"}} if "detail" in cap_name
                          else {"status": {"type": "string"}}),
                },
                output_schema={}, timeout_ms=30000, status="active", lineage={}))
        # Bindings — link each capability to the data source
        expiry = datetime.now(timezone.utc) + timedelta(days=365)
        for cap_name, scope in caps:
            session.add(AgentBinding(
                id=uid(), binding_id=f"bind-{cap_name.replace('.', '-')}",
                tenant_id=TENANT, env=ENV, version="1.0.0",
                application_id=APP_ID, capability_name=cap_name,
                capability_version="1.0.0", data_source_id=SOURCE_ID,
                policy_id=None, operation_scope=[scope],
                expires_at=expiry, approval_ref="", revoked=False,
                status="active", lineage={}))
        await session.commit()

    # -- Seed platform DB (PLATFORM) -----------------------------------------
    from thor.domain.models import (
        Tenant, User, TenantMember, Workspace, AgentDef, TenantPolicy,
        Session as ChatSession, Run, Message, RunStatus,
    )

    RUN_ID = "run-eval-1"
    SESSION_ID = "sess-eval-1"
    WORKSPACE_ID = "ws-eval"
    USER_ID = "u-eval"

    async with session_maker() as session:
        session.add(Tenant(id=TENANT, name="Eval Tenant", slug="eval-tenant",
                           plan="pro", commerce_kind="merchant"))
        session.add(User(id=USER_ID, email="eval@test.com",
                         password_hash="x", is_platform_admin=False))
        session.add(TenantMember(id=uid(), tenant_id=TENANT, user_id=USER_ID,
                                 role="admin"))
        session.add(Workspace(id=WORKSPACE_ID, tenant_id=TENANT, name="Eval WS"))
        session.add(AgentDef(
            id=uid(), tenant_id=TENANT, name="shop-assistant",
            application_id=APP_ID,
            model="gpt-4o", instructions="You are a shopping assistant.",
            tools=[]))
        session.add(TenantPolicy(id=uid(), tenant_id=TENANT,
                                 allowed_tools=[], approval_required_tools=[],
                                 blocked_domains=[], max_concurrent_runs=5))
        session.add(ChatSession(
            id=SESSION_ID, tenant_id=TENANT, workspace_id=WORKSPACE_ID,
            user_id=USER_ID, title="eval", application_id=APP_ID))
        session.add(Run(
            id=RUN_ID, tenant_id=TENANT, session_id=SESSION_ID,
            user_id=USER_ID, status=RunStatus.queued,
            agent_config={"agent": "shop-assistant", "model": "gpt-4o"},
            application_id=APP_ID))
        session.add(Message(
            id=uid(), tenant_id=TENANT, session_id=SESSION_ID,
            run_id=RUN_ID, role="user",
            content={"text": "Search for laptops and show me the first result's details."}))
        await session.commit()

    yield SimpleNamespace(
        engine=engine, session_maker=session_maker,
        received=received, tenant_id=TENANT, env=ENV,
        app_id=APP_ID, run_id=RUN_ID, session_id=SESSION_ID,
        workspace_id=WORKSPACE_ID, user_id=USER_ID,
        runner_mod=runner_mod,
    )

    await engine.dispose()
    os.environ.pop("SHOP_API_TOKEN", None)


# --------------------------------------------------------------------------
# Layer 1 — Tool discovery
# --------------------------------------------------------------------------

async def test_layer1_tool_discovery(eval_env):
    """resolve_tool_registry discovers e-commerce tools from the control plane."""
    from thor.execution.tool_registry_bridge import resolve_tool_registry
    from thor.platform_services.policy import PolicyService

    async with eval_env.session_maker() as db:
        policy = await PolicyService.get(db, eval_env.tenant_id)

    tools = await resolve_tool_registry(policy, eval_env.app_id)

    # Should be an ApplicationRegistryView with 3 app tools.
    schemas = tools.schemas()
    tool_names = {s["function"]["name"] for s in schemas if "function" in s}

    expected = {"shop.product.search", "shop.product.detail", "shop.order.list"}
    found = expected & tool_names
    assert found == expected, (
        f"Expected e-commerce tools {expected}, found {found} in {tool_names}")

    # Verify each tool has a proper schema.
    for s in schemas:
        fn = s.get("function", s)
        if fn["name"] == "shop.product.search":
            assert "query" in fn.get("parameters", {}).get("properties", {})
        elif fn["name"] == "shop.product.detail":
            assert "product_id" in fn.get("parameters", {}).get("properties", {})


# --------------------------------------------------------------------------
# Layer 2 — Tool execution (real HTTP through the bridge)
# --------------------------------------------------------------------------

async def test_layer2_tool_execution(eval_env):
    """tools.execute makes real HTTP calls and returns e-commerce data."""
    from thor.execution.tool_registry_bridge import resolve_tool_registry
    from thor.platform_services.policy import PolicyService
    from thor.runtime.tools import ToolContext
    from thor.llm_runtime.model_provider import ToolCall

    async with eval_env.session_maker() as db:
        policy = await PolicyService.get(db, eval_env.tenant_id)

    tools = await resolve_tool_registry(policy, eval_env.app_id)

    # Build a minimal ToolContext (the handler closure only uses tenant_id and run_id).
    async def _noop_emit(*a, **kw):
        pass

    ctx = ToolContext(
        tenant_id=eval_env.tenant_id, run_id=eval_env.run_id,
        session_id=eval_env.session_id, db=None,
        emit=_noop_emit, usage=None, workspace_id=eval_env.workspace_id,
        user_id=eval_env.user_id, application_id=eval_env.app_id)

    # --- product.search ---
    result = await tools.execute(ctx, ToolCall(
        id="call-search", name="shop.product.search",
        args={"query": "laptop"}))
    data = json.loads(result)
    assert "products" in data, f"expected products key, got: {data}"
    assert data["total"] > 0, "expected at least one laptop"
    assert data["products"][0]["id"] == "p001"
    assert data["products"][0]["name"] == "UltraBook Pro 14"

    # Verify the mock API received the call with correct auth.
    search_calls = [r for r in eval_env.received if r["path"] == "/product.search"]
    assert len(search_calls) == 1
    assert search_calls[0]["auth"] == "Bearer mock-token"
    assert search_calls[0]["body"]["query"] == "laptop"

    # --- product.detail ---
    result = await tools.execute(ctx, ToolCall(
        id="call-detail", name="shop.product.detail",
        args={"product_id": "p001"}))
    data = json.loads(result)
    assert "product" in data, f"expected product key, got: {data}"
    assert data["product"]["id"] == "p001"
    assert data["product"]["name"] == "UltraBook Pro 14"
    assert len(data["product"]["variants"]) == 2

    # --- order.list ---
    result = await tools.execute(ctx, ToolCall(
        id="call-orders", name="shop.order.list",
        args={"status": "shipped"}))
    data = json.loads(result)
    assert "orders" in data, f"expected orders key, got: {data}"
    assert data["total"] == 1
    assert data["orders"][0]["status"] == "shipped"

    # All three calls should have used the same Bearer token.
    assert all(r["auth"] == "Bearer mock-token" for r in eval_env.received), (
        "all calls must carry the resolved Bearer token")


# --------------------------------------------------------------------------
# Layer 3 — End-to-end agent loop
# --------------------------------------------------------------------------

async def test_layer3_end_to_end_agent_loop(eval_env, monkeypatch):
    """Runner.execute with FakeRouter runs the full agent loop through the bridge."""
    from thor.execution.runner import Runner, RunOutcome
    from thor.llm_runtime.model_provider import ModelResult, ToolCall
    from thor.platform_services.billing import BillingService
    from thor.platform_services.cost_timeseries import CostTimeseries
    from thor.llm_runtime.budget import BudgetGuard
    from thor.runtime.state import StateService

    # FakeRouter: scripts 3 LLM turns.
    class FakeRouter:
        def __init__(self):
            self._turn = 0

        @staticmethod
        def estimate_tokens(history):
            return 64, 128

        def estimate_cost_usd(self, provider, model, est_p, est_c):
            return 0.0001

        async def chat(self, model, messages, tools, on_delta=None,
                       on_provider=None, tenant_id=None, tenant_token=None):
            self._turn += 1
            if self._turn == 1:
                # LLM decides to search for laptops.
                return ModelResult(
                    content="Let me search for laptops.",
                    tool_calls=[ToolCall(
                        id="call-1", name="shop.product.search",
                        args={"query": "laptop"})],
                    usage={"prompt": 100, "completion": 20},
                    provider="mock", cost_usd=0.0001)
            elif self._turn == 2:
                # LLM decides to get product details for the first result.
                return ModelResult(
                    content="Let me get the details for the UltraBook Pro 14.",
                    tool_calls=[ToolCall(
                        id="call-2", name="shop.product.detail",
                        args={"product_id": "p001"})],
                    usage={"prompt": 200, "completion": 30},
                    provider="mock", cost_usd=0.0002)
            else:
                # LLM finishes with a grounded summary.
                return ModelResult(
                    content="I found the UltraBook Pro 14 (p001) at $1,299.00 "
                            "with 45 units in stock. It has a 14-inch 2.8K OLED "
                            "display and comes in 512GB ($1,299) or 1TB ($1,499) variants.",
                    tool_calls=[],
                    usage={"prompt": 300, "completion": 60},
                    provider="mock", cost_usd=0.0003)

    class FakeAgents:
        def parse_handoff(self, name):
            return None

        def parse_agent_tool(self, name):
            return None

        def virtual_tool_schemas(self, current):
            return []

        async def load(self, db, tenant_id):
            return self

        def get(self, name):
            return SimpleNamespace(
                name=name, model="gpt-4o", tool_names=None,
                instructions="You are a shopping assistant.",
                handoffs=[])

        @property
        def default_name(self):
            return "shop-assistant"

    # Mock the Runner dependencies that require external services.
    runner_mod = eval_env.runner_mod
    monkeypatch.setattr(runner_mod, "ModelRouter",
                        SimpleNamespace(get=lambda: FakeRouter()))
    monkeypatch.setattr(runner_mod, "AgentRegistry", FakeAgents())
    monkeypatch.setattr(BillingService, "get_tenant_newapi_token",
                        AsyncMock(return_value=""))
    monkeypatch.setattr(BillingService, "check_monthly_quota",
                        AsyncMock(return_value=True))
    monkeypatch.setattr(BudgetGuard, "reserve", AsyncMock(return_value=None))
    monkeypatch.setattr(BudgetGuard, "settle", AsyncMock(return_value=None))
    monkeypatch.setattr(CostTimeseries, "record", AsyncMock(return_value=None))
    monkeypatch.setattr(StateService, "checkpoint", AsyncMock(return_value=None))
    # Cancel check: redis get returns None (not cancelled).
    monkeypatch.setattr(eval_env.runner_mod.redis_client, "get",
                        AsyncMock(return_value=None))
    # Pause check.
    monkeypatch.setattr(eval_env.runner_mod.redis_client, "exists",
                        AsyncMock(return_value=0))

    runner = Runner(
        eval_env.tenant_id, eval_env.run_id, eval_env.workspace_id,
        application_id=eval_env.app_id)

    outcome = await runner.execute()

    # The run should complete successfully.
    assert outcome == RunOutcome.COMPLETED, (
        f"expected COMPLETED, got {outcome}")

    # Verify the mock e-commerce API received both tool calls.
    search_calls = [r for r in eval_env.received if r["path"] == "/product.search"]
    detail_calls = [r for r in eval_env.received if r["path"] == "/product.detail"]
    assert len(search_calls) >= 1, "product.search was not called during the run"
    assert len(detail_calls) >= 1, "product.detail was not called during the run"

    # Verify the search returned the laptop.
    # (The tool result was already verified in Layer 2; here we confirm the
    #  full agent loop reached the same path.)

    # Verify the Run status in the DB.
    from thor.domain.models import Run, RunStatus
    async with eval_env.session_maker() as db:
        run = await db.get(Run, eval_env.run_id)
        assert run.status == RunStatus.completed, (
            f"expected RunStatus.completed, got {run.status}")
        assert run.usage is not None, "run.usage should be populated"
        assert run.usage.get("tokens", {}).get("prompt", 0) > 0, (
            "prompt tokens should be recorded")

    # Verify messages were written (user + 3 assistant turns).
    from thor.domain.models import Message
    from sqlalchemy import select
    async with eval_env.session_maker() as db:
        msgs = (await db.scalars(select(Message).where(
            Message.session_id == eval_env.session_id
        ).order_by(Message.created_at))).all()
    roles = [m.role for m in msgs]
    assert "user" in roles, "user message should exist"
    assert "assistant" in roles, "assistant message should exist"
