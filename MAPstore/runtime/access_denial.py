"""Commerce reader for the shared live access-denial marker protocol.

Thor identity remains the marker writer until authority migration is approved;
Commerce owns only these runtime checks and preserves the Redis wire keys.
"""
from __future__ import annotations


def user_deny_key(user_id: str) -> str:
    return f"auth:deny:user:{user_id}"


def platform_admin_deny_key(user_id: str) -> str:
    return f"auth:deny:padm:{user_id}"


async def is_user_denied(redis, user_id: str) -> bool:
    return bool(await redis.exists(user_deny_key(str(user_id))))


async def is_platform_admin_denied(redis, user_id: str) -> bool:
    return bool(await redis.exists(platform_admin_deny_key(str(user_id))))
