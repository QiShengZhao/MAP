"""Order-local audit DTO router; mount in the Order owner app."""
from MAPstore.core.db_bindings import ORDER
from MAPstore.runtime.management_audit import management_audit_router
from MAPstore.services.shop_order.platform_admin_api import verify_internal


router = management_audit_router(ORDER, verify_internal)
