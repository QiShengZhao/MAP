"""Dependency readiness shared by independently deployed API processes."""
from __future__ import annotations

import logging

from fastapi import HTTPException
from sqlalchemy import text

from thor_platform.db import session_maker
from thor_platform.redis_client import get_redis


log = logging.getLogger("infra.readiness")


async def check_readiness(
        db_name: str, *, require_smtp: bool = False,
        require_admin_recipients: bool = False) -> dict[str, bool]:
    """Verify the service's own database and shared revocation/cache Redis.

    The response deliberately hides exception details.  Operators get the
    underlying failure in service logs while unauthenticated probes only learn
    that the instance must not receive traffic.
    """
    try:
        async with session_maker(db_name)() as db:
            await db.execute(text("SELECT 1"))
        redis = await get_redis()
        await redis.ping()
    except Exception as exc:
        log.warning("readiness dependency check failed for %s: %s",
                    db_name, exc)
        raise HTTPException(503, "dependencies unavailable") from exc
    if require_smtp:
        # Do not expose host/user/recipient/secret values.  The stable reason
        # code is enough for an operator and for release automation to identify
        # the blocker while keeping the public probe non-sensitive.
        from thor.security.mailer import smtp_configuration_status
        status = smtp_configuration_status(
            require_admin_recipients=require_admin_recipients)
        if not status["ready"]:
            reason = str(status["reason"])
            log.error("readiness notification dependency failed for %s: "
                      "component=smtp reason=%s", db_name, reason)
            raise HTTPException(
                503,
                {"error": "notifications unavailable",
                 "component": "smtp",
                 "status": reason,
                 "release_blocker": "smtp_configuration"},
            )
    return {"ok": True}
