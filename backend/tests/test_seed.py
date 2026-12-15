"""Watchlist and store files insert once and do not resurrect a removal."""

from pathlib import Path

import yaml
from sqlmodel import Session, select

from app.models import Game, Store, WatchlistItem
from app.scraper import ADAPTERS
from app.seed import match_seeded_game, seed_stores, seed_watchlist


def _write(path: Path, payload: dict) -> None:
    path.write_text(yaml.safe_dump(payload), encoding="utf-8")


def test_watchlist_is_idempotent_and_a_removal_sticks(session: Session, monkeypatch, tmp_path):
    path = tmp_path / "watchlist.yaml"
    _write(
        path,
        {
            "games": [
                {"title": "Concordia", "bgg_id": 124361},
                {"title": "Unconfirmed", "bgg_id": None, "aliases": ["Unconfirmed Game"]},
            ]
        },
    )
    monkeypatch.setenv("WATCHLIST_PATH", str(path))

    seed_watchlist()
    seed_watchlist()
    games = session.exec(select(Game)).all()
    assert len(games) == 2
    assert {g.bgg_id for g in games} == {124361, None}
    watches = session.exec(select(WatchlistItem)).all()
    assert len(watches) == 2
    assert all(w.notify_price_drop and not w.notify_back_in_stock for w in watches)
    assert all(not w.notify_target_reached for w in watches)

    watches[0].active = False
    session.add(watches[0])
    session.commit()
    seed_watchlist()
    again = session.exec(select(WatchlistItem)).all()
    assert sum(1 for w in again if w.active) == 1

    matched = match_seeded_game(session, "Concordia")
    assert matched is not None
    assert matched.bgg_id == 124361
    assert match_seeded_game(session, "Unconfirmed Game") is not None
    assert match_seeded_game(session, "Something Else") is None


def test_stores_insert_once_with_a_four_hour_interval(session: Session, monkeypatch, tmp_path):
    path = tmp_path / "stores.yaml"
    _write(
        path,
        {
            "stores": [
                {
                    "id": "example",
                    "name": "Example",
                    "type": "shopify",
                    "base_url": "https://example.com",
                    "paths": ["/collections/board-games"],
                    "scrape_config": {"sync_interval_hours": 4, "request_delay_sec": 2},
                }
            ]
        },
    )
    monkeypatch.setenv("STORES_PATH", str(path))
    monkeypatch.setenv("SYNC_INTERVAL_HOURS", "4")
    seed_stores()
    seed_stores()
    stores = session.exec(select(Store)).all()
    assert len(stores) == 1
    assert stores[0].type in ADAPTERS
    assert '"sync_interval_hours":4' in stores[0].scrape_config.replace(" ", "")

    stores[0].name = "Renamed"
    session.add(stores[0])
    session.commit()
    seed_stores()
    assert session.get(Store, "example").name == "Renamed"
