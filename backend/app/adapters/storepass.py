"""Catalog adapter for a StorePass search API.

The shop publishes prices through that API (paging with `cursor` /
`next_cursor`). `scrape_config.storepass` names the store id, product line,
and endpoint. The listed `price` is the one shown to a buyer; `msrp` is the
compare-at price when it is higher. A numeric stock of zero is out of stock.
"""

from urllib.parse import urlsplit

import httpx

from ..logger import get_logger
from . import robots as robots_mod
from .base import StoreAdapter, store_cfg
from .robots import USER_AGENT

log = get_logger(__name__)

MAX_PAGES = 400
DEFAULT_ENDPOINT = "https://store.storepass.co/saas/search"


def _config(store) -> dict:
    try:
        import json

        raw = json.loads(store.scrape_config).get("storepass") or {}
    except Exception:
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    return {
        "store_id": str(raw.get("store_id") or "").strip(),
        "product_line": str(raw.get("product_line") or "Board Games"),
        "endpoint": str(raw.get("endpoint") or DEFAULT_ENDPOINT),
    }


def map_product(item: dict) -> dict | None:
    """One search hit in the shape a sync stores. None without a positive price."""
    if not isinstance(item, dict):
        return None
    try:
        price = float(item.get("price"))
    except (TypeError, ValueError):
        return None
    if price <= 0:
        return None
    external = item.get("item_id") or item.get("id")
    if external in (None, ""):
        return None
    try:
        msrp = float(item.get("msrp")) if item.get("msrp") not in (None, "") else None
    except (TypeError, ValueError):
        msrp = None
    compare_at = msrp if msrp and msrp > price else None
    stock = item.get("stock")
    if isinstance(stock, int | float):
        available = stock > 0
    else:
        available = str(item.get("availability") or "").lower() == "available"
    image = item.get("image_url") or item.get("imageUrl")
    return {
        "external_id": str(external),
        "title": str(item.get("name") or "").strip(),
        "handle": str(item.get("handle") or "").strip("/") or None,
        "url": item.get("url") if isinstance(item.get("url"), str) else None,
        "image_url": image if isinstance(image, str) else None,
        "variants": [
            {
                "variant_id": str(external),
                "variant_title": "Default",
                "price": round(price, 2),
                "compare_at_price": round(compare_at, 2) if compare_at else None,
                "available": available,
                "preorder": False,
            }
        ],
    }


class StorePassAdapter(StoreAdapter):
    async def fetch_products(self) -> list[dict]:
        cfg = _config(self.store)
        if not cfg["store_id"]:
            raise ValueError("storepass store has no store_id")
        base = self.store.base_url.rstrip("/")
        timeout = store_cfg(self.store, "timeout_sec")
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        ) as client:
            rules = await robots_mod.load_robots(client, base)
            if not rules.allowed(self.collection_path or "/"):
                log.warning(
                    "robots.txt disallows %s",
                    self.collection_path,
                    extra={"store_id": self.store.id},
                )
                return []
            gap = robots_mod.effective_gap(
                store_cfg(self.store, "request_delay_sec"),
                rules.crawl_delay() or 0,
            )
            return await self._pages(client, cfg, gap)

    async def _pages(self, client: httpx.AsyncClient, cfg: dict, gap: float) -> list:
        host = urlsplit(cfg["endpoint"]).hostname or ""
        cursor = None
        seen_cursors: set[str] = set()
        results: dict[str, dict] = {}
        for _ in range(MAX_PAGES):
            await robots_mod.pace(host, gap)
            params = {
                "store_id": cfg["store_id"],
                "product_line": cfg["product_line"],
            }
            if cursor:
                params["cursor"] = cursor
            response = await client.get(cfg["endpoint"], params=params)
            response.raise_for_status()
            body = response.json()
            fresh = 0
            for item in body.get("products") or []:
                mapped = map_product(item)
                if mapped and mapped["external_id"] not in results:
                    results[mapped["external_id"]] = mapped
                    fresh += 1
            if not fresh:
                break
            cursor = body.get("next_cursor")
            if not cursor or cursor in seen_cursors:
                break
            seen_cursors.add(cursor)
        return list(results.values())
