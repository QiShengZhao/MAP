"""Catalog-local audit DTO router; mount in the Catalog owner app."""
from MAPstore.core.db_bindings import CATALOG
from MAPstore.runtime.management_audit import management_audit_router
from MAPstore.services.shop_catalog.platform_admin_api import verify_internal


router = management_audit_router(CATALOG, verify_internal)
