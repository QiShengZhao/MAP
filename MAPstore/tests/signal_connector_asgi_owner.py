"""Isolated real ERP ASGI/SQLite owner for Thor's HTTP integration tests.

Only HTTP request/response bytes cross the subprocess boundary. This fixture
does not import Thor or expose test callbacks in the production owner router.
"""
import asyncio
import base64
import json
import sys
from datetime import datetime, timedelta

import httpx
from fastapi import FastAPI, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from MAPstore.services.shop_erp import connector_api, events, events_internal_api


async def main():
    engine = create_async_engine(f"sqlite+aiosqlite:///{sys.argv[1]}")
    async with engine.begin() as conn:
        await conn.run_sync(ErpOutboxEvent.__table__.create)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as db:
        for index, kind, payload in (
                (0, "order.cancelled", {"order_id": "order-a"}),
                (1, "order.refunded", {"order_id": "order-a", "refunded_cents": 125}),
                (2, "order.refunded", {"order_id": "order-a", "refunded_cents": 250}),
                (3, "price.changed", {"product_id": "product-a"})):
            row = await events.enqueue_event(db, tenant_id="t1", event_type=kind,
                idempotency_key=f"source-{index}", payload=payload)
            row.created_at = datetime.utcnow() - timedelta(minutes=5 - index)
            row.published_at = row.created_at + timedelta(seconds=1)
            row.status = "published"
        await db.commit()
    app = FastAPI()
    app.include_router(connector_api.router)
    app.include_router(events_internal_api.router)
    async def get_db(request: Request):
        async with sessions() as db:
            yield db
    app.dependency_overrides[connector_api.get_db_erp] = get_db
    app.dependency_overrides[events_internal_api.get_db_erp] = get_db
    assert not any(name == "thor" or name.startswith("thor.") for name in sys.modules)
    print(json.dumps({"ready": True}), flush=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://erp.owner.test") as client:
        while line := await asyncio.to_thread(sys.stdin.readline):
            message = json.loads(line)
            if message.get("inspect"):
                async with sessions() as db:
                    rows = (await db.scalars(select(ErpOutboxEvent).where(
                        ErpOutboxEvent.event_type == "decision.settled"))).all()
                    result = {"outcomes": [{"id": row.id, "payload": row.payload} for row in rows]}
            else:
                response = await client.request(message["method"], message["url"],
                    headers=message["headers"], content=base64.b64decode(message["body"]))
                result = {"status": response.status_code, "headers": list(response.headers.multi_items()),
                          "body": base64.b64encode(response.content).decode()}
            print(json.dumps(result), flush=True)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
