"""robots.txt: skip disallowed paths, honour Crawl-delay, keep a 2s floor."""

import asyncio
from functools import partial

import httpx
import pytest

from app.adapters import robots, shopify
from app.adapters.robots import (
    MIN_REQUEST_GAP_SEC,
    USER_AGENT,
    effective_gap,
    parse_robots,
    reset_pace,
)
from app.adapters.robots import (
    load_robots as real_load_robots,
)
from app.adapters.robots import (
    pace as real_pace,
)
from app.adapters.shopify import ShopifyBlocked

MINIATURE_MARKET = """
User-agent: *
Disallow: /checkout/
Disallow: /account/
Allow: /*?p=
Crawl-delay: 10
"""

GAMENERDZ = """
User-agent: *
Disallow: /search.php
Disallow: /cart.php

User-agent: ClaudeBot
User-agent: Scrapy
Crawl-delay: 10
Disallow: /
"""


def test_star_group_crawl_delay_and_checkout_are_read():
    rules = parse_robots(MINIATURE_MARKET)
    assert rules.crawl_delay(USER_AGENT) == 10
    assert rules.allowed("/checkout/cart") is False
    assert rules.allowed("/collections/board-games/products.json") is True


def test_crawl_delay_on_another_agent_does_not_apply_to_us():
    rules = parse_robots(GAMENERDZ)
    assert rules.crawl_delay(USER_AGENT) is None
    assert rules.crawl_delay("Scrapy") == 10
    assert rules.allowed("/search.php") is False
    assert rules.allowed("/") is True
    assert rules.allowed("/", "Scrapy") is False


def test_gap_is_at_least_two_seconds_and_crawl_delay_can_raise_it():
    assert effective_gap(0, None) == MIN_REQUEST_GAP_SEC
    assert effective_gap(1) == MIN_REQUEST_GAP_SEC
    assert effective_gap(1, 10) == 10
    assert effective_gap(30, 10) == 30


def test_pace_waits_out_the_gap(monkeypatch):
    reset_pace()
    now = {"t": 0.0}

    async def fake_sleep(seconds):
        now["t"] += seconds

    monkeypatch.setattr(robots.time, "monotonic", lambda: now["t"])
    monkeypatch.setattr(robots.asyncio, "sleep", fake_sleep)

    asyncio.run(real_pace("shop.test", 10))
    asyncio.run(real_pace("shop.test", 10))
    asyncio.run(real_pace("other.test", 10))
    assert now["t"] == 10


def test_shopify_430_is_not_retried(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(430, text="blocked")

    monkeypatch.setattr(shopify.robots_mod, "load_robots", real_load_robots)
    monkeypatch.setattr(
        shopify.httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(handler)),
    )
    gate = shopify.RequestGate()

    async def _no_wait(_shop, _gap):
        return None

    gate.wait = _no_wait
    monkeypatch.setattr(shopify, "_gate", gate)

    store = type(
        "S",
        (),
        {
            "id": "s",
            "base_url": "https://shop.test",
            "scrape_config": '{"timeout_sec":5,"request_delay_sec":0}',
        },
    )()
    with pytest.raises(ShopifyBlocked):
        asyncio.run(shopify.ShopifyAdapter(store, "/collections/all").fetch_products())
    assert calls.count("/collections/all/products.json") == 1


def test_disallowed_collection_is_not_fetched(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(
            200, text="User-agent: *\nDisallow: /collections\n"
        )

    monkeypatch.setattr(shopify.robots_mod, "load_robots", real_load_robots)
    monkeypatch.setattr(
        shopify.httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(handler)),
    )
    store = type(
        "S",
        (),
        {
            "id": "s",
            "base_url": "https://shop.test",
            "scrape_config": '{"timeout_sec":5,"request_delay_sec":0}',
        },
    )()
    products = asyncio.run(
        shopify.ShopifyAdapter(store, "/collections/board-games").fetch_products()
    )
    assert products == []
    assert "/collections/board-games/products.json" not in calls
