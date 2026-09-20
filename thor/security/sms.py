"""短信发送（多通道：unisms 合一短信 / twilio）。

通道选择：SMS_PROVIDER 显式指定；留空时按已配置凭证自动选择
（UNISMS_ACCESS_KEY_ID → unisms；TWILIO_ACCOUNT_SID → twilio）。
均未配置且生产环境时抛 SmsNotConfigured；非生产环境降级为日志输出。
"""
import logging

import httpx

from thor_platform.config import settings

log = logging.getLogger("security.sms")


class SmsNotConfigured(RuntimeError):
    pass


def active_provider() -> str:
    """返回当前生效的短信通道名；未配置任何通道返回空串。"""
    p = (settings.SMS_PROVIDER or "").strip().lower()
    if p:
        return p
    if settings.UNISMS_ACCESS_KEY_ID:
        return "unisms"
    if settings.TWILIO_ACCOUNT_SID and settings.TWILIO_AUTH_TOKEN:
        return "twilio"
    return ""


async def _send_unisms(to: str, body: str) -> None:
    # 国内号去 +86 前缀（uni.apistd.com 国内号用 11 位裸号）；国际号保留 E.164
    target = to[3:] if to.startswith("+86") and len(to) == 14 else to
    url = ("https://uni.apistd.com/?action=sms.message.send"
           f"&accessKeyId={settings.UNISMS_ACCESS_KEY_ID}")
    async with httpx.AsyncClient(timeout=15) as cli:
        r = await cli.post(url, json={
            "to": target,
            "signature": settings.UNISMS_SIGNATURE,
            "content": body,
        })
        d = {}
        try:
            d = r.json()
        except Exception:  # noqa: BLE001
            pass
        if r.status_code != 200 or str(d.get("code")) != "0":
            log.warning("unisms send failed to=%s status=%s code=%s msg=%s",
                        to, r.status_code, d.get("code"), d.get("message"))
            raise RuntimeError(f"unisms error: {d.get('message') or r.status_code}")


async def _send_twilio(to: str, body: str) -> None:
    url = (f"https://api.twilio.com/2010-04-01/Accounts/"
           f"{settings.TWILIO_ACCOUNT_SID}/Messages.json")
    async with httpx.AsyncClient(timeout=15) as cli:
        r = await cli.post(
            url,
            auth=(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN),
            data={"To": to, "From": settings.TWILIO_FROM, "Body": body},
        )
        if r.status_code >= 300:
            log.warning("twilio send failed to=%s status=%s body=%s",
                        to, r.status_code, r.text[:200])
            r.raise_for_status()


async def send_sms(to: str, body: str) -> None:
    """向 E.164 格式手机号（如 +8613800000000）发送短信。"""
    provider = active_provider()
    if not provider:
        if settings.ENV == "production":
            raise SmsNotConfigured("SMS provider not configured")
        log.warning("SMS not configured; sms to=%s body=%r", to, body)
        return
    if provider == "unisms":
        await _send_unisms(to, body)
    elif provider == "twilio":
        await _send_twilio(to, body)
    else:
        raise SmsNotConfigured(f"unknown SMS_PROVIDER: {provider}")
