"""Fail-closed management auditing in the business owner's transaction.

Listeners attach to one explicitly authorized sync Session, never to the
Session class.  Flushes and SQLAlchemy bulk DML are accumulated before the
outer commit; the audit INSERT uses that same session/connection.  Request
bodies, SQL text, arbitrary JSON and credentials are never stored. Business
decisions may explicitly retain bounded reasons, separate from generic snapshots.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import re
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import JSON, event, func, inspect, select, type_coerce
from sqlalchemy.sql.elements import BindParameter, TextClause

from MAPstore.backend.domain.management_audit_models import (
    CatalogManagementAudit, OrderManagementAudit,
)


AUDIT_MODELS = {"catalog": CatalogManagementAudit, "order": OrderManagementAudit}

# Explicit names prevent a prefix/substring match from crossing owner boundaries.
CATALOG_MANAGEMENT_TABLES = frozenset({
    "fx_rate_history", "fx_rates", "marketplace_identity_link_audits",
    "marketplace_offer_audits", "marketplace_offers", "marketplace_products",
    "ops_automation_runs", "platform_category_mappings", "platform_contents",
    "product_answers", "product_attributes", "product_bundle_items",
    "product_import_refs", "product_questions", "product_relations",
    "product_reviews", "product_variants", "product_zone_prices", "products",
    "purchase_order_lines", "purchase_orders", "review_invite_outbox",
    "seller_shops", "seller_shop_events", "shop_attribute_defs", "shop_blog_posts",
    "shop_blog_product_links", "shop_categories", "shop_images",
    "shop_newsletter_subscribers", "shop_referrals", "shop_saved_searches",
    "shop_search_synonyms", "shop_wishlist_items", "stock_adjustment_idempotencies",
})
ORDER_MANAGEMENT_TABLES = frozenset({
    "analytics_events", "apac_tax_rules", "b2b_order_handoffs", "buyer_addresses",
    "checkout_sagas", "order_domain_events", "order_erp_stock_outbox",
    "order_items", "order_operations", "orders", "payment_channels",
    "payment_methods", "payment_refund_receipts", "processed_webhook_events",
    "refund_requests", "return_request_items", "return_requests",
    "seller_ledger_entries", "seller_payouts", "shipment_items", "shipments",
    "shipping_zones", "shop_analytics_consent_receipts", "shop_coupons",
    "shop_funnel_events", "shop_promo_rules", "shop_search_queries", "shop_sessions",
    "shop_subscription_invoices", "shop_subscriptions", "subscription_order_handoffs",
    "tax_rules", "tracking_events",
})
MANAGEMENT_TABLES = {"catalog": CATALOG_MANAGEMENT_TABLES,
                     "order": ORDER_MANAGEMENT_TABLES}
MAX_TARGET_TENANTS = 64
MAX_OPERATIONS = 64
MAX_SAMPLES = 5
_INFO_KEY = "commerce.management_audit"
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]*\Z")
_BOOLEAN_FIELDS = frozenset({"active", "enabled", "published", "is_test",
                             "compliance_required", "battery", "restock"})
_INTEGER_FIELDS = frozenset({
    "stock", "reserved_stock", "safety_stock", "price_cents",
    "compare_at_price_cents", "amount_cents", "total_cents", "quantity",
    "priority", "rating", "sort_order", "key_version", "base_fee_cents",
    "addl_item_fee_cents", "brokerage_fee_cents", "handling_business_days",
    "transit_min_business_days", "transit_max_business_days", "bundle_version",
    "refund_amount_cents", "requested_qty", "received_qty", "refund_cents",
})
_ENUM_FIELDS = {
    "status": frozenset({"active", "inactive", "suspended", "pending", "approved",
        "rejected", "requested", "paid", "refunded", "cancelled", "ordered",
        "received", "draft", "submitted", "published", "withdrawn", "hidden",
        "shipped", "partially_shipped", "delivered", "completed", "failed",
        "running", "succeeded", "settled", "processing", "open", "closed"}),
    "currency": frozenset({"USD", "EUR", "GBP", "CNY", "JPY", "HKD", "AUD",
                           "CAD", "SGD", "NZD", "KRW", "CHF"}),
    "provider": frozenset({"stripe", "waffo", "paypal", "wise"}),
    "condition": frozenset({"new", "opened", "damaged"}),
    "disposition": frozenset({"resell", "scrap", "refurbish"}),
}
_SNAPSHOT_FIELDS = _BOOLEAN_FIELDS | _INTEGER_FIELDS | _ENUM_FIELDS.keys()
_ENTITY_TABLES = {
    "product_review": ("catalog", "product_reviews"),
    "shop_blog_post": ("catalog", "shop_blog_posts"),
    "refund_request": ("order", "refund_requests"),
    "return_request": ("order", "return_requests"),
}
_ENTITY_ACTIONS = {
    "product_review": {"platform_review.moderated", "platform_review.deleted"},
    "shop_blog_post": {"content.publish", "content.reject", "content.withdraw",
                       "content.products.replace"},
    "refund_request": {f"platform_after_sales.refund-requests.{verb}"
                       for verb in ("approve", "reject")},
    "return_request": {f"platform_after_sales.returns.{verb}"
                       for verb in ("approve", "reject", "receive", "refund")},
}


@dataclass(frozen=True)
class ManagementActor:
    actor_id: str
    actor_kind: str
    tenant_id: str


def management_actor(db) -> ManagementActor:
    """Only the live-authorized session context is an actor authority."""
    context = db.sync_session.info.get(_INFO_KEY)
    if context is None:
        raise HTTPException(403, "live Commerce management context required")
    return ManagementActor(context.actor_id, context.actor_kind, context.actor_tenant)


def decision_text(value, *, required=False) -> str:
    """An explicit business reason, not arbitrary JSON or a request snapshot."""
    if value is None:
        value = ""
    if not isinstance(value, str) or len(value) > 1000:
        raise HTTPException(422, "decision text must be a string of at most 1000 characters")
    value = value.strip()
    if required and not value:
        raise HTTPException(422, "decision reason is required")
    return value


def _management_action(request, owner):
    parts = request.url.path.split("/internal/platform-admin/", 1)[-1].strip("/").split("/")
    resource = parts[0]
    verb = {"POST": "create", "PUT": "update", "PATCH": "update",
            "DELETE": "delete", "GET": "read"}.get(request.method, "write")
    if resource == "reviews" and parts[-1] == "moderate":
        return "platform_review.moderated"
    if resource == "reviews" and request.method == "DELETE":
        return "platform_review.deleted"
    if resource == "content-governance" and parts[-1] in {"publish", "reject", "withdraw"}:
        return f"content.{parts[-1]}"
    if resource in {"returns", "refund-requests"} and parts[-1] in {"approve", "reject", "receive", "refund"}:
        return f"platform_after_sales.{resource}.{parts[-1]}"
    if parts[:2] == ["shop", "blog"] and parts[-1] == "products":
        return "content.products.replace" if request.method == "PUT" else "content.products.read"
    if owner == "catalog" and parts == ["automation", "run"]:
        return "catalog.automation.run"
    if resource == "products":
        if len(parts) >= 3 and parts[2] in {"zone-prices", "variants"}:
            return f"{owner}.products.{parts[2]}.{verb}"
        if len(parts) == 2 and parts[1] in {"batch", "batch-create", "upload-image", "sync-waffo"}:
            return f"{owner}.products.{parts[1]}.{verb}"
    if resource == "payouts" and parts == ["payouts", "webhook"]:
        return "order.payouts.webhook"
    if resource == "orders" and len(parts) == 4 and parts[1] == "erp-stock-outbox" and parts[3] == "replay":
        return "order.orders.erp-stock-outbox.replay"
    resources = {
        "catalog": {"categories", "products", "variants", "content", "content-governance",
                    "reviews", "purchase-orders", "data-health"},
        "order": {"orders", "refund-requests", "returns", "coupons", "shipping-zones",
                  "payment-channels", "tax-rules", "shipments", "shops", "payouts"},
    }
    if resource == "shop" and len(parts) > 1 and parts[1] in {"blog", "newsletter", "referrals"}:
        return f"{owner}.shop.{parts[1]}.{verb}"
    if resource in resources[owner]:
        # Only closed route verbs are included; resource IDs and arbitrary path
        # fragments can never leak into operation names.
        if len(parts) == 3 and parts[2] in {
                "submit", "receive", "cancel", "ship", "refund", "settle", "probe", "tracking"}:
            verb = parts[2]
        return f"{owner}.{resource}.{verb}"
    route = request.scope.get("route")
    name = _identifier(getattr(route, "name", ""), 128)
    return name if name and name not in {"proxy", "admin"} else f"{owner}.management.{verb}"


def _identifier(value: object, width: int) -> str:
    if isinstance(value, str) and 0 < len(value) <= width and _IDENTIFIER.fullmatch(value):
        return value
    return ""


def sanitize_snapshot(values: dict) -> dict:
    """Project only allowlisted booleans, bounded numbers, and known enum values."""
    safe = {}
    for key in sorted(_SNAPSHOT_FIELDS):
        value = values.get(key)
        if key in _BOOLEAN_FIELDS and type(value) is bool:
            safe[key] = value
        elif key in _INTEGER_FIELDS and type(value) is int and abs(value) < 2**63:
            safe[key] = value
        elif key in _ENUM_FIELDS and isinstance(value, str) and value in _ENUM_FIELDS[key]:
            safe[key] = value
    return safe


@dataclass
class _AuditContext:
    owner: str
    actor_id: str
    actor_kind: str
    actor_tenant: str
    method: str
    action: str
    request_id: str
    # Each savepoint retains its own changes so its rollback cannot erase or
    # misattribute changes still present in the outer transaction.
    transactions: dict = field(default_factory=dict)
    business_events: dict = field(default_factory=dict)
    poisoned: dict = field(default_factory=dict)
    flushing: list = field(default_factory=list)
    writing_audit: bool = False

    def record(self, transaction, tenant, table, operation, count, samples):
        try:
            if tenant is not None and not _identifier(tenant, 36):
                raise ValueError("management audit target tenant is invalid")
            tenant = tenant if tenant is not None else self.actor_tenant
            entries = self.transactions.setdefault(transaction, {})
            key = (tenant, table, operation)
            item = entries.setdefault(key, {"table": table, "operation": operation,
                                            "count": 0, "samples": []})
            item["count"] += count
            item["samples"].extend(samples[:max(0, MAX_SAMPLES - len(item["samples"]))])
            self.validate_bounds()
        except Exception as exc:
            # The ORM flush or bulk statement has already changed business
            # rows.  Catching this error must never make that write committable.
            self.poisoned[transaction] = str(exc) if isinstance(exc, ValueError) else "audit capture failed"
            raise

    def assert_can_commit(self):
        if self.poisoned:
            reason = next(iter(self.poisoned.values()))
            raise ValueError(f"management audit transaction is poisoned ({reason}); rollback required")

    def validate_bounds(self):
        keys = {key for entries in self.transactions.values() for key in entries}
        decisions = [item for entries in self.business_events.values() for item in entries]
        tenants = {key[0] for key in keys} | {item["tenant_id"] for item in decisions}
        if len(tenants) > MAX_TARGET_TENANTS or len(keys) + len(decisions) > MAX_OPERATIONS:
            raise ValueError("management audit operation bounds exceeded")


def record_management_event(db, *, tenant_id, entity_type, entity_id, action,
                            before, after, reason="", note="", previous_reason="",
                            before_refs=None, after_refs=None, inspections=None):
    """Queue an explicit owner business decision in the SAME transaction.

    Generic row capture still applies. Only a closed entity/action pair, safe
    scalar facts, business reasons and typed Catalog references are projected.
    """
    management_actor(db)
    session = db.sync_session
    context = session.info[_INFO_KEY]
    transaction = _transaction(session) or session.begin()
    try:
        if (_ENTITY_TABLES.get(entity_type, (None,))[0] != context.owner
                or action not in _ENTITY_ACTIONS.get(entity_type, ())
                or not _identifier(tenant_id, 36) or not _identifier(entity_id, 36)):
            raise ValueError("invalid owner management business event")
        old, new = sanitize_snapshot(before), sanitize_snapshot(after)
        if previous_reason:
            old["decision_reason"] = decision_text(previous_reason)
        for key, value in (("decision_reason", reason), ("note", note)):
            text = decision_text(value)
            if text:
                new[key] = text
        new["reviewed_by"] = context.actor_id
        for snapshot, refs in ((old, before_refs), (new, after_refs)):
            if refs is not None:
                if len(refs) > 12:
                    raise ValueError("management audit reference bounds exceeded")
                safe_refs = []
                for ref in refs:
                    safe_ref = {key: _identifier(ref.get(key), 36) for key in (
                        "product_id", "merchant_tenant_id", "variant_id")}
                    if not safe_ref["product_id"] or not safe_ref["merchant_tenant_id"]:
                        raise ValueError("invalid management audit product reference")
                    safe_refs.append(safe_ref)
                snapshot["refs"] = safe_refs
        if inspections is not None:
            if (entity_type != "return_request" or action != "platform_after_sales.returns.receive"
                    or len(inspections) > MAX_OPERATIONS):
                raise ValueError("management audit inspection bounds exceeded")
            safe_inspections = []
            for item in inspections:
                item_id = _identifier(item.get("order_item_id"), 36)
                if not item_id:
                    raise ValueError("invalid management audit inspection item")
                safe_item = sanitize_snapshot(item)
                safe_item.update(order_item_id=item_id, note=decision_text(item.get("note")))
                safe_inspections.append(safe_item)
            new["inspection"] = safe_inspections
        context.business_events.setdefault(transaction, []).append({
            "tenant_id": tenant_id, "entity_type": entity_type, "entity_id": entity_id,
            "action": action, "before_json": old, "after_json": new,
        })
        context.validate_bounds()
    except Exception:
        context.poisoned[transaction] = "business decision capture failed"
        raise


def _owner_table(context, table):
    if table not in MANAGEMENT_TABLES[context.owner]:
        raise ValueError(f"table is outside management audit owner {context.owner}")


def _transaction(session):
    return session.get_nested_transaction() or session.get_transaction()


def _before_flush(session, _flush_context, _instances):
    context = session.info[_INFO_KEY]
    if context.writing_audit:
        return
    context.flushing = []
    for operation, rows in (("insert", session.new), ("update", session.dirty),
                            ("delete", session.deleted)):
        for row in list(rows):
            if operation == "update" and not session.is_modified(row, include_collections=False):
                continue
            state = inspect(row)
            table = state.mapper.local_table.name
            _owner_table(context, table)
            before = dict(state.dict)
            if operation == "update":
                for attribute in state.attrs:
                    if attribute.history.deleted:
                        before[attribute.key] = attribute.history.deleted[0]
            if "tenant_id" in state.mapper.local_table.c and not _identifier(before.get("tenant_id"), 36):
                raise ValueError("management audit target tenant is required")
            context.flushing.append((row, table, operation,
                                     {} if operation == "insert" else sanitize_snapshot(before),
                                     before.get("tenant_id"), _transaction(session)))


def _after_flush(session, _flush_context):
    context = session.info[_INFO_KEY]
    for row, table, operation, before, tenant, transaction in context.flushing:
        values = inspect(row).dict
        context.record(transaction, tenant, table, operation, 1, [{
            "target_id": _identifier(values.get("id"), 36), "before": before,
            "after": {} if operation == "delete" else sanitize_snapshot(values),
        }])
    context.flushing.clear()


def _bulk_values(statement, parameters):
    values = {str(getattr(key, "key", key)): value.value
              for key, value in (getattr(statement, "_values", None) or {}).items()
              if isinstance(value, BindParameter)}
    if parameters:
        values.update({str(getattr(key, "key", key)):
                       value.value if isinstance(value, BindParameter) else value
                       for key, value in parameters.items()})
    return values


def _bulk_before(session, context, statement, parameters):
    table = statement.table
    query = select(table)
    if statement.whereclause is not None:
        query = query.where(statement.whereclause)
    if isinstance(parameters, list):
        # SQLAlchemy's ORM executemany UPDATE implicitly targets primary keys.
        if len(table.primary_key.columns) != 1:
            raise ValueError("management audit bulk primary key unsupported")
        primary_key = next(iter(table.primary_key.columns))
        ids = [item.get(primary_key.name) for item in parameters]
        if any(value is None for value in ids):
            raise ValueError("management audit bulk primary key is required")
        query = query.where(primary_key.in_(ids))
        bound = {}
    else:
        bound = parameters or {}
    tenant_column = table.c.get("tenant_id")
    tenant_groups = (query.with_only_columns(tenant_column, func.count()).group_by(
        tenant_column) if tenant_column is not None else
        query.with_only_columns(func.count()).select_from(table))
    groups = session.execute(tenant_groups.limit(MAX_TARGET_TENANTS + 1), bound).all()
    if len(groups) > MAX_TARGET_TENANTS:
        raise ValueError("management audit tenant bounds exceeded")
    columns = [column for column in table.c
               if column.name == "id" or column.name in _SNAPSHOT_FIELDS]
    captures = []
    for group in groups:
        tenant, count = group if tenant_column is not None else (context.actor_tenant, group[0])
        if not count:
            continue
        scoped = query.where(tenant_column == tenant) if tenant_column is not None else query
        rows = session.execute(scoped.with_only_columns(*columns).limit(MAX_SAMPLES), bound).mappings()
        captures.append((tenant, count, [{
            "target_id": _identifier(row.get("id"), 36),
            "before": sanitize_snapshot(dict(row)), "after": {},
        } for row in rows]))
    return captures


def _bulk_execute(state):
    session = state.session
    context = session.info[_INFO_KEY]
    statement = state.statement
    if isinstance(statement, TextClause):
        # SQL/RLS context SELECTs are permitted; opaque textual writes cannot
        # produce reliable owner/tenant evidence and are refused before execution.
        if not re.match(r"\s*(SELECT|SHOW|RESET|SET)\b", statement.text, re.IGNORECASE):
            raise ValueError("management audit requires structured owner DML")
        return state.invoke_statement()
    if not (state.is_insert or state.is_update or state.is_delete):
        return state.invoke_statement()
    _owner_table(context, statement.table.name)
    session.flush()
    if state.is_insert:
        if getattr(statement, "select", None) is not None:
            raise ValueError("management audit INSERT SELECT requires explicit tenant evidence")
        inline_rows = getattr(statement, "_multi_values", ())
        parameters = ([values for batch in inline_rows for values in batch] if inline_rows
                      else state.parameters if isinstance(state.parameters, list)
                      else [state.parameters])
        captures = []
        for parameter in parameters:
            values = _bulk_values(statement, parameter)
            if "tenant_id" in statement.table.c and not _identifier(values.get("tenant_id"), 36):
                raise ValueError("management audit bulk insert tenant is required")
            captures.append((values.get("tenant_id"), 1, [{
                "target_id": _identifier(values.get("id"), 36), "before": {},
                "after": sanitize_snapshot(values),
            }]))
        operation = "insert"
    else:
        captures = _bulk_before(session, context, statement, state.parameters)
        operation = "update" if state.is_update else "delete"
        if state.is_update:
            values = sanitize_snapshot(_bulk_values(statement, {}))
            for _tenant, _count, samples in captures:
                for sample in samples:
                    sample["after"] = values
    result = state.invoke_statement()
    # A bulk statement may have autobegun the Session's first transaction.
    transaction = _transaction(session)
    for tenant, count, samples in captures:
        context.record(transaction, tenant, statement.table.name, operation, count, samples)
    return result


def _before_commit(session):
    context = session.info[_INFO_KEY]
    context.assert_can_commit()
    session.flush()
    context.validate_bounds()
    if session.in_nested_transaction():
        return
    groups = {}
    for entries in context.transactions.values():
        for (tenant, table, operation), item in entries.items():
            merged = groups.setdefault(tenant, {}).setdefault((table, operation), {
                "table": table, "operation": operation, "count": 0, "samples": []})
            merged["count"] += item["count"]
            merged["samples"].extend(item["samples"][:max(0, MAX_SAMPLES - len(merged["samples"]))])
    context.writing_audit = True
    try:
        decisions = {}
        for entries in context.business_events.values():
            for item in entries:
                tenant = item["tenant_id"]
                groups.setdefault(tenant, {})
                decisions.setdefault(tenant, []).append(
                    {key: value for key, value in item.items() if key != "tenant_id"})
        for tenant, operations in sorted(groups.items()):
            session.add(AUDIT_MODELS[context.owner](
                tenant_id=tenant, actor_id=context.actor_id, actor_kind=context.actor_kind,
                target_owner=context.owner, method=context.method, action=context.action,
                request_id=context.request_id,
                operations=([operations[key] for key in sorted(operations)]
                            + decisions.get(tenant, [])),
            ))
        # Any INSERT/constraint failure aborts the same transaction as business.
        session.flush()
    finally:
        context.writing_audit = False


def _after_commit(session):
    if not session.in_nested_transaction():
        context = session.info[_INFO_KEY]
        context.transactions.clear()
        context.business_events.clear()
        context.poisoned.clear()


def _after_rollback(session, transaction):
    context = session.info[_INFO_KEY]
    context.flushing.clear()
    if transaction.parent is None:
        context.transactions.clear()
        context.business_events.clear()
        context.poisoned.clear()
    else:
        for recorded in set(context.transactions) | set(context.business_events) | set(context.poisoned):
            ancestor = recorded
            while ancestor is not None and ancestor is not transaction:
                ancestor = ancestor.parent
            if ancestor is transaction:
                context.transactions.pop(recorded, None)
                context.business_events.pop(recorded, None)
                context.poisoned.pop(recorded, None)


_LISTENERS = (("before_flush", _before_flush),
              ("after_flush_postexec", _after_flush),
              ("do_orm_execute", _bulk_execute),
              ("before_commit", _before_commit),
              ("after_commit", _after_commit),
              ("after_soft_rollback", _after_rollback))


async def arm_management_audit(db, request, owner):
    """Require trusted service context and fresh human Commerce authorization.

    Gateway manager state may be present, but every direct owner request still
    validates its Bearer token live.  Forwarded actor headers carry no authority.
    Call before any business mutation; use get_management_db_for in routers.
    """
    if owner not in AUDIT_MODELS:
        raise ValueError("unknown management audit owner")
    if getattr(request.state, "commerce_service_context", None) is not True:
        raise HTTPException(403, "verified Commerce service context required")
    parts = request.headers.get("authorization", "").split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or len(parts[1]) > 8192:
        raise HTTPException(401, "Commerce manager Bearer token required")
    from MAPstore.runtime.identity_client import resolve_commerce_identity
    identity = await resolve_commerce_identity(parts[1])
    if not isinstance(identity, dict):
        raise HTTPException(503, "Commerce manager identity invalid")
    if (identity.get("account_type") != "platform_manager"
            or identity.get("commerce_admin") is not True
            or identity.get("actor_kind") != "user"
            or identity.get("store_access") is not False):
        raise HTTPException(403, "Commerce platform manager required")
    actor_id = _identifier(identity.get("user_id"), 36)
    actor_tenant = _identifier(identity.get("tenant_id"), 36)
    if not actor_id or not actor_tenant:
        raise HTTPException(503, "Commerce manager identity invalid")
    sync = db.sync_session
    prior = sync.info.get(_INFO_KEY)
    if prior is not None:
        if prior.owner != owner or prior.actor_id != actor_id or prior.actor_tenant != actor_tenant:
            raise HTTPException(403, "management audit context mismatch")
        return
    if sync.new or sync.dirty or sync.deleted:
        raise ValueError("management audit must be armed before business writes")
    action = _management_action(request, owner)
    request_id = (_identifier(getattr(request.state, "request_id", ""), 128)
                  or _identifier(request.headers.get("x-request-id", ""), 128)
                  or str(uuid4()))
    sync.info[_INFO_KEY] = _AuditContext(
        owner=owner, actor_id=actor_id, actor_kind="user", actor_tenant=actor_tenant,
        method=request.method[:8], action=action, request_id=request_id)
    for name, listener in _LISTENERS:
        event.listen(sync, name, listener, **({"retval": True} if name == "do_orm_execute" else {}))


def disarm_management_audit(db):
    """Remove request listeners after its transaction is committed or rolled back."""
    sync = db.sync_session
    if _INFO_KEY not in sync.info:
        return
    for name, listener in _LISTENERS:
        event.remove(sync, name, listener)
    sync.info.pop(_INFO_KEY)


def get_management_db_for(owner, verifier):
    """Verify the internal transport before opening/arming the owner's session."""
    if owner not in AUDIT_MODELS:
        raise ValueError("unknown management audit owner")
    from MAPstore.core.database import get_db_for

    async def dependency(request: Request, _verified=Depends(verifier),
                         db=Depends(get_db_for(owner))):
        await arm_management_audit(db, request, owner)
        try:
            yield db
        finally:
            try:
                if db.in_transaction():
                    await db.rollback()
            finally:
                disarm_management_audit(db)

    dependency.__name__ = f"get_management_db_{owner}"
    return dependency


