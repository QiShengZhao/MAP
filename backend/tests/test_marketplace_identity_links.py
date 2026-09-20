"""Evidence-backed T11 identity-link governance and exact-SKU comparison."""

from sqlalchemy import select

from MAPstore.backend.domain.catalog_models import ProductVariant
from MAPstore.services.shop_catalog.offers_api import match_signature, validate_match_evidence
from test_marketplace_offers import setup


def test_match_evidence_never_uses_title_as_identity():
    facts = {
        "variant": {"barcode": "0123456789012"},
        "attributes": [],
    }
    assert match_signature("platform_binding", {
        "binding_id": "T11-BIND-1", "target_master_id": "master",
    }) == "t11-bind-1"
    validate_match_evidence(facts, basis="gtin",
                            evidence={"gtin": "0123456789012"},
                            catalog_product_id="master")


async def _approve(client, admin, *, master, shop, product_id, variant_id=""):
    source = await client.get("/v1/shop/marketplace/admin/source", headers=admin,
                              params={"shop": shop, "product_id": product_id,
                                      "variant_id": variant_id})
    assert source.status_code == 200, source.text
    response = await client.post("/v1/shop/marketplace/admin/offers", headers=admin,
                                 json={"catalog_product_id": master, "shop": shop,
                                       "product_id": product_id, "variant_id": variant_id,
                                       "identity_hash": source.json()["identity_hash"],
                                       "reason": "existing approval review"})
    assert response.status_code == 200, response.text
    return response.json()["id"]


async def _merge(client, admin, offer_id, master, version, binding):
    response = await client.post("/v1/shop/marketplace/admin/identity-links/merge",
                                 headers=admin, json={
        "offer_id": offer_id, "catalog_product_id": master,
        "expected_version": version, "match_basis": "platform_binding",
        "match_evidence": {"binding_id": binding, "target_master_id": master,
                            "review_note": "platform curator reviewed exact SKU"},
        "reason": "T11 evidence-backed same-item governance",
    })
    assert response.status_code == 200, response.text
    return response


async def test_governed_merge_unmerge_and_exact_sku_offers(client, db_session):
    products, admin, master, variant = await setup(client, db_session)
    primary = await _approve(client, admin, master=master, shop="alpha",
                             product_id=products["alpha"].id, variant_id=variant.id)
    beta = await _approve(client, admin, master=master, shop="beta",
                          product_id=products["beta"].id)
    other_variant = ProductVariant(tenant_id=products["alpha"].tenant_id,
                                   product_id=products["alpha"].id,
                                   sku="alpha-other-sku", barcode="0999999999999",
                                   options={"Layout": "UK"}, price_cents=1200,
                                   stock=3, active=True)
    db_session.add(other_variant)
    await db_session.commit()
    other = await _approve(client, admin, master=master, shop="alpha",
                           product_id=products["alpha"].id,
                           variant_id=other_variant.id)

    merged = await _merge(client, admin, primary, master, 1, "binding-a")
    assert merged.json()["offer"]["version"] == 2
    await _merge(client, admin, beta, master, 1, "binding-a")
    await _merge(client, admin, other, master, 1, "binding-b")

    compared = await client.get(f"/v1/shop/marketplace/product-offers/{products['alpha'].id}",
                                params={"shop": "alpha", "variant_id": variant.id})
    assert compared.status_code == 200, compared.text
    assert {row["shop"] for row in compared.json()["offers"]} == {"alpha", "beta"}
    assert all(row["variant_id"] != other_variant.id for row in compared.json()["offers"])

    stale = await client.post(
        f"/v1/shop/marketplace/admin/identity-links/{primary}/unmerge",
        headers=admin, json={"expected_version": 1, "reason": "stale editor"})
    assert stale.status_code == 409
    history = await client.get(
        f"/v1/shop/marketplace/admin/identity-links/{primary}/history", headers=admin)
    assert history.status_code == 200, history.text
    assert history.json()["history"][0]["action"] == "merged"
    assert history.json()["history"][0]["before_snapshot"]["version"] == 1

    unmerged = await client.post(
        f"/v1/shop/marketplace/admin/identity-links/{primary}/unmerge",
        headers=admin, json={"expected_version": 2, "reason": "T11 remove binding"})
    assert unmerged.status_code == 200, unmerged.text
    assert unmerged.json()["offer"]["active"] is False

    after = await client.get(f"/v1/shop/marketplace/product-offers/{products['alpha'].id}",
                             params={"shop": "alpha", "variant_id": variant.id})
    # Without alpha's exact source SKU, this request must not substitute a
    # cross-shop source or infer comparability from the title/master alone.
    assert after.json()["offers"] == []


async def test_identity_link_requires_platform_permission(client, db_session):
    products, admin, master, variant = await setup(client, db_session)
    offer_id = await _approve(client, admin, master=master, shop="alpha",
                              product_id=products["alpha"].id, variant_id=variant.id)
    from test_shop_catalog import _register
    _, buyer = await _register(client, "t11-identity-buyer@example.com", "buyer")
    response = await client.post("/v1/shop/marketplace/admin/identity-links/merge",
                                 headers=buyer, json={
        "offer_id": offer_id, "catalog_product_id": master, "expected_version": 1,
        "match_basis": "platform_binding", "match_evidence": {
            "binding_id": "forbidden", "target_master_id": master,
            "review_note": "not allowed",
        }, "reason": "unauthorized",
    })
    assert response.status_code == 403
