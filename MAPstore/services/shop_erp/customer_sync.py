"""Order-to-CRM projection for the self-operated storefront.

Order remains the source of truth.  ERP stores only an operational customer
projection so support and commerce operators can find a buyer without joining
the Order database.  The projection is rebuilt idempotently from Order RPC
DTOs; it never imports Order ORM models or opens an Order session.
"""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import datetime
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from sqlalchemy import func, select

from MAPstore.core import database as db_mod
from MAPstore.core.db_bindings import ERP
from MAPstore.runtime.commerce_authority_client import commerce_authority_client as platform_client
from MAPstore.backend.domain.erp_models import CrmContact, CrmInteraction
from MAPstore.contracts import order as order_contract
from MAPstore.services.shop_erp.order_client import erp_order_client

log = logging.getLogger("shop_erp.customer_sync")

SYNC_INTERVAL_SECONDS = 30
_CANCELLED = {"cancelled", "payment_failed"}


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(
            tzinfo=None)
    except ValueError:
        return None


def _stable_id(kind: str, tenant_id: str, identity: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"map:{kind}:{tenant_id}:{identity}"))


async def sync_storefront_customers(db, tenant_id: str, *, limit: int = 500) -> dict:
    """Refresh CRM customers and order timeline entries for one seller tenant.

    Contacts are matched by normalized email.  Registered-user email comes
    from the Platform RPC; guest email comes from the Order snapshot.  An
    order timeline row has a deterministic id, so retries and the background
    poller update the same row instead of duplicating interactions.
    """
    orders = await erp_order_client.tenant_orders(
        tenant_id, limit=min(max(limit, 1), 500), db=db)
    customers: dict[str, dict] = defaultdict(lambda: {
        "orders": [], "name": "", "phone": "", "country": "",
        "currency": "USD", "lifetime_value_cents": 0,
        "last_order_at": None,
    })
    users: dict[str, dict] = {}
    for order in orders:
        user_id = order.get("user_id", "")
        user: dict = {}
        if user_id:
            if user_id not in users:
                try:
                    users[user_id] = await platform_client.user_brief(
                        user_id, db=db)
                except (HTTPException, OSError) as exc:
                    # One unavailable buyer profile must not discard guest
                    # orders or every other customer in this projection run.
                    # The next 30-second tick retries the missing profile.
                    log.warning("customer profile lookup failed user=%s: %s",
                                user_id, exc)
                    users[user_id] = {}
            user = users[user_id]
        email = (user.get("email") or order.get("guest_email") or "").strip().lower()
        if not email:
            continue
        address = order.get("address") or {}
        customer = customers[email]
        customer["orders"].append(order)
        customer["name"] = (user.get("display_name") or address.get("name")
                            or customer["name"] or email.split("@", 1)[0])
        customer["phone"] = address.get("phone") or customer["phone"]
        customer["country"] = address.get("country") or customer["country"]
        customer["currency"] = order.get("currency") or customer["currency"]
        created = _parse_time(order.get("created_at"))
        if created and (customer["last_order_at"] is None
                        or created > customer["last_order_at"]):
            customer["last_order_at"] = created
        if order.get("status") in order_contract.PAID_STATUSES:
            customer["lifetime_value_cents"] += max(
                0, int(order.get("total_cents") or 0)
                - int(order.get("refunded_cents") or 0))

    created_contacts = updated_contacts = projected_orders = 0
    for email, snapshot in customers.items():
        contact = await db.scalar(select(CrmContact).where(
            CrmContact.tenant_id == tenant_id,
            CrmContact.merged_into_id.is_(None),
            func.lower(CrmContact.email) == email)
            .order_by(CrmContact.created_at).with_for_update())
        if contact is None:
            # A storefront identity may still use the duplicate's historic
            # email after CRM merge.  Follow the immutable lineage to the
            # survivor instead of updating the merged record or recreating its
            # deterministic primary key.
            merged = await db.scalar(select(CrmContact).where(
                CrmContact.tenant_id == tenant_id,
                CrmContact.merged_into_id.is_not(None),
                func.lower(CrmContact.email) == email,
            ).order_by(CrmContact.merged_at.desc(), CrmContact.id.asc()))
            if merged is not None:
                contact = await db.scalar(select(CrmContact).where(
                    CrmContact.tenant_id == tenant_id,
                    CrmContact.id == merged.merged_into_id,
                    CrmContact.merged_into_id.is_(None)).with_for_update())
        if contact is None:
            contact = CrmContact(
                id=_stable_id("crm-contact", tenant_id, email),
                tenant_id=tenant_id, email=email, name=snapshot["name"],
                phone=snapshot["phone"], country=snapshot["country"],
                currency=snapshot["currency"], tags=["shop_customer"],
                segment="buyer", status="active",
                lead_source="storefront", lifecycle_stage="customer")
            db.add(contact)
            created_contacts += 1
        else:
            tags = list(contact.tags or [])
            if "shop_customer" not in tags:
                tags.append("shop_customer")
            contact.tags = tags
            contact.name = contact.name or snapshot["name"]
            contact.phone = contact.phone or snapshot["phone"]
            contact.country = contact.country or snapshot["country"]
            contact.currency = snapshot["currency"] or contact.currency
            if contact.status == "regular":
                contact.status = "active"
            if contact.lifecycle_stage == "lead":
                contact.lifecycle_stage = "customer"
            contact.lead_source = contact.lead_source or "storefront"
            updated_contacts += 1
        active_orders = [o for o in snapshot["orders"]
                         if o.get("status") not in _CANCELLED]
        contact.order_count = len(active_orders)
        contact.lifetime_value_cents = snapshot["lifetime_value_cents"]
        contact.last_order_at = snapshot["last_order_at"]
        contact.updated_at = datetime.utcnow()

        for order in snapshot["orders"]:
            order_id = order.get("id") or order.get("order_no")
            interaction_id = _stable_id("crm-order", tenant_id, str(order_id))
            interaction = await db.get(CrmInteraction, interaction_id)
            summary = (
                f"订单 {order.get('order_no', '')} · {order.get('status', '')} · "
                f"{order.get('currency', 'USD')} "
                f"{int(order.get('total_cents') or 0) / 100:.2f} · "
                f"退款 {int(order.get('refunded_cents') or 0) / 100:.2f}")
            if interaction is None:
                interaction = CrmInteraction(
                    id=interaction_id, tenant_id=tenant_id,
                    contact_id=contact.id, channel="order", direction="in",
                    summary=summary, created_at=_parse_time(order.get("created_at"))
                    or datetime.utcnow())
                db.add(interaction)
            else:
                interaction.contact_id = contact.id
                interaction.summary = summary
            projected_orders += 1
    await db.commit()
    return {"orders_seen": len(orders), "orders_projected": projected_orders,
            "customers_seen": len(customers),
            "contacts_created": created_contacts,
            "contacts_updated": updated_contacts}


async def customer_sync_loop() -> None:
    """Continuously project the platform storefront without blocking startup."""
    while True:
        try:
            tenant_id = await platform_client.platform_tenant_id(None)
            async with db_mod.session_for(ERP) as db:
                await sync_storefront_customers(db, tenant_id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - retrying availability loop
            log.exception("storefront customer projection failed")
        await asyncio.sleep(SYNC_INTERVAL_SECONDS)
