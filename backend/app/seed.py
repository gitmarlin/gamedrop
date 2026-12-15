"""Insert the shipped stores and watchlist once.

Running again does not overwrite a row that is already there, and it does not
turn a watch back on after it was removed. Edit the YAML, restart, and only
missing games are added.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass

import yaml
from sqlmodel import Session, select

from . import db as _db
from .config_files import resolve_config
from .logger import get_logger
from .models import Game, Store, StoreUrl, WatchlistItem
from .text_search import match_key

log = get_logger(__name__)

DEFAULT_SYNC_HOURS = 4


@dataclass(frozen=True)
class GameSeed:
    title: str
    bgg_id: int | None
    aliases: tuple[str, ...]


_index: dict[str, GameSeed] | None = None


def _hours() -> float:
    raw = os.environ.get("SYNC_INTERVAL_HOURS", "").strip()
    try:
        hours = float(raw) if raw else DEFAULT_SYNC_HOURS
    except ValueError:
        hours = DEFAULT_SYNC_HOURS
    return hours if hours > 0 else DEFAULT_SYNC_HOURS


def _games(path) -> list[GameSeed]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    rows = loaded.get("games") if isinstance(loaded, dict) else None
    seeds: list[GameSeed] = []
    for row in rows or []:
        if not isinstance(row, dict) or not str(row.get("title") or "").strip():
            continue
        bgg = row.get("bgg_id")
        aliases = row.get("aliases") or []
        seeds.append(
            GameSeed(
                title=str(row["title"]).strip(),
                bgg_id=int(bgg) if bgg else None,
                aliases=tuple(str(a).strip() for a in aliases if str(a).strip()),
            )
        )
    return seeds


def refresh_index() -> None:
    """Rebuild the title index from the watchlist file."""
    global _index
    path = resolve_config("WATCHLIST_PATH", "watchlist.yaml")
    index: dict[str, GameSeed] = {}
    ambiguous: set[str] = set()
    if path is None:
        _index = index
        return
    for spec in _games(path):
        keys = [match_key(spec.title), *(match_key(alias) for alias in spec.aliases)]
        for key in keys:
            if not key or key in ambiguous:
                continue
            current = index.get(key)
            if current is not None and current.bgg_id != spec.bgg_id:
                ambiguous.add(key)
                index.pop(key, None)
                continue
            index[key] = spec
    _index = index


def match_seeded_game(session: Session, title: str) -> Game | None:
    """The seeded game whose name or alias matches `title` exactly, after cleanup."""
    if _index is None:
        refresh_index()
    spec = (_index or {}).get(match_key(title))
    if spec is None:
        return None
    if spec.bgg_id:
        return session.exec(select(Game).where(Game.bgg_id == spec.bgg_id)).first()
    return session.exec(select(Game).where(Game.title == spec.title)).first()


def seed_watchlist() -> None:
    """Create missing games and watches from the watchlist file."""
    path = resolve_config("WATCHLIST_PATH", "watchlist.yaml")
    refresh_index()
    if path is None:
        log.info("watchlist seed skipped: no config file")
        return
    with Session(_db.engine) as session:
        for spec in _games(path):
            game = None
            if spec.bgg_id:
                game = session.exec(
                    select(Game).where(Game.bgg_id == spec.bgg_id)
                ).first()
            if game is None:
                named = session.exec(
                    select(Game).where(Game.title == spec.title)
                ).first()
                if named is not None and (
                    named.bgg_id is None or named.bgg_id == spec.bgg_id
                ):
                    if spec.bgg_id and named.bgg_id is None:
                        named.bgg_id = spec.bgg_id
                        session.add(named)
                    game = named
            if game is None:
                game = Game(title=spec.title, bgg_id=spec.bgg_id)
                session.add(game)
                session.flush()
            watch = session.exec(
                select(WatchlistItem).where(WatchlistItem.game_id == game.id)
            ).first()
            if watch is None:
                session.add(
                    WatchlistItem(
                        game_id=game.id,
                        notify_price_drop=True,
                        notify_back_in_stock=False,
                        notify_target_reached=False,
                        notify_price_increase=False,
                        notify_out_of_stock=False,
                    )
                )
        session.commit()
    log.info("watchlist seed done")


def _store_rows(path) -> list[dict]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    rows = loaded.get("stores") if isinstance(loaded, dict) else None
    return [row for row in rows or [] if isinstance(row, dict) and row.get("id")]


def seed_stores() -> None:
    """Insert stores that are not in the database yet."""
    path = resolve_config("STORES_PATH", "stores.yaml")
    if path is None:
        log.info("store seed skipped: no config file")
        return
    hours = _hours()
    with Session(_db.engine) as session:
        for row in _store_rows(path):
            store_id = str(row["id"])
            if session.get(Store, store_id) is not None:
                continue
            config = dict(row.get("scrape_config") or {})
            config.setdefault("timeout_sec", 30)
            config.setdefault("request_delay_sec", MIN_DELAY)
            config.setdefault("sync_interval_hours", hours)
            session.add(
                Store(
                    id=store_id,
                    name=str(row.get("name") or store_id),
                    type=str(row.get("type") or "shopify"),
                    base_url=str(row["base_url"]).rstrip("/"),
                    enabled=bool(row.get("enabled", True)),
                    scrape_config=json.dumps(config),
                )
            )
            for entry in row.get("paths") or ["/"]:
                if isinstance(entry, dict):
                    collection, label = entry.get("path") or "/", entry.get("label")
                else:
                    collection, label = str(entry), None
                session.add(
                    StoreUrl(
                        store_id=store_id,
                        collection_path=collection or "/",
                        label=label,
                    )
                )
        session.commit()
    log.info("store seed done")


MIN_DELAY = 2
