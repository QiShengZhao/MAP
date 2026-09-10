"""Catalog search: PG tsvector + trgm, SQLite LIKE, facets, zero-result fallback.

C1-4: ``expand_query`` unions tenant synonyms (term + aliases). Without a
match the hook stays identity. Default ranking stays ``created_at`` desc
unless ``sort=relevance``.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from sqlalchemy import String, func, literal_column, or_, select

from MAPstore.backend.domain.catalog_models import Product
from MAPstore.services.shop_catalog.synonyms import load_synonym_pairs

# (key, min_inclusive, max_exclusive-or-None)
PRICE_BUCKETS: tuple[tuple[str, int, int | None], ...] = (
    ("0-1999", 0, 2000),
    ("2000-4999", 2000, 5000),
    ("5000-9999", 5000, 10000),
    ("10000+", 10000, None),
)

SUGGESTION_LIMIT = 5
TRGM_PRIMARY_MIN = 0.2
FALLBACK_MIN_RATIO = 0.35
_SUGGEST_SCAN_CAP = 200


def expand_query(
    q: str,
    synonyms: Sequence[tuple[str, Sequence[str]]] | None = None,
) -> list[str]:
    """Expand q with matching synonym groups. Unknown/empty stays identity.

    Match is trim + case-insensitive against ``term`` or any alias. Result is
    original q first, then term + aliases, case-insensitively deduped.
    """
    text_q = (q or "").strip()
    if not text_q:
        return []
    out = [text_q]
    if not synonyms:
        return out
    needle = text_q.casefold()
    seen = {needle}
    for term, aliases in synonyms:
        term_s = (term or "").strip()
        members = [term_s] if term_s else []
        for raw in aliases or []:
            alias = (raw or "").strip()
            if alias:
                members.append(alias)
        if not any(m.casefold() == needle for m in members):
            continue
        for member in members:
            key = member.casefold()
            if key in seen:
                continue
            seen.add(key)
            out.append(member)
    return out


@dataclass
class SearchOutcome:
    stmt: object
    total: int
    fallback: bool
    suggestion_rows: list = field(default_factory=list)
    did_you_mean: str | None = None
    facets: dict = field(default_factory=dict)
    relevance_order: object | None = None


def dialect_name(db) -> str:
    bind = db.get_bind()
    return bind.dialect.name


def _like_clause(terms: list[str]):
    parts = []
    for term in terms:
        kw = f"%{term.lower()}%"
        parts.append(or_(
            func.lower(Product.name).like(kw),
            func.lower(Product.description).like(kw),
            func.lower(func.cast(Product.tags, String)).like(kw),
        ))
    return or_(*parts)


def _localized_clause(terms: list[str], lang: str | None):
    """Match selected-language text without widening seller/stock/price filters."""
    from MAPstore.services.shop_common import normalize_locale
    locale = normalize_locale(lang or "en")
    canonical = {"zh-cn": "zh-CN", "zh-tw": "zh-TW"}.get(locale, locale)
    keys = list(dict.fromkeys([canonical, locale, locale.split("-")[0], "en"]))
    parts = []
    for term in terms:
        escaped = term.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        for key in keys:
            for field in (Product.names, Product.descriptions):
                parts.append(func.lower(field[key].as_string()).like(f"%{escaped}%", escape="\\"))
    return or_(*parts)


def _tsvector_clause(terms: list[str]):
    parts = []
    for term in terms:
        parts.append(
            literal_column("products.search_vector").op("@@")(
                func.plainto_tsquery("simple", term)
            )
        )
    return or_(*parts)


def _trgm_hit_clause(terms: list[str]):
    """Primary recall when tsvector misses (CJK / light typos). Counts as a hit."""
    parts = []
    for term in terms:
        kw = f"%{term.lower()}%"
        parts.append(or_(
            Product.name.op("%")(term),
            Product.description.op("%")(term),
            func.word_similarity(term, Product.name) >= TRGM_PRIMARY_MIN,
            func.lower(Product.name).like(kw),
            func.lower(Product.description).like(kw),
            func.lower(func.cast(Product.tags, String)).like(kw),
        ))
    return or_(*parts)


async def _count(db, stmt) -> int:
    n = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    return int(n or 0)


async def compute_facets(db, stmt) -> dict:
    """Aggregate category / price buckets / tags on the current filtered stmt."""
    subq = stmt.subquery()
    rows = (await db.execute(select(
        subq.c.category_id, subq.c.price_cents, subq.c.tags))).all()
    cat: dict[str, int] = {}
    buckets = {key: 0 for key, _, _ in PRICE_BUCKETS}
    tags: dict[str, int] = {}
    for category_id, price_cents, tag_list in rows:
        if category_id:
            cat[category_id] = cat.get(category_id, 0) + 1
        price = int(price_cents or 0)
        for key, lo, hi in PRICE_BUCKETS:
            if price >= lo and (hi is None or price < hi):
                buckets[key] += 1
                break
        for tag in (tag_list or []):
            if tag:
                tags[str(tag)] = tags.get(str(tag), 0) + 1
    return {
        "categories": [
            {"id": k, "count": v}
            for k, v in sorted(cat.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
        "price_buckets": [
            {"key": key, "min_cents": lo, "max_cents": hi, "count": buckets[key]}
            for key, lo, hi in PRICE_BUCKETS
        ],
        "tags": [
            {"tag": k, "count": v}
            for k, v in sorted(tags.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
    }


def _empty_facets() -> dict:
    return {
        "categories": [],
        "price_buckets": [
            {"key": key, "min_cents": lo, "max_cents": hi, "count": 0}
            for key, lo, hi in PRICE_BUCKETS
        ],
        "tags": [],
    }


def _fuzzy_score(query: str, name: str, description: str) -> float:
    q = query.lower()
    blobs = [name.lower(), (description or "").lower(), *name.lower().split()]
    return max((SequenceMatcher(None, q, b).ratio() for b in blobs if b),
               default=0.0)


def _relevance_order(dialect: str, terms: list[str]):
    q = terms[0]
    if dialect == "postgresql":
        return (
            func.ts_rank_cd(
                literal_column("products.search_vector"),
                func.plainto_tsquery("simple", q),
            ).desc(),
            Product.created_at.desc(),
        )
    prefix = f"{q.lower()}%"
    return (func.lower(Product.name).like(prefix).desc(),
            Product.created_at.desc())


async def _suggest(db, stmt, query: str, dialect: str) -> list:
    if dialect == "postgresql":
        score = func.greatest(
            func.similarity(Product.name, query),
            func.word_similarity(query, Product.name),
            func.similarity(func.coalesce(Product.description, ""), query),
        )
        rows = (await db.scalars(
            stmt.where(score >= FALLBACK_MIN_RATIO)
            .order_by(score.desc(), Product.created_at.desc())
            .limit(SUGGESTION_LIMIT)
        )).all()
        return list(rows)

    candidates = (await db.scalars(stmt.limit(_SUGGEST_SCAN_CAP))).all()
    scored = []
    for p in candidates:
        ratio = _fuzzy_score(query, p.name, p.description or "")
        if ratio >= FALLBACK_MIN_RATIO:
            scored.append((ratio, p))
    scored.sort(key=lambda item: -item[0])
    return [p for _, p in scored[:SUGGESTION_LIMIT]]


async def apply_search(db, stmt, q: str | None,
                       sort: str | None = None,
                       tenant_id: str | None = None,
                       include_facets: bool = True,
                       lang: str | None = None) -> SearchOutcome:
    """Filter ``stmt`` by q. Zero primary hits → suggestions, total stays 0."""
    pairs = await load_synonym_pairs(db, tenant_id) if tenant_id else []
    terms = expand_query(q or "", pairs)
    dialect = dialect_name(db)
    want_relevance = (sort or "").strip() == "relevance"

    if not terms:
        total = await _count(db, stmt)
        return SearchOutcome(
            stmt=stmt, total=total, fallback=False,
            facets=await compute_facets(db, stmt) if include_facets else _empty_facets(),
            relevance_order=None,
        )

    if dialect == "postgresql":
        primary = stmt.where(or_(_tsvector_clause(terms), _localized_clause(terms, lang)))
    else:
        primary = stmt.where(or_(_like_clause(terms), _localized_clause(terms, lang)))
    total = await _count(db, primary)

    if total == 0 and dialect == "postgresql":
        trgm = stmt.where(_trgm_hit_clause(terms))
        trgm_total = await _count(db, trgm)
        if trgm_total > 0:
            primary, total = trgm, trgm_total

    if total == 0:
        suggestions = await _suggest(db, stmt, terms[0], dialect)
        return SearchOutcome(
            stmt=primary, total=0, fallback=True,
            suggestion_rows=suggestions,
            did_you_mean=suggestions[0].name if suggestions else None,
            facets=await compute_facets(db, primary) if include_facets else _empty_facets(),
            relevance_order=None,
        )

    return SearchOutcome(
        stmt=primary, total=total, fallback=False,
        facets=await compute_facets(db, primary) if include_facets else _empty_facets(),
        relevance_order=_relevance_order(dialect, terms) if want_relevance else None,
    )
