import asyncio
import random
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlmodel import Session, desc, func, select

from . import db as _db
from .adapters.base import DEFAULTS, store_cfg
from .adapters.json_api import JsonApiAdapter
from .adapters.opencart import OpenCartAdapter
from .adapters.shopify import ShopifyAdapter
from .adapters.storepass import StorePassAdapter
from .adapters.throttle import RATE_LIMITED_PREFIX, ShopRateLimited
from .adapters.wix import WixAdapter
from .adapters.woocommerce import WooCommerceAdapter
from .alerts import (
    alert_settings,
    baseline_price,
    cooldown_elapsed,
    is_significant_drop,
)
from .logger import get_logger
from .models import (
    Game,
    PriceSnapshot,
    Product,
    Store,
    StoreUrl,
    SyncLog,
    WatchListingState,
    WatchlistItem,
)
from .notifier import (
    notify_back_in_stock,
    notify_out_of_stock,
    notify_price_drop,
    notify_price_increase,
    notify_target_reached,
)
from .seed import match_seeded_game
from .snapshots import effective, ignore_pre_stock

log = get_logger(__name__)


ADAPTERS = {
    "shopify": ShopifyAdapter,
    "woocommerce": WooCommerceAdapter,
    "wix": WixAdapter,
    "opencart": OpenCartAdapter,
    "json_api": JsonApiAdapter,
    "storepass": StorePassAdapter,
}


def get_adapter(store: Store, collection_path: str = "/"):
    adapter = ADAPTERS.get(store.type)
    if adapter is None:
        raise ValueError(f"Unknown store type: {store.type}")
    return adapter(store, collection_path)


# A queued notification: (function, args, kwargs), dispatched after commit.
PendingNotification = tuple[Callable[..., None], tuple, dict[str, Any]]


def dispatch_pending(pending: list[PendingNotification]) -> None:
    """Fire queued notifications. Must run *outside* the sync transaction —
    every channel opens its own connection, and SQLite allows a single writer,
    so dispatching mid-transaction fails with 'database is locked'."""
    for fn, args, kwargs in pending:
        fn(*args, **kwargs)
    pending.clear()


def _remember(session: Session, state: WatchListingState, price: float | None) -> None:
    state.last_notified_price = price
    state.updated_at = datetime.utcnow()
    session.add(state)


def _within_target(item: WatchlistItem, price: float) -> bool:
    return item.target_price is None or price <= item.target_price


def _drop_baseline(
    session: Session,
    product: Product,
    old_snap: PriceSnapshot | None,
    new_snap: PriceSnapshot,
    settings: dict,
) -> float | None:
    """Trailing average, or the thin-history fallback. None means stay quiet."""
    variant = new_snap.variant_id
    query = select(PriceSnapshot).where(
        PriceSnapshot.product_id == product.id,
        PriceSnapshot.ignored == False,  # noqa: E712
    )
    if new_snap.id is not None:
        query = query.where(PriceSnapshot.id != new_snap.id)
    if variant is not None:
        query = query.where(PriceSnapshot.variant_id == variant)
    rows = list(session.exec(query).all())
    unseen = old_snap is not None and all(row.id != old_snap.id for row in rows)
    same_variant = variant is None or (
        old_snap is not None and old_snap.variant_id == variant
    )
    if unseen and old_snap is not None and not old_snap.ignored and same_variant:
        rows.append(old_snap)
    at = new_snap.recorded_at or datetime.utcnow()
    samples = [
        (row.recorded_at or at, row.price)
        for row in rows
        if row.price is not None
    ]
    return baseline_price(
        samples,
        at=at,
        window_days=settings["window_days"],
        min_samples=settings["min_samples"],
        compare_at=new_snap.compare_at_price,
    )


def _realert_same_price(
    session: Session,
    product: Product,
    snap: PriceSnapshot,
    pending: list[PendingNotification],
) -> None:
    """After the quiet period, the same in-stock price can be announced again."""
    if not snap.available or snap.preorder:
        return
    item = session.exec(
        select(WatchlistItem).where(
            WatchlistItem.game_id == product.game_id, WatchlistItem.active
        )
    ).first()
    if item is None or not item.notify_price_drop or item.target_price is not None:
        return
    state = session.get(WatchListingState, (item.id, product.id))
    if state is None or state.last_notified_price != snap.price:
        return
    settings = alert_settings()
    if not cooldown_elapsed(
        state.updated_at, now=datetime.utcnow(), days=settings["cooldown_days"]
    ):
        return
    baseline = _drop_baseline(session, product, None, snap, settings)
    if baseline is None or not is_significant_drop(
        snap.price, baseline, settings["drop_percent"]
    ):
        return
    game = session.get(Game, product.game_id)
    pending.append(
        (
            notify_price_drop,
            (
                game.title if game else product.title,
                baseline,
                snap.price,
                product.url,
                product.store_id,
            ),
            {
                "product_id": product.id,
                "game_id": product.game_id,
                "recorded_at": datetime.utcnow(),
            },
        )
    )
    _remember(session, state, snap.price)


