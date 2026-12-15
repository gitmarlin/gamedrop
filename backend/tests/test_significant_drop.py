"""Significant-drop alerts: 15% under the trailing average, then a quiet week."""

from datetime import datetime, timedelta

from sqlmodel import Session, select

from app.alerts import baseline_price, is_significant_drop
from app.models import PriceSnapshot, WatchListingState, WatchlistItem
from app.scraper import _check_watchlist

from .factories import make_product, make_store


def _watch(session: Session, game_id: int) -> WatchlistItem:
    item = WatchlistItem(game_id=game_id, active=True)
    session.add(item)
    session.commit()
    session.refresh(item)
    return item


def _at(days_ago: float) -> datetime:
    return datetime.utcnow() - timedelta(days=days_ago)


def test_new_watch_leaves_target_and_restock_off(session: Session):
    make_store(session)
    product = make_product(session)
    item = _watch(session, product.game_id)
    assert item.notify_price_drop is True
    assert item.notify_back_in_stock is False
    assert item.notify_target_reached is False


def test_exact_threshold_and_a_smaller_move(session: Session):
    make_store(session)
    product = make_product(session)
    _watch(session, product.game_id)
    old = PriceSnapshot(product_id=product.id, price=100.0, recorded_at=_at(1))
    session.add(old)
    session.commit()

    at_threshold = PriceSnapshot(
        product_id=product.id, price=85.0, recorded_at=datetime.utcnow()
    )
    tiny = PriceSnapshot(
        product_id=product.id, price=90.0, recorded_at=datetime.utcnow()
    )
    from unittest.mock import patch

    with patch("app.scraper.notify_price_drop") as mock_drop:
        _check_watchlist(session, product, old, at_threshold)
        mock_drop.assert_called_once()
        assert mock_drop.call_args[0][1] == 100.0
        assert mock_drop.call_args[0][2] == 85.0

    with patch("app.scraper.notify_price_drop") as mock_drop:
        _check_watchlist(session, product, old, tiny)
        mock_drop.assert_not_called()


def test_average_of_three_prices_not_the_latest_alone(session: Session):
    make_store(session)
    product = make_product(session)
    _watch(session, product.game_id)
    for days, price in ((20, 100.0), (10, 100.0), (2, 80.0)):
        session.add(
            PriceSnapshot(
                product_id=product.id, price=price, recorded_at=_at(days)
            )
        )
    session.commit()
    # Prior average is (100+100+80)/3 = 93.333. 79 is just over 15% under that.
    new = PriceSnapshot(product_id=product.id, price=79.0, recorded_at=datetime.utcnow())
    previous = session.exec(
        select(PriceSnapshot).where(PriceSnapshot.price == 80.0)
    ).first()
    from unittest.mock import patch

    with patch("app.scraper.notify_price_drop") as mock_drop:
        _check_watchlist(session, product, previous, new)
        mock_drop.assert_called_once()
        assert abs(mock_drop.call_args[0][1] - (280 / 3)) < 0.01


def test_thin_history_uses_compare_at_then_first_seen(session: Session):
    at = datetime.utcnow()
    assert (
        baseline_price(
            [(at - timedelta(days=1), 50.0)],
            at=at,
            window_days=30,
            min_samples=3,
            compare_at=80.0,
        )
        == 80.0
    )
    assert (
        baseline_price(
            [(at - timedelta(days=40), 50.0), (at - timedelta(days=1), 48.0)],
            at=at,
            window_days=30,
            min_samples=3,
            compare_at=None,
        )
        == 50.0
    )
    assert (
        baseline_price([], at=at, window_days=30, min_samples=3, compare_at=None)
        is None
    )
    assert is_significant_drop(85, 100, 15) is True
    assert is_significant_drop(86, 100, 15) is False


def test_same_price_is_quiet_for_a_week_then_allowed(session: Session):
    from unittest.mock import patch

    make_store(session)
    product = make_product(session)
    item = _watch(session, product.game_id)
    old = PriceSnapshot(product_id=product.id, price=100.0, recorded_at=_at(3))
    new = PriceSnapshot(product_id=product.id, price=80.0, recorded_at=datetime.utcnow())
    session.add(old)
    session.add(
        WatchListingState(
            watch_id=item.id,
            product_id=product.id,
            last_notified_price=80.0,
            updated_at=_at(1),
        )
    )
    session.commit()

    with patch("app.scraper.notify_price_drop") as mock_drop:
        _check_watchlist(session, product, old, new)
        mock_drop.assert_not_called()

    state = session.get(WatchListingState, (item.id, product.id))
    state.updated_at = _at(8)
    session.add(state)
    session.commit()
    with patch("app.scraper.notify_price_drop") as mock_drop:
        _check_watchlist(session, product, old, new)
        mock_drop.assert_called_once()


def test_a_further_drop_is_not_held_for_the_week(session: Session):
    from unittest.mock import patch

    make_store(session)
    product = make_product(session)
    item = _watch(session, product.game_id)
    old = PriceSnapshot(product_id=product.id, price=100.0, recorded_at=_at(2))
    new = PriceSnapshot(product_id=product.id, price=70.0, recorded_at=datetime.utcnow())
    session.add(old)
    session.add(
        WatchListingState(
            watch_id=item.id,
            product_id=product.id,
            last_notified_price=80.0,
            updated_at=_at(1),
        )
    )
    session.commit()
    with patch("app.scraper.notify_price_drop") as mock_drop:
        _check_watchlist(session, product, old, new)
        mock_drop.assert_called_once()


def test_out_of_stock_price_is_not_a_drop(session: Session):
    from unittest.mock import patch

    make_store(session)
    product = make_product(session)
    _watch(session, product.game_id)
    old = PriceSnapshot(product_id=product.id, price=100.0, available=True)
    new = PriceSnapshot(product_id=product.id, price=50.0, available=False)
    with patch("app.scraper.notify_price_drop") as mock_drop:
        _check_watchlist(session, product, old, new)
        mock_drop.assert_not_called()
