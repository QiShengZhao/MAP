"""Compatibility import for the shared YunExpress carrier client.

Provider transport belongs to the ecommerce platform-services boundary so
both ERP booking and the Order-owned tracking worker can use the same signed
wire contract without importing a sibling service implementation.
"""

from MAPstore.backend.platform_services.yunexpress_client import *  # noqa: F401,F403