def _check_watchlist(
    session: Session,
    product: Product,
    old_snap: PriceSnapshot | None,
    new_snap: PriceSnapshot,
    pending: list[PendingNotification] | None = None,
):
    """Queue notifications for a price change onto `pending`.

    The watch belongs to the game, but alerts are per listing — every shop's
    move is reported, so `WatchListingState` remembers what each shop was last
    announced at. With a target set, stock and price-rise alerts only fire
    while the listing sits at or under it — above target, nothing is news.

    With no `pending` list the notifications fire immediately — only safe when
    the caller holds no open write transaction.
    """

    def emit(fn: Callable[..., None], *args, **kwargs) -> None:
        if pending is None:
            fn(*args, **kwargs)
        else:
            pending.append((fn, args, kwargs))

    item = session.exec(
        select(WatchlistItem).where(
            WatchlistItem.game_id == product.game_id, WatchlistItem.active
        )
    ).first()
    if not item:
        return

    game = session.get(Game, product.game_id)
    title = game.title if game else product.title
    state = session.get(WatchListingState, (item.id, product.id))
    if state is None:
        state = WatchListingState(watch_id=item.id, product_id=product.id)

    ts = new_snap.recorded_at

    # back in stock
    if old_snap and not old_snap.available and new_snap.available:
        if item.notify_back_in_stock and _within_target(item, new_snap.price):
            emit(
                notify_back_in_stock,
                title,
                new_snap.price,
                product.url,
                product.store_id,
                product_id=product.id,
                game_id=product.game_id,
                recorded_at=ts,
            )
            _remember(session, state, new_snap.price)
        return

    if not new_snap.available:
        if (
            old_snap
            and old_snap.available
            and item.notify_out_of_stock
            and _within_target(item, old_snap.price)
        ):
            emit(
                notify_out_of_stock,
                title,
                old_snap.price,
                product.url,
                product.store_id,
                product_id=product.id,
                game_id=product.game_id,
                recorded_at=ts,
            )
            _remember(session, state, None)
        return

    old_price = old_snap.price if old_snap else None
    if old_price is None:
        return

    already_told = state.last_notified_price == new_snap.price
    settings = alert_settings()
    same_price_quiet = state.last_notified_price == new_snap.price and not (
        cooldown_elapsed(
            state.updated_at,
            now=datetime.utcnow(),
            days=settings["cooldown_days"],
        )
    )

    if new_snap.price > old_price:
        if (
            item.notify_price_increase
            and not already_told
            and _within_target(item, old_price)
        ):
            emit(
                notify_price_increase,
                title,
                old_price,
                new_snap.price,
                product.url,
                product.store_id,
                product_id=product.id,
                game_id=product.game_id,
                recorded_at=ts,
            )
            _remember(session, state, new_snap.price)
    elif item.target_price is not None:
        if (
            new_snap.price <= item.target_price
            and not already_told
            and item.notify_target_reached
        ):
            emit(
                notify_target_reached,
                title,
                item.target_price,
                new_snap.price,
                product.url,
                product.store_id,
                product_id=product.id,
                game_id=product.game_id,
                recorded_at=ts,
            )
            _remember(session, state, new_snap.price)
    elif (
        new_snap.price <= old_price
        and item.notify_price_drop
        and not new_snap.preorder
        and not same_price_quiet
    ):
        baseline = _drop_baseline(session, product, old_snap, new_snap, settings)
        if baseline is not None and is_significant_drop(
            new_snap.price, baseline, settings["drop_percent"]
        ):
            emit(
                notify_price_drop,
                title,
                baseline,
                new_snap.price,
                product.url,
                product.store_id,
                product_id=product.id,
                game_id=product.game_id,
                recorded_at=ts,
            )
            _remember(session, state, new_snap.price)


def _write_sync_result(
    store_id: str,
    started_at: datetime,
    new_products: int = 0,
    updated_products: int = 0,
    price_changes: int = 0,
    error: str | None = None,
):
    now = datetime.utcnow()
    with Session(_db.engine) as session:
        store = session.get(Store, store_id)
        if store:
            if error is None:
                store.last_synced_at = now
                store.last_sync_error = None
            else:
                store.last_sync_error = error
            session.add(store)
        log = SyncLog(
            store_id=store_id,
            started_at=started_at,
            finished_at=now,
            new_products=new_products,
            updated_products=updated_products,
            price_changes=price_changes,
            error=error,
        )
        session.add(log)
        session.commit()


