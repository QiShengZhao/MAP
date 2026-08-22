"""租户搜索同义词的服务层（C1-4）。

ERP HTTP 只做薄封装；程序化写入走这里，禁止 UI 直写表。
"""
from __future__ import annotations

from sqlalchemy import func, select

from MAPstore.backend.domain.catalog_models import ShopSearchSynonym


def _clean_term(term: str) -> str:
    return (term or "").strip()


def _clean_aliases(aliases: list[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in aliases or []:
        alias = (raw or "").strip()
        if not alias:
            continue
        key = alias.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(alias)
    return out


async def load_synonym_pairs(db, tenant_id: str) -> list[tuple[str, list[str]]]:
    if not tenant_id:
        return []
    rows = (await db.scalars(
        select(ShopSearchSynonym).where(
            ShopSearchSynonym.tenant_id == tenant_id)
    )).all()
    return [(row.term, list(row.aliases or [])) for row in rows]


async def list_synonyms(db, *, tenant_id: str) -> list[ShopSearchSynonym]:
    rows = (await db.scalars(
        select(ShopSearchSynonym)
        .where(ShopSearchSynonym.tenant_id == tenant_id)
        .order_by(ShopSearchSynonym.created_at.desc())
    )).all()
    return list(rows)


async def upsert_synonym(db, *, tenant_id: str, term: str,
                         aliases: list[str] | None = None) -> ShopSearchSynonym:
    cleaned_term = _clean_term(term)
    if not cleaned_term:
        raise ValueError("term is required")
    cleaned_aliases = _clean_aliases(aliases)
    existing = await db.scalar(
        select(ShopSearchSynonym).where(
            ShopSearchSynonym.tenant_id == tenant_id,
            func.lower(ShopSearchSynonym.term) == cleaned_term.lower(),
        )
    )
    if existing:
        existing.aliases = cleaned_aliases
        await db.flush()
        return existing
    row = ShopSearchSynonym(
        tenant_id=tenant_id, term=cleaned_term, aliases=cleaned_aliases)
    db.add(row)
    await db.flush()
    return row


async def delete_synonym(db, *, tenant_id: str, synonym_id: str) -> bool:
    row = await db.scalar(
        select(ShopSearchSynonym).where(
            ShopSearchSynonym.id == synonym_id,
            ShopSearchSynonym.tenant_id == tenant_id,
        )
    )
    if not row:
        return False
    await db.delete(row)
    await db.flush()
    return True