def management_audit_router(owner, verifier):
    """Local read DTO surface for a gateway to aggregate across owner services."""
    dependency = get_management_db_for(owner, verifier)
    router = APIRouter(prefix="/internal/management-audits", tags=["internal-management-audits"])

    @router.get("")
    async def read_audits(
            tenant_id: str = Query(..., min_length=1, max_length=36),
            limit: int = Query(50, ge=1, le=200),
            actor_id: str = Query("", max_length=36),
            action: str = Query("", max_length=128),
            request_id: str = Query("", max_length=128),
            before: datetime | None = None,
            db=Depends(dependency)):
        try:
            events = await audit_events(db, owner, tenant_id=tenant_id, limit=limit,
                                        actor_id=actor_id, action=action,
                                        request_id=request_id, before=before)
        except ValueError as exc:
            raise HTTPException(422, "invalid management audit scope/filter") from exc
        return {"owner": owner, "tenant_id": tenant_id, "events": events}

    return router


async def audit_events(db, owner, *, tenant_id, limit=50, actor_id="", action="",
                       request_id="", before: datetime | None = None,
                       entity_types=(), entity_id=""):
    """Return bounded DTOs, always scoped to a required target tenant.

    A caller exposing these DTOs must authorize that tenant's read access; this
    helper cannot be used to make an unscoped cross-tenant feed.
    """
    if (not _identifier(tenant_id, 36) or type(limit) is not int or not 1 <= limit <= 200):
        raise ValueError("tenant scope and bounded limit are required")
    if owner not in AUDIT_MODELS:
        raise ValueError("unknown management audit owner")
    model = AUDIT_MODELS[owner]
    query = select(model).where(model.tenant_id == tenant_id)
    if entity_types:
        if any(_ENTITY_TABLES.get(kind, (None,))[0] != owner for kind in entity_types):
            raise ValueError("invalid management audit entity type")
        if entity_id and not _identifier(entity_id, 36):
            raise ValueError("invalid management audit entity id")
        # Filter JSON entries BEFORE applying the feed limit. Otherwise busy
        # unrelated resources could hide an older matching entity decision.
        dialect = db.get_bind().dialect.name
        elements = (func.json_array_elements(model.operations).table_valued("value")
                    if dialect == "postgresql" else
                    func.json_each(model.operations).table_valued("key", "value"))
        value = type_coerce(elements.c.value, JSON)
        matches = select(1).select_from(elements).where(
            value["entity_type"].as_string().in_(entity_types))
        if entity_id:
            matches = matches.where(value["entity_id"].as_string() == entity_id)
        query = query.where(matches.correlate(model).exists())
    for field_name, value, width in (("actor_id", actor_id, 36), ("action", action, 128),
                                     ("request_id", request_id, 128)):
        if value:
            if not _identifier(value, width):
                raise ValueError("invalid management audit filter")
            query = query.where(getattr(model, field_name) == value)
    if before is not None:
        if before.tzinfo is not None:
            before = before.astimezone(timezone.utc).replace(tzinfo=None)
        query = query.where(model.created_at < before)
    rows = (await db.scalars(query.order_by(model.created_at.desc(), model.id.desc()).limit(limit))).all()
    return [{
        "id": row.id, "tenant_id": row.tenant_id, "actor_id": row.actor_id,
        "actor_kind": row.actor_kind, "target_owner": row.target_owner,
        "method": row.method, "action": row.action, "request_id": row.request_id,
        "operations": row.operations, "created_at": row.created_at.isoformat(),
    } for row in rows]


