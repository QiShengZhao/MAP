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
    if not settings.SMTP_HOST:
        if settings.ENV == "production":
            raise MailNotConfigured("SMTP_HOST not configured")
        log.warning("SMTP not configured; mail to=%s subject=%r body=%r",
                    to, subject, body)
        return
    await asyncio.to_thread(_send_sync, to, subject, body)
