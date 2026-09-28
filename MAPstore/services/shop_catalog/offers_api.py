"""Curated exact-model offer comparison; never infer identity from titles."""
import hashlib
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, func

from MAPstore.core.database import get_db_for, set_tenant_context
from MAPstore.core.db_bindings import CATALOG
from MAPstore.runtime.commerce_authority_client import commerce_authority_client as platform_client
from MAPstore.runtime.auth import AuthContext, get_auth
from MAPstore.backend.domain.catalog_models import (
    Product, ProductVariant, MarketplaceProduct, MarketplaceOffer,
    MarketplaceOfferAudit, MarketplaceIdentityLinkAudit,
)
from MAPstore.backend.domain.c4_product_model import ProductAttribute, ShopAttributeDef
from MAPstore.services.shop_common import platform_tenant_id, resolve_shop_id, _variant_price

router = APIRouter(prefix='/v1/shop/marketplace', tags=['marketplace-offers'])
get_db = get_db_for(CATALOG)


async def curator(auth: AuthContext = Depends(get_auth)):
    if not auth.is_platform_admin:
        raise HTTPException(403, 'platform catalog curator required')
    return auth


class MasterIn(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    brand: str = Field(default='', max_length=128)
    model: str = Field(default='', max_length=128)
    specification: str = Field(min_length=1, max_length=4000)


class OfferIn(BaseModel):
    catalog_product_id: str = Field(min_length=1, max_length=36)
    shop: str = Field(min_length=1, max_length=128)
    product_id: str = Field(min_length=1, max_length=36)
    variant_id: str = Field(default='', max_length=36)
    condition: Literal['new', 'used', 'refurbished'] = 'new'
    identity_hash: str = Field(pattern='^[a-f0-9]{64}$')
    reason: str = Field(min_length=1, max_length=1000)


class RevokeIn(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)


class OfferBatchIn(BaseModel):
    offer_ids: list[str] = Field(min_length=1, max_length=100)


MatchBasis = Literal['gtin', 'brand_mpn', 'platform_binding']


class IdentityLinkMergeIn(BaseModel):
    offer_id: str = Field(min_length=1, max_length=36)
    catalog_product_id: str = Field(min_length=1, max_length=36)
    expected_version: int = Field(ge=1)
    match_basis: MatchBasis
    match_evidence: dict = Field(min_length=1)
    reason: str = Field(min_length=1, max_length=1000)


class IdentityLinkUnmergeIn(BaseModel):
    expected_version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=1000)


def master_public(master):
    return {key: getattr(master, key) for key in ('id', 'title', 'brand', 'model', 'specification', 'active')}


def source_quality(facts: dict | None) -> dict:
    """Expose data completeness without inventing product facts."""
    facts = facts or {}
    required = ('name', 'description', 'image_url', 'category_id', 'product_kind')
    missing = [key for key in required if not facts.get(key)]
    variant = facts.get('variant')
    if variant is not None and not variant.get('sku'):
        missing.append('variant.sku')
    total = len(required) + (1 if variant is not None else 0)
    return {
        'complete': not missing,
        'missing': missing,
        'score': total - len(missing),
        'total': total,
    }


def offer_public(offer):
    data = {key: getattr(offer, key) for key in (
        'id', 'catalog_product_id', 'seller_tenant_id', 'product_id',
        'variant_id', 'condition', 'active', 'reviewed_by', 'reviewed_at',
    )}
    data['source_quality'] = source_quality(offer.source_snapshot)
    data['match_basis'] = offer.match_basis
    data['match_evidence'] = offer.match_evidence or {}
    data['version'] = offer.version
    return data


def audit_public(row):
    return {key: getattr(row, key) for key in (
        'id', 'offer_id', 'action', 'reason', 'catalog_product_id',
        'previous_catalog_product_id', 'seller_tenant_id', 'product_id',
        'variant_id', 'condition', 'identity_hash', 'source_snapshot',
        'reviewed_by', 'created_at',
    )}


