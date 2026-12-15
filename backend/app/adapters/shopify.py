from datetime import datetime

import httpx

from ..config import get_setting, set_setting
from ..logger import get_logger
from . import robots as robots_mod
from .base import DEFAULTS, StoreAdapter, store_cfg
from .robots import PathDisallowed
from .throttle import MAX_WAIT_SEC, RequestGate, retry_after

log = get_logger(__name__)

HEADERS = {"User-Agent": "board-game-tracker/1.0"}
MAX_RETRIES = 10
BACKOFF_SEC = 30
REQUEST_GAP_KEY = "shopify_request_gap_sec"
DEFAULT_REQUEST_GAP_SEC = 10.0
MAX_REQUEST_GAP_SEC = 60.0
FIRST_429_KEY = "shopify_first_429_at"

_gate = RequestGate()


def request_gap() -> float:
    """Seconds between Shopify requests; an unusable value means the default."""
    try:
        gap = float(get_setting(REQUEST_GAP_KEY))
    except ValueError:
        return DEFAULT_REQUEST_GAP_SEC
    return gap if 0 <= gap <= MAX_REQUEST_GAP_SEC else DEFAULT_REQUEST_GAP_SEC


def rate_limit_retries(store) -> int:
    """Retries a 429 gets at this store; an unusable value means the default."""
    default = DEFAULTS["rate_limit_retries"]
    try:
        retries = int(store_cfg(store, "rate_limit_retries"))
    except (TypeError, ValueError, OverflowError):
        return default
    return retries if 0 <= retries <= MAX_RETRIES else default


class ShopifyBlocked(Exception):
    """HTTP 430: a security block. Retrying the same URL only makes it worse."""


async def _get(
    client: httpx.AsyncClient, url: str, retries: int, gap: float | None = None
) -> httpx.Response:
    """GET at the shared pace; a shop that keeps refusing is left alone for a while.

    430 is not a 429: the request stops instead of backing off and trying again.
    """
    shop = httpx.URL(url).host
    gap = request_gap() if gap is None else gap
    for attempt in range(retries + 1):
        await _gate.wait(shop, gap)
        r = await client.get(url, headers=HEADERS)
        if r.status_code == 430:
            log.warning("shopify 430 security block, stopping: %s", url)
            raise ShopifyBlocked(f"shopify security block (430) for {shop}")
        if r.status_code != 429:
            r.raise_for_status()
            _gate.clear(shop)
            return r
        if not get_setting(FIRST_429_KEY):
            set_setting(FIRST_429_KEY, datetime.utcnow().isoformat())
        if attempt < retries:
            asked = retry_after(r)
            backoff = min(BACKOFF_SEC * 2**attempt, MAX_WAIT_SEC)
            wait = backoff if asked is None else asked
            log.warning("shopify 429, pausing %s for %ss: %s", shop, wait, url)
            _gate.pause(shop, wait)
    log.warning("shopify 429 after %s retries, blocking %s", retries, shop)
    raise _gate.block(shop)


def parse_products(base_url: str, products: list[dict]) -> list[dict]:
    """Map Shopify `products.json` entries to the shape a sync stores."""
    base = base_url.rstrip("/")
    results = []
    for p in products:
        images = p.get("images") or []
        handle = p.get("handle")
        results.append(
            {
                "external_id": str(p["id"]),
                "title": p["title"],
                "handle": handle,
                "url": f"{base}/products/{handle}" if handle else None,
                "image_url": images[0]["src"] if images else None,
                "variants": [
                    {
                        "variant_id": str(v["id"]),
                        "variant_title": v.get("title", "Default"),
                        "price": float(v.get("price", 0)),
                        "compare_at_price": (
                            float(v["compare_at_price"])
                            if v.get("compare_at_price")
                            else None
                        ),
                        "available": v.get("available", True),
                    }
                    for v in p.get("variants", [])
                ],
            }
        )
    return results


class ShopifyAdapter(StoreAdapter):
    @classmethod
    def warning(cls) -> dict | None:
        """Shown on every Shopify shop once any of them has answered 429."""
        since = get_setting(FIRST_429_KEY)
        if not since:
            return None
        return {
            "title": "Shopify has rate limited a sync",
            "since": since,
            "tips": [
                "Preconfigured stores sync every 4h. Shopify often refuses a shop "
                "checked that often. If this one answers 429, open it and raise "
                "Sync interval (12h or 24h) so the next run waits longer.",
                f"Keep retries at {DEFAULTS['rate_limit_retries']}. Go up to "
                f"{MAX_RETRIES} only for shops that matter most: retries make a sync "
                "wait longer, but won't lift a block.",
                "Don't keep pressing Sync now on a rate-limited shop. It stays blocked "
                "for a while, and asking again won't help.",
                "If refusals are brief, raise Shopify pacing in Settings.",
            ],
        }

    async def fetch_products(self) -> list[dict]:
        results = []
        page = 1
        base = self.store.base_url.rstrip("/")
        collection = self.collection_path.rstrip("/")
        timeout = store_cfg(self.store, "timeout_sec")
        delay = store_cfg(self.store, "request_delay_sec")
        retries = rate_limit_retries(self.store)

        async with httpx.AsyncClient(timeout=timeout) as client:
            rules = await robots_mod.load_robots(client, base)
            page_path = f"{collection}/products.json"
            if not rules.allowed(page_path):
                log.warning(
                    "robots.txt disallows %s",
                    page_path,
                    extra={"store_id": self.store.id},
                )
                return []
            gap = robots_mod.effective_gap(
                request_gap(), delay, rules.crawl_delay() or 0
            )
            while True:
                url = f"{base}{collection}/products.json?limit=250&page={page}"
                try:
                    await robots_mod.before_request(url, rules, 0)
                except PathDisallowed:
                    log.warning("robots.txt disallows %s", url)
                    break
                r = await _get(client, url, retries, gap)
                products = r.json().get("products", [])
                if not products:
                    break
                results.extend(parse_products(base, products))
                page += 1

        return results

    async def fetch_product_image(self, product) -> str | None:
        """Fetch a single product's first image via Shopify's per-product JSON."""
        if not product.handle:
            return None
        base = self.store.base_url.rstrip("/")
        timeout = store_cfg(self.store, "timeout_sec")
        url = f"{base}/products/{product.handle}.json"
        async with httpx.AsyncClient(timeout=timeout) as client:
            rules = await robots_mod.load_robots(client, base)
            if not rules.allowed(f"/products/{product.handle}.json"):
                return None
            gap = robots_mod.effective_gap(
                request_gap(),
                store_cfg(self.store, "request_delay_sec"),
                rules.crawl_delay() or 0,
            )
            r = await _get(client, url, rate_limit_retries(self.store), gap)
            data = r.json().get("product", {})
        images = data.get("images", [])
        return images[0]["src"] if images else None
