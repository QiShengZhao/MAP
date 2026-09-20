"""Shared, immediately effective access-denial markers.

JWTs are intentionally stateless so shop services can authenticate without a
platform database connection.  These Redis keys add the small piece of mutable
state needed to revoke a disabled account or platform-admin privilege before
the JWT naturally expires.  They have no expiry: the matching platform action
is responsible for clearing the marker when access is restored.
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


async def deny_user(redis, user_id: str) -> None:
    await redis.set(user_deny_key(str(user_id)), "1")


async def allow_user(redis, user_id: str) -> None:
    await redis.delete(user_deny_key(str(user_id)))


async def deny_platform_admin(redis, user_id: str) -> None:
    await redis.set(platform_admin_deny_key(str(user_id)), "1")


async def allow_platform_admin(redis, user_id: str) -> None:
    await redis.delete(platform_admin_deny_key(str(user_id)))
