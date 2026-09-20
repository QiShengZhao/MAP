"""全店认证声明体检：找出文案声称 CE/FCC/UN38.3 等但没有证书落库的商品。

上架接口的守卫只在保存时生效，已经在库里的历史商品不会被它拦下来——
issue #44 的验收要求是「全店无无证书支撑的认证声明」，所以需要这个离线扫描。
多语言 names / descriptions 一并检查：19 个语种的译文里同样写着 CE/FCC 认证。

    cd backend && python scripts/audit_cert_claims.py          # 只报告
    cd backend && python scripts/audit_cert_claims.py --fix    # 顺带下架违规商品

--fix 只做「下架」这一件安全的事：删改文案是运营的判断，脚本不替它决定；
拿到工厂证书后在管理端补录证书，商品即可重新上架。
"""
import asyncio
import sys

from sqlalchemy import select

from MAPstore.backend.domain.catalog_models import Product
from MAPstore.services.shop_catalog.compliance import (
    CERT_CLAIM_RULES, normalize_cert_type)
from thor_platform.db import SessionLocal


def _texts(p: Product) -> dict[str, str]:
    """英文主档 + 各语种译文，逐条单独定位，方便运营知道改哪一版。"""
    out = {"en": f"{p.name or ''}\n{p.description or ''}"}
    for field in ("names", "descriptions"):
        for lang, value in (getattr(p, field, None) or {}).items():
            out[lang] = f"{out.get(lang, '')}\n{value or ''}"
    return out


def claims_without_certificate(p: Product) -> dict[str, list[str]]:
    held = {normalize_cert_type(c.get("type")) for c in (p.certifications or [])
            if isinstance(c, dict) and c.get("type")}
    found: dict[str, list[str]] = {}
    for lang, text in _texts(p).items():
        missing = [claim for claim, pat in CERT_CLAIM_RULES
                   if pat.search(text) and claim not in held]
        if missing:
            found[lang] = missing
    return found


async def main(fix: bool = False) -> int:
    async with SessionLocal() as db:
        products = (await db.scalars(
            select(Product).order_by(Product.created_at))).all()
        offenders = [(p, c) for p in products
                     if (c := claims_without_certificate(p))]

        print(f"扫描 {len(products)} 件商品，发现 {len(offenders)} 件无证书声明")
        for p, langs in offenders:
            marks = sorted({m for ms in langs.values() for m in ms})
            state = "在售" if p.active else "已下架"
            print(f"  [{state}] {p.id}  {p.name}")
            print(f"      缺证书标志：{', '.join(marks)}")
            print(f"      涉及语种：{', '.join(sorted(langs))}")

        if fix:
            listed = [p for p, _ in offenders if p.active]
            for p in listed:
                p.active = False
            await db.commit()
            print(f"已下架 {len(listed)} 件在售违规商品；"
                  f"补录证书或清理文案后可重新上架")

        return 1 if offenders else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main("--fix" in sys.argv)))