async def entity_audit_events(db, owner, *, tenant_id, entity_types, entity_id="", **filters):
    """Owner-local legacy DTOs; reasons stay structured in after_json."""
    rows = await audit_events(db, owner, tenant_id=tenant_id, entity_types=entity_types,
                              entity_id=entity_id, **filters)
    events = []
    for row in rows:
        decision_count = sum("entity_type" in item for item in row["operations"])
        for index, entry in enumerate(row["operations"]):
            if (entry.get("entity_type") not in entity_types
                    or (entity_id and entry.get("entity_id") != entity_id)):
                continue
            events.append({key: row[key] for key in (
                "id", "tenant_id", "actor_id", "actor_kind", "target_owner",
                "method", "request_id", "created_at")} | {
                "id": f"{row['id']}:{index}" if decision_count > 1 else row["id"],
                "audit_id": row["id"],
                "action": entry["action"], "entity_type": entry["entity_type"],
                "entity_id": entry["entity_id"], "before_json": entry["before_json"],
                "after_json": entry["after_json"], "metadata_json": {},
            })
    return events[:filters.get("limit", 50)]


async def legacy_audit_feed(db, owner, request, *, entity_types, entity_id="", tenant_id=""):
    """Fixed legacy feeds require an EXPLICIT query tenant; no header fallback."""
    params = request.query_params
    selected_type = params.get("entity_type", "")
    try:
        if any(len(params.getlist(key)) > 1 for key in (
                "tenant_id", "limit", "entity_type", "entity_id", "review_id", "post_id",
                "actor_id", "action", "request_id", "before")):
            raise ValueError("ambiguous management audit filter")
        if selected_type:
            if selected_type not in entity_types:
                raise ValueError("invalid management audit entity type")
            entity_types = (selected_type,)
        before = params.get("before", "")
        events = await entity_audit_events(
            db, owner, tenant_id=params.get("tenant_id", "") or tenant_id,
            entity_types=entity_types,
            entity_id=entity_id or params.get("review_id", "") or params.get("post_id", "")
                      or params.get("entity_id", ""),
            limit=int(params.get("limit", "50")), actor_id=params.get("actor_id", ""),
            action=params.get("action", ""), request_id=params.get("request_id", ""),
            before=datetime.fromisoformat(before.replace("Z", "+00:00")) if before else None)
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, "explicit tenant scope and valid audit filters required") from exc
    return {"events": events}
