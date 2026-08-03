"""短信发送（Twilio 兼容 REST API，httpx 实现）。

生产环境必须配置 TWILIO_ACCOUNT_SID/AUTH_TOKEN/FROM；未配置且非生产环境时
降级为日志输出，便于本地开发/测试（验证码可从日志或 Redis 获取）。
"""
import logging

import httpx

from app.config import settings

log = logging.getLogger("security.sms")


class SmsNotConfigured(RuntimeError):
    pass


async def send_sms(to: str, body: str) -> None:
    """向 E.164 格式手机号（如 +8613800000000）发送短信。"""
    if not settings.TWILIO_ACCOUNT_SID or not settings.TWILIO_AUTH_TOKEN:
        if settings.ENV == "production":
            raise SmsNotConfigured("SMS provider not configured")
        log.warning("SMS not configured; sms to=%s body=%r", to, body)
        return
    url = (f"https://api.twilio.com/2010-04-01/Accounts/"
           f"{settings.TWILIO_ACCOUNT_SID}/Messages.json")
    async with httpx.AsyncClient(timeout=15) as cli:
        r = await cli.post(
            url,
            auth=(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN),
            data={"To": to, "From": settings.TWILIO_FROM, "Body": body},
        )
        if r.status_code >= 300:
            log.warning("sms send failed to=%s status=%s body=%s",
                        to, r.status_code, r.text[:200])
            r.raise_for_status()
