"""Commerce-owned SMTP delivery with bounded transport timeouts."""
from __future__ import annotations

import asyncio
import logging
import smtplib
import ssl
import time
from email.mime.text import MIMEText

from MAPstore.core.config import settings

log = logging.getLogger("commerce.mailer")

SMTP_TRANSACTION_TIMEOUT_SECONDS = 10.0
SMTP_REQUEST_TIMEOUT_SECONDS = 12.0


class MailNotConfigured(RuntimeError):
    """Commerce SMTP settings are missing or invalid."""


class MailDeliveryError(RuntimeError):
    """Secret-free SMTP transport failure for API callers."""


def smtp_configuration_status(*, require_admin_recipients: bool = False,
                              require_configured: bool = False
                              ) -> dict[str, str | bool]:
    """Describe Commerce mail readiness without returning credentials."""
    if settings.ENV != "production" and not require_configured:
        return {"ready": True, "reason": "not_required"}
    if not str(settings.COMMERCE_SMTP_HOST or "").strip():
        return {"ready": False, "reason": "missing_host"}
    try:
        port = int(settings.COMMERCE_SMTP_PORT)
    except (TypeError, ValueError):
        return {"ready": False, "reason": "invalid_port"}
    if port not in {465, 587}:
        return {"ready": False, "reason": "invalid_port"}
    if not str(settings.COMMERCE_SMTP_FROM or
               settings.COMMERCE_SMTP_USER or "").strip():
        return {"ready": False, "reason": "missing_sender"}
    username = bool(str(settings.COMMERCE_SMTP_USER or "").strip())
    password = bool(str(settings.COMMERCE_SMTP_PASSWORD or "").strip())
    if username != password:
        return {"ready": False, "reason": "incomplete_auth"}
    if require_admin_recipients and not str(
            settings.COMMERCE_PLATFORM_ADMIN_EMAILS or "").strip():
        return {"ready": False, "reason": "missing_admin_recipients"}
    return {"ready": True, "reason": "configured"}


def require_smtp_configuration(*, require_admin_recipients: bool = False) -> None:
    status = smtp_configuration_status(
        require_admin_recipients=require_admin_recipients)
    if not status["ready"]:
        raise MailNotConfigured(
            f"Commerce SMTP configuration invalid ({status['reason']})")


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("SMTP transaction deadline exceeded")
    return max(0.1, remaining)


class _DeadlineSMTPMixin:
    def __init__(self, *args, deadline: float, **kwargs):
        self._smtp_deadline = deadline
        super().__init__(*args, **kwargs)

    def getreply(self):
        sock = getattr(self, "sock", None)
        if sock is not None:
            sock.settimeout(_remaining(self._smtp_deadline))
        return super().getreply()


class _DeadlineSMTP(_DeadlineSMTPMixin, smtplib.SMTP):
    pass


class _DeadlineSMTPSSL(_DeadlineSMTPMixin, smtplib.SMTP_SSL):
    pass


def _build_msg(to: str, subject: str, body: str) -> MIMEText:
    if any("\r" in item or "\n" in item for item in (to, subject)):
        raise ValueError("mail recipient and subject must not contain newlines")
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = (settings.COMMERCE_SMTP_FROM
                   or settings.COMMERCE_SMTP_USER)
    msg["To"] = to
    return msg


def _send_sync(to: str, subject: str, body: str) -> None:
    msg = _build_msg(to, subject, body)
    context = ssl.create_default_context()
    deadline = time.monotonic() + SMTP_TRANSACTION_TIMEOUT_SECONDS
    if settings.COMMERCE_SMTP_PORT == 465:
        with _DeadlineSMTPSSL(
                settings.COMMERCE_SMTP_HOST, 465,
                timeout=_remaining(deadline), context=context,
                deadline=deadline) as client:
            if settings.COMMERCE_SMTP_USER:
                client.login(settings.COMMERCE_SMTP_USER,
                             settings.COMMERCE_SMTP_PASSWORD)
            client.send_message(msg)
    else:
        with _DeadlineSMTP(
                settings.COMMERCE_SMTP_HOST, 587,
                timeout=_remaining(deadline), deadline=deadline) as client:
            client.starttls(context=context)
            if settings.COMMERCE_SMTP_USER:
                client.login(settings.COMMERCE_SMTP_USER,
                             settings.COMMERCE_SMTP_PASSWORD)
            client.send_message(msg)


async def send_email(to: str, subject: str, body: str) -> None:
    require_smtp_configuration()
    try:
        await asyncio.wait_for(
            asyncio.to_thread(_send_sync, to, subject, body),
            timeout=SMTP_REQUEST_TIMEOUT_SECONDS,
        )
    except (asyncio.TimeoutError, TimeoutError) as exc:
        raise MailDeliveryError("Commerce SMTP delivery timed out") from exc
    except (smtplib.SMTPException, OSError) as exc:
        log.warning("Commerce SMTP delivery failed")
        raise MailDeliveryError("Commerce SMTP delivery failed") from exc
