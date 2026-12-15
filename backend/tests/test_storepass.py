"""StorePass search results become listings, one page at a time."""

import asyncio
from functools import partial

import httpx

from app.adapters.storepass import StorePassAdapter, map_product


def test_map_product_uses_the_listed_price_and_stock():
    mapped = map_product(
        {
            "item_id": 39750,
            "name": "Concordia",
            "price": 20.97,
            "msrp": 29.95,
            "stock": 5,
            "availability": "available",
            "url": "https://shop.example/concordia",
            "image_url": "https://img.example/c.png",
        }
    )
    assert mapped["external_id"] == "39750"
    assert mapped["variants"][0]["price"] == 20.97
    assert mapped["variants"][0]["compare_at_price"] == 29.95
    assert mapped["variants"][0]["available"] is True
    assert map_product({"item_id": 1, "name": "Free", "price": 0, "stock": 3}) is None
    assert (
        map_product({"item_id": 2, "name": "Gone", "price": 10, "stock": 0})[
            "variants"
        ][0]["available"]
        is False
    )


def test_fetch_follows_the_cursor(monkeypatch):
    pages = {
        None: {
            "products": [{"item_id": 1, "name": "One", "price": 10, "stock": 1}],
            "next_cursor": "c2",
        },
        "c2": {
            "products": [{"item_id": 2, "name": "Two", "price": 12, "stock": 0}],
            "next_cursor": None,
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        cursor = request.url.params.get("cursor")
        return httpx.Response(200, json=pages[cursor])

    monkeypatch.setattr(
        "app.adapters.storepass.httpx.AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(handler)),
    )

    store = type(
        "S",
        (),
        {
            "id": "gn",
            "base_url": "https://shop.example",
            "scrape_config": (
                '{"timeout_sec":5,"request_delay_sec":0,'
                '"storepass":{"store_id":"abc","product_line":"Board Games",'
                '"endpoint":"https://search.example/saas/search"}}'
            ),
        },
    )()
    products = asyncio.run(StorePassAdapter(store, "/").fetch_products())
    assert [p["external_id"] for p in products] == ["1", "2"]
