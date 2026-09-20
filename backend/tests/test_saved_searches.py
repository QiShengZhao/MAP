"""Authenticated saved-search persistence, ownership, pagination and idempotency."""

import pytest

from test_shop_catalog import _register


pytestmark = pytest.mark.asyncio


async def test_saved_searches_are_account_owned_complete_and_idempotent(client):
    _, buyer_a = await _register(client, "saved-search-a@example.com", "saved-search-a")
    _, buyer_b = await _register(client, "saved-search-b@example.com", "saved-search-b")
    base = {
        "query": "Keyboard US",
        "search": "q=keyboard&category=cat-a&brand=Atlas&attribute_key=voltage&attribute_value=110V&country=US&currency=USD&in_stock=true&min_rating=4&min_price_cents=1000&max_price_cents=3000&page=9&unknown=discarded",
    }
    first = await client.post("/v1/shop/saved-searches", headers=buyer_a, json=base)
    assert first.status_code == 200, first.text
    row = first.json()["saved_search"]
    assert "page" not in row["search"] and "unknown" not in row["search"]
    assert all(value in row["search"] for value in ("brand=Atlas", "attribute_key=voltage", "attribute_value=110V", "country=US"))

    duplicate = await client.post("/v1/shop/saved-searches", headers=buyer_a,
                                  json={**base, "query": "Renamed keyboard"})
    assert duplicate.status_code == 200
    assert duplicate.json()["saved_search"]["id"] == row["id"]
    assert duplicate.json()["saved_search"]["query"] == "Renamed keyboard"

    for index in range(2):
        response = await client.post("/v1/shop/saved-searches", headers=buyer_a,
                                     json={"query": f"Keyboard {index}", "search": f"q=keyboard-{index}&country=CA"})
        assert response.status_code == 200, response.text
    page_one = await client.get("/v1/shop/saved-searches", headers=buyer_a,
                                params={"page": 1, "page_size": 2})
    page_two = await client.get("/v1/shop/saved-searches", headers=buyer_a,
                                params={"page": 2, "page_size": 2})
    assert page_one.status_code == page_two.status_code == 200
    assert page_one.json()["total"] == 3 and len(page_one.json()["saved_searches"]) == 2
    assert len(page_two.json()["saved_searches"]) == 1
    assert {item["id"] for item in page_one.json()["saved_searches"]}.isdisjoint(
        {item["id"] for item in page_two.json()["saved_searches"]})

    renamed = await client.patch(f"/v1/shop/saved-searches/{row['id']}", headers=buyer_a,
                                 json={"query": "Keyboard renamed"})
    assert renamed.status_code == 200 and renamed.json()["saved_search"]["query"] == "Keyboard renamed"
    deleted = await client.delete(f"/v1/shop/saved-searches/{row['id']}", headers=buyer_a)
    repeated_delete = await client.delete(f"/v1/shop/saved-searches/{row['id']}", headers=buyer_a)
    assert deleted.status_code == repeated_delete.status_code == 200

    foreign = await client.get("/v1/shop/saved-searches", headers=buyer_b)
    assert foreign.status_code == 200 and foreign.json()["total"] == 0
    assert (await client.get("/v1/shop/saved-searches")).status_code == 401
    assert (await client.post("/v1/shop/saved-searches", json=base)).status_code == 401
