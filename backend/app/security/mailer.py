"""邮件发送（SMTP，标准库实现）。

生产环境必须配置 SMTP_HOST；未配置且非生产环境时降级为日志输出，
便于本地开发/测试（验证码可从日志或 Redis 获取）。
"""
import asyncio
import logging
import smtplib
import ssl
from email.mime.text import MIMEText

from app.config import settings

log = logging.getLogger("security.mailer")


class MailNotConfigured(RuntimeError):
    pass


def smtp_configuration_status(*, require_admin_recipients: bool = False) -> dict[str, str | bool]:
    """Return a secret-free readiness result for transactional mail.

    Production must never turn a missing mail transport into a successful
    checkout.  Keep the result deliberately limited to stable reason codes:
    host names, usernames, recipients, and passwords must not leak through a
    health endpoint or a release log.
    """
    if settings.ENV != "production":
        return {"ready": True, "reason": "not_required"}
    if not str(settings.SMTP_HOST or "").strip():
        return {"ready": False, "reason": "missing_host"}
    try:
        port = int(settings.SMTP_PORT)
    except (TypeError, ValueError):
        return {"ready": False, "reason": "invalid_port"}
    if not 1 <= port <= 65535:
        return {"ready": False, "reason": "invalid_port"}
    sender = str(settings.SMTP_FROM or settings.SMTP_USER or "").strip()
    if not sender:
        return {"ready": False, "reason": "missing_sender"}
    user = bool(str(settings.SMTP_USER or "").strip())
    password = bool(str(settings.SMTP_PASSWORD or "").strip())
    if user != password:
        return {"ready": False, "reason": "incomplete_auth"}
    if require_admin_recipients and not str(
            getattr(settings, "PLATFORM_ADMIN_EMAILS", "") or "").strip():
        return {"ready": False, "reason": "missing_admin_recipients"}
    return {"ready": True, "reason": "configured"}


def require_smtp_configuration(*, require_admin_recipients: bool = False) -> None:
    """Fail closed with a non-sensitive error when production mail is absent."""
    status = smtp_configuration_status(
        require_admin_recipients=require_admin_recipients)
    if not status["ready"]:
        raise MailNotConfigured(
            f"SMTP configuration invalid ({status['reason']})")


def _build_msg(to: str, subject: str, body: str) -> MIMEText:
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = settings.SMTP_FROM or settings.SMTP_USER
    msg["To"] = to
    return msg


def _send_sync(to: str, subject: str, body: str) -> None:
    msg = _build_msg(to, subject, body)
    ctx = ssl.create_default_context()
    if settings.SMTP_PORT == 465:
        with smtplib.SMTP_SSL(settings.SMTP_HOST, 465, timeout=15,
                              context=ctx) as s:
            if settings.SMTP_USER:
                s.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            s.send_message(msg)
    else:  # 587 STARTTLS
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT,
                          timeout=15) as s:
            s.starttls(context=ctx)
            if settings.SMTP_USER:
                s.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            s.send_message(msg)


async def send_email(to: str, subject: str, body: str) -> None:
    if settings.ENV == "production":
        require_smtp_configuration()
    elif not settings.SMTP_HOST:
        log.warning("SMTP not configured; mail to=%s subject=%r body=%r",
                    to, subject, body)
        return
    await asyncio.to_thread(_send_sync, to, subject, body)