def listing_paths(store_id: str, include_paused: bool = False) -> list[str]:
    """The listing paths a store syncs, oldest first.

    A paused path sits out scheduled syncs only; a manual sync still walks it.
    """
    with Session(_db.engine) as session:
        query = select(StoreUrl).where(StoreUrl.store_id == store_id)
        if not include_paused:
            query = query.where(StoreUrl.enabled)
        urls = session.exec(query.order_by(StoreUrl.id)).all()
    return [u.collection_path for u in urls]


async def _fetch_all(store: Store, paths: list[str]) -> list[dict]:
    """Walk every listing page, keeping the first sighting of each listing.

    Categories overlap, so the same product can come back from two paths.
    """
    raw_products: list[dict] = []
    seen: set[str] = set()
    for path in paths:
        try:
            batch = await get_adapter(store, path).fetch_products()
        except ShopRateLimited:
            raise
        except Exception as e:
            raise RuntimeError(f"{path}: {e}") from e
        for p in batch:
            if p["external_id"] in seen:
                continue
            seen.add(p["external_id"])
            raw_products.append(p)
    return raw_products


async def sync_store(
    store: Store, manual: bool = False, only_path: str | None = None
) -> dict | None:
    """Sync a store, or return None when a scheduled run finds every path paused."""
    started_at = datetime.utcnow()
    log.info("sync start", extra={"store_id": store.id, "path": only_path})

    if only_path is not None:
        paths = [only_path]
    else:
        paths = listing_paths(store.id, include_paused=manual)
    if not paths and not manual and listing_paths(store.id, include_paused=True):
        log.info("sync skipped: every listing URL paused", extra={"store_id": store.id})
        return None
    if not paths:
        error_msg = "no listing URLs configured"
        log.error("sync skipped: %s", error_msg, extra={"store_id": store.id})
        _write_sync_result(store.id, started_at, error=error_msg)
        raise ValueError(error_msg)

    try:
        raw_products = await _fetch_all(store, paths)
    except ShopRateLimited as e:
        log.warning("sync skipped: %s", e, extra={"store_id": store.id})
        _write_sync_result(store.id, started_at, error=str(e))
        raise
    except Exception as e:
        error_msg = f"fetch failed: {e}"
        log.error(
            "sync fetch failed: %s", e, extra={"store_id": store.id}, exc_info=True
        )
        _write_sync_result(store.id, started_at, error=error_msg)
        raise

    return _apply_products(store, raw_products, started_at)


def import_products(store: Store, raw_products: list[dict]) -> dict:
    """Record listings fetched elsewhere, as if this sync had fetched them."""
    started_at = datetime.utcnow()
    log.info(
        "import start: %d listings", len(raw_products), extra={"store_id": store.id}
    )
    return _apply_products(store, raw_products, started_at)


def _apply_products(
    store: Store, raw_products: list[dict], started_at: datetime
) -> dict:
    new_products = 0
    updated_products = 0
    price_changes = 0
    pending: list[PendingNotification] = []
    pre_stock = ignore_pre_stock()

    try:
        with Session(_db.engine) as session:
            for p in raw_products:
                existing = session.exec(
                    select(Product).where(
                        Product.store_id == store.id,
                        Product.external_id == p["external_id"],
                    )
                ).first()

                if existing:
                    existing.title = p["title"]
                    existing.url = p["url"]
                    existing.image_url = p.get("image_url") or existing.image_url
                    existing.updated_at = datetime.utcnow()
                    product = existing
                    updated_products += 1
                else:
                    game = match_seeded_game(session, p["title"])
                    if game is None:
                        game = Game(title=p["title"])
                        session.add(game)
                        session.flush()
                    product = Product(
                        store_id=store.id,
                        game_id=game.id,
                        external_id=p["external_id"],
                        title=p["title"],
                        handle=p.get("handle"),
                        url=p.get("url"),
                        image_url=p.get("image_url"),
                    )
                    session.add(product)
                    session.flush()
                    new_products += 1

                for v in p.get("variants", []):
                    variant_id = v.get("variant_id")
                    latest_q = (
                        select(PriceSnapshot)
                        .where(
                            PriceSnapshot.product_id == product.id,
                            effective(pre_stock=pre_stock),
                        )
                        .order_by(desc(PriceSnapshot.recorded_at))
                        .limit(1)
                    )
                    if variant_id is not None:
                        latest_q = latest_q.where(
                            PriceSnapshot.variant_id == variant_id
                        )
                    latest = session.exec(latest_q).first()

                    price_changed = (
                        not latest
                        or latest.price != v["price"]
                        or latest.available != v["available"]
                        or latest.preorder != v.get("preorder", False)
                    )

                    if not price_changed and latest is not None:
                        _realert_same_price(session, product, latest, pending)
                    if price_changed:
                        snap = PriceSnapshot(
                            product_id=product.id,
                            variant_id=v.get("variant_id"),
                            variant_title=v.get("variant_title"),
                            price=v["price"],
                            compare_at_price=v.get("compare_at_price"),
                            available=v["available"],
                            preorder=v.get("preorder", False),
                        )
                        session.add(snap)
                        session.flush()
                        _check_watchlist(session, product, latest, snap, pending)
                        # A listing's first reading is its arrival, already
                        # counted as a new product — not a price change too.
                        if latest:
                            price_changes += 1

            session.commit()
    except Exception as e:
        error_msg = f"db error: {e}"
        log.error(
            "sync db error: %s",
            e,
            extra={"store_id": store.id},
            exc_info=True,
        )
        _write_sync_result(store.id, started_at, error=error_msg)
        raise

    # Transaction is closed — channels can now take the write lock themselves.
    dispatch_pending(pending)

    log.info(
        "sync done: +%d new, %d price changes",
        new_products,
        price_changes,
        extra={"store_id": store.id},
    )
    _write_sync_result(
        store.id,
        started_at,
        new_products=new_products,
        updated_products=updated_products,
        price_changes=price_changes,
    )

    return {
        "store_id": store.id,
        "new_products": new_products,
        "updated_products": updated_products,
        "price_changes": price_changes,
        "synced_at": datetime.utcnow().isoformat(),
    }