def record_offer_audit(db, *, offer, action: str, reason: str,
                       previous_catalog_product_id: str = ''):
    db.add(MarketplaceOfferAudit(
        tenant_id=offer.tenant_id,
        offer_id=offer.id,
        action=action,
        reason=reason,
        catalog_product_id=offer.catalog_product_id,
        previous_catalog_product_id=previous_catalog_product_id,
        seller_tenant_id=offer.seller_tenant_id,
        product_id=offer.product_id,
        variant_id=offer.variant_id,
        condition=offer.condition,
        identity_hash=offer.identity_hash,
        source_snapshot=offer.source_snapshot or {},
        reviewed_by=offer.reviewed_by,
    ))


async def identity_facts(db, product, variant):
    attrs = (await db.execute(select(ProductAttribute.attribute_def_id,
        ProductAttribute.value_json, ShopAttributeDef.key, ShopAttributeDef.kind,
        ShopAttributeDef.options).join(ShopAttributeDef,
        (ShopAttributeDef.id == ProductAttribute.attribute_def_id) &
        (ShopAttributeDef.tenant_id == ProductAttribute.tenant_id)).where(
        ProductAttribute.tenant_id == product.tenant_id,
        ProductAttribute.product_id == product.id).order_by(ProductAttribute.attribute_def_id))).all()
    facts = {key: getattr(product, key) for key in (
        'name', 'description', 'names', 'descriptions', 'image_url', 'category_id',
        'option_names', 'product_kind', 'weight_g')}
    facts['attributes'] = [dict(zip(('definition_id','value','key','kind','options'), row)) for row in attrs]
    facts['variant'] = {key: getattr(variant, key) for key in ('id', 'sku', 'barcode', 'options', 'weight_g')} if variant else None
    return facts


