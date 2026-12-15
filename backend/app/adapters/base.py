import json
from abc import ABC, abstractmethod

DEFAULTS = {
    "timeout_sec": 30,
    "request_delay_sec": 1,
    "sync_interval_hours": 4,
    "rate_limit_retries": 2,
}


def store_cfg(store, key):
    """Read one key out of a store's `scrape_config` JSON, falling back to the
    shared default. Bad JSON is treated as "no config" rather than an error —
    the config is user-editable text, and a typo shouldn't break syncing."""
    try:
        return json.loads(store.scrape_config).get(key, DEFAULTS[key])
    except Exception:
        return DEFAULTS[key]


class StoreAdapter(ABC):
    @classmethod
    def warning(cls) -> dict | None:
        """Advice shown on every store of this type; None while there's nothing to say."""
        return None

    def __init__(self, store, collection_path: str = "/"):
        self.store = store
        #: The one listing page this instance walks; a store has several.
        self.collection_path = collection_path or "/"

    @abstractmethod
    async def fetch_products(self) -> list[dict]:
        """Return list of dicts with keys: external_id, title, handle, url, variants"""
        ...

    async def fetch_product_image(self, product) -> str | None:
        """Fetch the image URL for a single product on demand. None if unsupported."""
        return None