def sync_interval(store: Store) -> timedelta:
    """The store's configured gap between scheduled syncs."""
    try:
        hours = float(store_cfg(store, "sync_interval_hours"))
    except (TypeError, ValueError):
        hours = 0
    if hours <= 0:
        hours = DEFAULTS["sync_interval_hours"]
    return timedelta(hours=hours)


MAX_REFUSED_INTERVAL = timedelta(days=7)
#: Enough recent attempts to reach the cap from any interval worth setting.
_REFUSAL_LOOKBACK = 8


def refusal_streak(session: Session, store_id: str) -> int:
    """How many of the store's latest attempts in a row the shop rate limited."""
    errors = session.exec(
        select(SyncLog.error)
        .where(SyncLog.store_id == store_id)
        .order_by(desc(SyncLog.started_at))
        .limit(_REFUSAL_LOOKBACK)
    ).all()
    streak = 0
    for error in errors:
        if not (error or "").startswith(RATE_LIMITED_PREFIX):
            break
        streak += 1
    return streak


def scheduled_interval(store: Store, refusals: int) -> timedelta:
    """The store's interval, doubled for each refusal in a row, up to a week.

    A shop that keeps refusing is asked less, so it has a chance to forget us.
    """
    interval = sync_interval(store)
    if refusals == 0:
        return interval
    return max(interval, min(interval * 2**refusals, MAX_REFUSED_INTERVAL))


SCHEDULE_JITTER = 0.1


def jitter(store_id: str, last_attempt: datetime) -> float:
    """A factor near 1 that stretches or shrinks one wait between syncs.

    Seeded by the last attempt so every tick of the same wait agrees on it.
    """
    rng = random.Random(f"{store_id}|{last_attempt.isoformat()}")
    return rng.uniform(1 - SCHEDULE_JITTER, 1 + SCHEDULE_JITTER)


def due_stores(now: datetime, slack: timedelta = timedelta(0)) -> list[Store]:
    """Enabled stores whose last sync attempt is at least their interval old.

    Measured from the last attempt, not the last success, so a broken shop is
    retried on its own interval rather than on every tick.
    """
    with Session(_db.engine) as session:
        last_attempt = dict(
            session.exec(
                select(SyncLog.store_id, func.max(SyncLog.started_at)).group_by(
                    SyncLog.store_id
                )
            ).all()
        )
        stores = session.exec(select(Store).where(Store.enabled)).all()
        refusals = {s.id: refusal_streak(session, s.id) for s in stores}
    return [
        s
        for s in stores
        if (last := last_attempt.get(s.id)) is None
        or now - last + slack
        >= scheduled_interval(s, refusals[s.id]) * jitter(s.id, last)
    ]


async def sync_due_stores(now: datetime | None = None, slack: timedelta = timedelta(0)):
    """Sync only the stores whose own interval has elapsed."""
    stores = due_stores(now or datetime.utcnow(), slack)

    async def sync_one(store: Store) -> None:
        try:
            await sync_store(store)
        except Exception:
            # The failure is already on the store and its log; one shop being
            # unreachable or misconfigured shouldn't cost the rest the run.
            log.exception("sync failed", extra={"store_id": store.id})

    # Together, so a shop waiting out a rate limit can't hold up the others.
    await asyncio.gather(*(sync_one(s) for s in stores))
    if stores:
        await asyncio.to_thread(_db.refresh_stats)