def identity_digest(facts):
    return hashlib.sha256(json.dumps(facts, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


async def identity(db, product, variant):
    return identity_digest(await identity_facts(db, product, variant))


def _fact_text(value):
    if isinstance(value, dict):
        for key in ('value', 'text', 'label', 'name'):
            if key in value:
                return _fact_text(value[key])
        return ''
    if isinstance(value, list):
        return ','.join(filter(None, (_fact_text(item) for item in value)))
    return str(value).strip() if value is not None else ''


def _attribute_value(facts: dict, key: str) -> str:
    for item in facts.get('attributes', []):
        if str(item.get('key') or '').strip().casefold() == key:
            return _fact_text(item.get('value'))
    return ''


def match_signature(basis: str, evidence: dict) -> str:
    """Stable comparison key for already reviewed evidence, never a title."""
    if basis == 'gtin':
        return ''.join(ch for ch in str(evidence.get('gtin') or '') if ch.isdigit())
    if basis == 'brand_mpn':
        return '|'.join(str(evidence.get(key) or '').strip().casefold()
                        for key in ('brand', 'mpn'))
    if basis == 'platform_binding':
        return str(evidence.get('binding_id') or '').strip().casefold()
    return ''


def validate_match_evidence(facts: dict, *, basis: str, evidence: dict,
                            catalog_product_id: str) -> str:
    if not isinstance(evidence, dict):
        raise HTTPException(422, 'same-item evidence object required')
    if basis == 'gtin':
        supplied = match_signature(basis, evidence)
        if len(supplied) not in (8, 12, 13, 14):
            raise HTTPException(422, 'GTIN evidence must be 8, 12, 13 or 14 digits')
        actual = ''.join(ch for ch in str((facts.get('variant') or {}).get('barcode') or '') if ch.isdigit())
        actual = actual or ''.join(ch for ch in _attribute_value(facts, 'gtin') if ch.isdigit())
        if not actual or actual != supplied:
            raise HTTPException(409, 'GTIN evidence does not match the current exact SKU')
    elif basis == 'brand_mpn':
        brand = str(evidence.get('brand') or '').strip()
        mpn = str(evidence.get('mpn') or '').strip()
        if not brand or not mpn:
            raise HTTPException(422, 'brand and MPN evidence are required')
        if brand.casefold() != _attribute_value(facts, 'brand').casefold() or mpn.casefold() != _attribute_value(facts, 'mpn').casefold():
            raise HTTPException(409, 'brand/MPN evidence does not match current catalog facts')
    elif basis == 'platform_binding':
        binding_id = str(evidence.get('binding_id') or '').strip()
        note = str(evidence.get('review_note') or '').strip()
        target = str(evidence.get('target_master_id') or '').strip()
        if not binding_id or not note or target != catalog_product_id:
            raise HTTPException(422, 'manual binding evidence requires binding_id, target_master_id and review_note')
    else:
        raise HTTPException(422, 'unsupported same-item evidence basis')
    signature = match_signature(basis, evidence)
    if not signature:
        raise HTTPException(422, 'same-item evidence has no stable identity')
    return signature


async def exact_sku(db, seller_id, product_id, variant_id):
    await set_tenant_context(db, seller_id)
    p = await db.scalar(select(Product).where(Product.id == product_id, Product.tenant_id == seller_id, Product.active.is_(True)))
    if not p or p.product_kind != 'simple':
        raise HTTPException(404, 'active simple product required')
    variants = list((await db.scalars(select(ProductVariant).where(
        ProductVariant.tenant_id == seller_id, ProductVariant.product_id == p.id,
        ProductVariant.active.is_(True)))).all())
    v = next((row for row in variants if row.id == variant_id), None)
    if (variants and not v) or (variant_id and not v):
        raise HTTPException(422, 'select an active exact variant')
    return p, v


@router.get('/admin/products')
async def admin_products(auth=Depends(curator), db=Depends(get_db)):
    tid = await platform_tenant_id(db)
    await set_tenant_context(db, tid)
    rows = (await db.scalars(select(MarketplaceProduct).where(MarketplaceProduct.tenant_id == tid).order_by(MarketplaceProduct.created_at.desc()))).all()
    offers = (await db.scalars(select(MarketplaceOffer).where(MarketplaceOffer.tenant_id == tid))).all()
    return {'products': [master_public(p) for p in rows], 'offers': [offer_public(o) for o in offers]}


@router.get('/admin/offers')
async def admin_offers(page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=100),
                       active: bool | None = Query(None), auth=Depends(curator), db=Depends(get_db)):
    """Paginated curator queue; no bulk, cross-tenant source reads."""
    tid = await platform_tenant_id(db)
    await set_tenant_context(db, tid)
    stmt = select(MarketplaceOffer).where(MarketplaceOffer.tenant_id == tid)
    if active is not None:
        stmt = stmt.where(MarketplaceOffer.active.is_(active))
    total = int(await db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    rows = list((await db.scalars(stmt.order_by(MarketplaceOffer.reviewed_at.desc(), MarketplaceOffer.id.desc())
                                  .offset((page - 1) * page_size).limit(page_size))).all())
    return {'offers': [offer_public(row) for row in rows], 'total': total,
            'page': page, 'page_size': page_size}


@router.get('/admin/offers/{offer_id}/history')
async def offer_history(offer_id: str, page: int = Query(1, ge=1),
                        page_size: int = Query(50, ge=1, le=100),
                        auth=Depends(curator), db=Depends(get_db)):
    tid = await platform_tenant_id(db)
    await set_tenant_context(db, tid)
    offer = await db.scalar(select(MarketplaceOffer).where(
        MarketplaceOffer.id == offer_id, MarketplaceOffer.tenant_id == tid))
    if offer is None:
        raise HTTPException(404, 'offer not found')
    stmt = select(MarketplaceOfferAudit).where(
        MarketplaceOfferAudit.tenant_id == tid,
        MarketplaceOfferAudit.offer_id == offer_id,
    )
    total = int(await db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    rows = list((await db.scalars(stmt.order_by(MarketplaceOfferAudit.created_at.desc(), MarketplaceOfferAudit.id.desc())
                                  .offset((page - 1) * page_size).limit(page_size))).all())
    return {'history': [audit_public(row) for row in rows], 'total': total,
            'page': page, 'page_size': page_size}


@router.post('/admin/products')
async def create_master(body: MasterIn, auth=Depends(curator), db=Depends(get_db)):
    if not body.title.strip() or not body.specification.strip():
        raise HTTPException(422, 'title and exact specification required')
    tid = await platform_tenant_id(db)
    await set_tenant_context(db, tid)
    row = MarketplaceProduct(tenant_id=tid, created_by=auth.user_id, **body.model_dump())
    db.add(row)
    await db.commit()
    return master_public(row)


@router.get('/admin/source')
async def source_snapshot(shop: str, product_id: str, variant_id: str = '', auth=Depends(curator), db=Depends(get_db)):
    seller = await resolve_shop_id(db, shop)
    p, v = await exact_sku(db, seller, product_id, variant_id)
    facts = await identity_facts(db, p, v)
    return {'identity_hash': identity_digest(facts), 'identity_facts': facts,
            'name': facts['name'], 'description': facts['description'],
            'attributes': facts['attributes'], 'variant': facts['variant']}



@router.post('/admin/offers')
async def approve_offer(body: OfferIn, auth=Depends(curator), db=Depends(get_db)):
    reason = body.reason.strip()
    if not reason:
        raise HTTPException(422, 'approval reason required')
    # Resolve current active merchant, validate ownership and an exact SKU.
    seller = await resolve_shop_id(db, body.shop)
    current_shop = await platform_client.seller_shop_by_tenant(seller, db=db)
    if current_shop.get('status') != 'active':
        raise HTTPException(404, 'active merchant required')
    p, v = await exact_sku(db, seller, body.product_id, body.variant_id)
    facts = await identity_facts(db, p, v)
    fingerprint = identity_digest(facts)
    if fingerprint != body.identity_hash:
        raise HTTPException(409, "product identity changed; load and review current facts")
    tid = await platform_tenant_id(db)
    await set_tenant_context(db, tid)
    master = await db.scalar(select(MarketplaceProduct).where(MarketplaceProduct.id == body.catalog_product_id,
        MarketplaceProduct.tenant_id == tid, MarketplaceProduct.active.is_(True)).with_for_update())
    if not master:
        raise HTTPException(404, 'active canonical product not found')
    row = await db.scalar(select(MarketplaceOffer).where(MarketplaceOffer.tenant_id == tid,
        MarketplaceOffer.seller_tenant_id == seller, MarketplaceOffer.product_id == p.id,
        MarketplaceOffer.variant_id == body.variant_id).with_for_update())
    if not row:
        row = MarketplaceOffer(tenant_id=tid, seller_tenant_id=seller, product_id=p.id, variant_id=body.variant_id)
        db.add(row)
        action = 'approved'
        previous_catalog_product_id = ''
    else:
        previous_catalog_product_id = row.catalog_product_id
        action = 'reassigned' if previous_catalog_product_id != master.id else 'reapproved'
    # Same identity reassignment is an explicit curator action, with a new audit stamp.
    from MAPstore.core.db_base import now
    row.catalog_product_id = master.id
    row.condition = body.condition
    row.identity_hash = fingerprint
    row.source_snapshot = facts
    row.reviewed_by = auth.user_id
    row.reviewed_at = now()
    # Column defaults are materialized on flush. The audit row must never be
    # inserted with a null offer_id when this is the first approval.
    await db.flush()
    record_offer_audit(db, offer=row, action=action, reason=reason,
                       previous_catalog_product_id=previous_catalog_product_id)
    row.active = True
    from sqlalchemy.exc import IntegrityError
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, 'offer association changed; reload and retry') from exc
    return {'id': row.id, 'active': True}


async def _revoke_offer(offer_id: str, *, reason: str, auth, db):
    tid = await platform_tenant_id(db)
    await set_tenant_context(db, tid)
    row = await db.scalar(select(MarketplaceOffer).where(MarketplaceOffer.id == offer_id, MarketplaceOffer.tenant_id == tid).with_for_update())
    if not row:
        raise HTTPException(404, 'offer not found')
    row.active = False
    row.reviewed_by = auth.user_id
    from MAPstore.core.db_base import now
    row.reviewed_at = now()
    record_offer_audit(db, offer=row, action='revoked', reason=reason)
    await db.commit()
    return {'ok': True}


@router.post('/admin/offers/{offer_id}/revoke')
async def revoke_offer_with_reason(offer_id: str, body: RevokeIn,
                                    auth=Depends(curator), db=Depends(get_db)):
    reason = body.reason.strip()
    if not reason:
        raise HTTPException(422, 'revoke reason required')
    return await _revoke_offer(offer_id, reason=reason, auth=auth, db=db)


@router.delete('/admin/offers/{offer_id}')
async def revoke_offer(offer_id: str, reason: str = Query('', max_length=1000),
                       auth=Depends(curator), db=Depends(get_db)):
    # Kept for the released frontend. New governance callers must use the
    # explicit reason endpoint; a legacy action remains auditable as such.
    return await _revoke_offer(
        offer_id,
        reason=reason.strip() or 'legacy revoke endpoint; no reason supplied',
        auth=auth,
        db=db,
    )


@router.post('/admin/offers/validate')
async def validate_offers(body: OfferBatchIn, auth=Depends(curator), db=Depends(get_db)):
    """Validate up to 100 existing offers without changing their state."""
    tid = await platform_tenant_id(db)
    await set_tenant_context(db, tid)
    rows = list((await db.scalars(select(MarketplaceOffer).where(
        MarketplaceOffer.tenant_id == tid,
        MarketplaceOffer.id.in_(list(dict.fromkeys(body.offer_ids))),
    ))).all())
    by_id = {row.id: row for row in rows}
    shops = {shop['tenant_id']: shop for shop in await platform_client.list_active_seller_shops(db)
             if shop.get('status') == 'active' and shop.get('tenant_id')}
    results = []
    for offer_id in body.offer_ids:
        row = by_id.get(offer_id)
        if row is None:
            results.append({'offer_id': offer_id, 'valid': False, 'issues': ['offer_not_found']})
            continue
        issues = []
        if not row.active:
            issues.append('offer_inactive')
        if row.seller_tenant_id not in shops:
            issues.append('merchant_not_active')
        try:
            product, variant = await exact_sku(
                db, row.seller_tenant_id, row.product_id, row.variant_id)
        except HTTPException as exc:
            product = variant = None
            issues.append('source_sku_unavailable' if exc.status_code in (404, 422) else 'source_unavailable')
        if product is not None and await identity(db, product, variant) != row.identity_hash:
            issues.append('identity_changed')
        results.append({'offer_id': offer_id, 'valid': not issues, 'issues': issues,
                        'source_quality': source_quality(row.source_snapshot)})
    return {'results': results}


def _identity_link_snapshot(row) -> dict:
    return {
        'active': bool(row.active),
        'catalog_product_id': row.catalog_product_id,
        'seller_tenant_id': row.seller_tenant_id,
        'product_id': row.product_id,
        'variant_id': row.variant_id,
        'identity_hash': row.identity_hash,
        'match_basis': row.match_basis,
        'match_evidence': row.match_evidence or {},
        'version': row.version,
        'source_snapshot': row.source_snapshot or {},
    }


def _identity_link_public(row, masters: dict, shops: dict) -> dict:
    data = offer_public(row)
    data.update({
        'master': master_public(masters[row.catalog_product_id])
                  if row.catalog_product_id in masters else None,
        'shop': shops.get(row.seller_tenant_id, {}).get('store_slug', ''),
        'seller_name': shops.get(row.seller_tenant_id, {}).get('store_name', ''),
    })
    return data


@router.get('/admin/identity-links')
async def identity_links(auth=Depends(curator), db=Depends(get_db)):
    """Current evidence-backed identity links for the platform ERP queue.

    This is a current-state view; approval history remains on the existing
    Offer history endpoint and is not copied into this governance surface.
    """
    tid = await platform_tenant_id(db)
    await set_tenant_context(db, tid)
    masters = {row.id: row for row in (await db.scalars(
        select(MarketplaceProduct).where(MarketplaceProduct.tenant_id == tid,
                                         MarketplaceProduct.active.is_(True)))).all()}
    rows = list((await db.scalars(select(MarketplaceOffer).where(
        MarketplaceOffer.tenant_id == tid).order_by(MarketplaceOffer.reviewed_at.desc(),
                                                     MarketplaceOffer.id.desc()))).all())
    shops = {item.get('tenant_id'): item for item in
             await platform_client.list_active_seller_shops(db)
             if item.get('tenant_id')}
    return {'masters': [master_public(row) for row in masters.values()],
            'offers': [_identity_link_public(row, masters, shops) for row in rows]}


@router.get('/admin/identity-links/{offer_id}/history')
async def identity_link_history(offer_id: str, auth=Depends(curator), db=Depends(get_db)):
    tid = await platform_tenant_id(db)
    await set_tenant_context(db, tid)
    rows = list((await db.scalars(select(MarketplaceIdentityLinkAudit).where(
        MarketplaceIdentityLinkAudit.tenant_id == tid,
        MarketplaceIdentityLinkAudit.offer_id == offer_id).order_by(
            MarketplaceIdentityLinkAudit.created_at.desc(),
            MarketplaceIdentityLinkAudit.id.desc()))).all())
    return {'history': [{key: getattr(row, key) for key in (
        'id', 'offer_id', 'action', 'reason', 'match_basis', 'match_evidence',
        'catalog_product_id', 'previous_catalog_product_id', 'seller_tenant_id',
        'product_id', 'variant_id', 'before_snapshot', 'after_snapshot',
        'expected_version', 'resulting_version', 'reviewed_by', 'created_at')}
                       for row in rows]}


@router.post('/admin/identity-links/merge')
async def merge_identity_link(body: IdentityLinkMergeIn,
                              auth=Depends(curator), db=Depends(get_db)):
    """Bind one exact seller SKU to a master using explicit evidence."""
    tid = await platform_tenant_id(db)
    await set_tenant_context(db, tid)
    row = await db.scalar(select(MarketplaceOffer).where(
        MarketplaceOffer.id == body.offer_id,
        MarketplaceOffer.tenant_id == tid).with_for_update())
    if row is None:
        raise HTTPException(404, 'offer not found')
    if row.version != body.expected_version:
        raise HTTPException(409, {'code': 'identity_link_version_conflict',
                                  'expected_version': body.expected_version,
                                  'current_version': row.version})
    master = await db.scalar(select(MarketplaceProduct).where(
        MarketplaceProduct.id == body.catalog_product_id,
        MarketplaceProduct.tenant_id == tid,
        MarketplaceProduct.active.is_(True)).with_for_update())
    if master is None:
        raise HTTPException(404, 'active canonical product not found')
    product, variant = await exact_sku(db, row.seller_tenant_id,
                                      row.product_id, row.variant_id)
    facts = await identity_facts(db, product, variant)
    validate_match_evidence(facts, basis=body.match_basis,
                            evidence=body.match_evidence,
                            catalog_product_id=body.catalog_product_id)
    before = _identity_link_snapshot(row)
    previous = row.catalog_product_id
    row.catalog_product_id = master.id
    row.identity_hash = identity_digest(facts)
    row.source_snapshot = facts
    row.match_basis = body.match_basis
    row.match_evidence = body.match_evidence
    row.active = True
    row.reviewed_by = auth.user_id
    from MAPstore.core.db_base import now
    row.reviewed_at = now()
    row.version += 1
    await db.flush()
    after = _identity_link_snapshot(row)
    db.add(MarketplaceIdentityLinkAudit(
        tenant_id=tid, offer_id=row.id, action='merged', reason=body.reason.strip(),
        match_basis=body.match_basis, match_evidence=body.match_evidence,
        catalog_product_id=row.catalog_product_id,
        previous_catalog_product_id=previous,
        seller_tenant_id=row.seller_tenant_id, product_id=row.product_id,
        variant_id=row.variant_id, before_snapshot=before, after_snapshot=after,
        expected_version=body.expected_version, resulting_version=row.version,
        reviewed_by=auth.user_id))
    try:
        await db.commit()
    except Exception as exc:
        await db.rollback()
        raise HTTPException(409, 'identity link changed; reload and retry') from exc
    return {'offer': offer_public(row), 'audit': after}


@router.post('/admin/identity-links/{offer_id}/unmerge')
async def unmerge_identity_link(offer_id: str, body: IdentityLinkUnmergeIn,
                                auth=Depends(curator), db=Depends(get_db)):
    """Remove a governed link without deleting the original Offer history."""
    tid = await platform_tenant_id(db)
    await set_tenant_context(db, tid)
    row = await db.scalar(select(MarketplaceOffer).where(
        MarketplaceOffer.id == offer_id, MarketplaceOffer.tenant_id == tid
    ).with_for_update())
    if row is None:
        raise HTTPException(404, 'offer not found')
    if row.version != body.expected_version:
        raise HTTPException(409, {'code': 'identity_link_version_conflict',
                                  'expected_version': body.expected_version,
                                  'current_version': row.version})
    if row.match_basis not in ('gtin', 'brand_mpn', 'platform_binding'):
        raise HTTPException(409, 'legacy Offer has no governed same-item evidence')
    before = _identity_link_snapshot(row)
    basis, evidence = row.match_basis, row.match_evidence or {}
    previous = row.catalog_product_id
    row.active = False
    row.match_basis = ''
    row.match_evidence = {}
    row.reviewed_by = auth.user_id
    from MAPstore.core.db_base import now
    row.reviewed_at = now()
    row.version += 1
    await db.flush()
    after = _identity_link_snapshot(row)
    db.add(MarketplaceIdentityLinkAudit(
        tenant_id=tid, offer_id=row.id, action='unmerged', reason=body.reason.strip(),
        match_basis=basis, match_evidence=evidence,
        catalog_product_id=previous, previous_catalog_product_id=previous,
        seller_tenant_id=row.seller_tenant_id, product_id=row.product_id,
        variant_id=row.variant_id, before_snapshot=before, after_snapshot=after,
        expected_version=body.expected_version, resulting_version=row.version,
        reviewed_by=auth.user_id))
    await db.commit()
    return {'offer': offer_public(row), 'audit': after}


@router.get('/product-offers/{product_id}')
async def product_offers(product_id: str, shop: str | None = None, variant_id: str = '',
                         page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=24), db=Depends(get_db)):
    seller = await resolve_shop_id(db, shop)
    source, variant = await exact_sku(db, seller, product_id, variant_id)
    source_hash = await identity(db, source, variant)
    tid = await platform_tenant_id(db)
    await set_tenant_context(db, tid)
    source_link = await db.scalar(select(MarketplaceOffer).where(MarketplaceOffer.tenant_id == tid,
        MarketplaceOffer.seller_tenant_id == seller, MarketplaceOffer.product_id == source.id,
        MarketplaceOffer.variant_id == variant_id, MarketplaceOffer.active.is_(True),
        MarketplaceOffer.identity_hash == source_hash))
    empty = {'catalog_product': None, 'offers': [], 'total': 0, 'page': page, 'page_size': page_size}
    if not source_link:
        return empty
    master = await db.scalar(select(MarketplaceProduct).where(MarketplaceProduct.tenant_id == tid,
        MarketplaceProduct.id == source_link.catalog_product_id, MarketplaceProduct.active.is_(True)))
    if not master:
        return empty
    links = list((await db.scalars(select(MarketplaceOffer).where(MarketplaceOffer.tenant_id == tid,
        MarketplaceOffer.catalog_product_id == master.id, MarketplaceOffer.active.is_(True),
        MarketplaceOffer.condition == source_link.condition))).all())
    shops = {s['tenant_id']: s for s in await platform_client.list_active_seller_shops(db)
             if s.get('status') == 'active' and s.get('store_slug')}
    if seller not in shops:
        return empty
    offers = []
    for link in links:
        # Governed links compare only the same reviewed evidence key. Exact
        # variant_id remains part of each link and is never collapsed.
        if source_link.match_basis:
            if link.match_basis != source_link.match_basis or match_signature(
                    link.match_basis, link.match_evidence or {}) != match_signature(
                    source_link.match_basis, source_link.match_evidence or {}):
                continue
        merchant = shops.get(link.seller_tenant_id)
        if not merchant:
            continue
        try:
            p, v = await exact_sku(db, link.seller_tenant_id, link.product_id, link.variant_id)
        except HTTPException as exc:
            if exc.status_code in (404, 422):
                continue
            raise
        if p.currency != source.currency or (v.stock if v else p.stock) <= 0:
            continue
        if await identity(db, p, v) != link.identity_hash:
            continue
        offers.append({'id': link.id, 'product_id': p.id, 'slug': p.slug or p.id,
            'variant_id': link.variant_id, 'options': v.options if v else {},
            'shop': merchant['store_slug'], 'seller_name': merchant['store_name'],
            # This endpoint has no destination-bound quotation. Keep the
            # current exact-SKU item price separate from unknown shipping and
            # tax so consumers cannot treat it as a landed price.
            'price_cents': _variant_price(p, v), 'currency': p.currency,
            'price_basis': 'item_price_only',
            'fees': {
                'shipping': {'status': 'not_quoted', 'amount_cents': None},
                'tax': {'status': 'not_quoted', 'amount_cents': None},
            },
            'condition': link.condition})
    offers.sort(key=lambda o: (o['price_cents'], o['shop'], o['id']))
    return {**empty, 'catalog_product': master_public(master), 'condition': source_link.condition,
            'currency': source.currency, 'total': len(offers),
            'offers': offers[(page-1)*page_size:page*page_size]}
