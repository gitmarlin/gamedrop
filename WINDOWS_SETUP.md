# Windows setup (Git Bash)

This runs on your PC. Nothing here is deployed. Docker Desktop is the
straightforward way; a Python install is at the bottom if you would rather not
use Docker.

Prices are checked every **4 hours** (`sync_interval_hours`). That is short
enough that Shopify sometimes answers **429**. The app already retries, then
leaves that shop alone for a while (1 hour, then 2, then 3 — under the 4 hour
gap, so the next scheduled check is not still blocked). If a shop keeps
refusing, open it in the UI and set **Sync every** to 12 or 24. One shop's
interval does not change the others.

Every store read honours that shop's `robots.txt` (disallowed paths are
skipped, `Crawl-delay` is waited out) and waits at least 2 seconds between
requests to the same shop. Miniature Market publishes `Crawl-delay: 10` for
every client; it is not in the preconfigured list (no usable catalog API).
GameNerdz publishes `Crawl-delay: 10` for automated clients, and its store
entry waits 10 seconds for that reason. A Shopify **430** (security block)
stops that sync instead of retrying the URL.

## 1. Install Docker Desktop

1. Install [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) with the **WSL 2** backend.
2. Start Docker Desktop once and wait until it says it is running.
3. Settings → General → **Start Docker Desktop when you sign in**. Combined with `restart: unless-stopped` in `docker-compose.yml`, the tracker comes back after a reboot without a scheduled task.

Git Bash is the shell used below. Do not use PowerShell for these commands.

## 2. Clone

```bash
cd ~
git clone <your-fork-url> gamedrop
cd gamedrop
```

`~` in Git Bash is `/c/Users/<your-windows-user>`. Keeping the repo there
avoids spaces in the path.

## 3. Configuration

```bash
cp .env.example .env
```

Edit `.env` in any editor.

**BGG token** (required by BoardGameGeek since October 2025):

1. Log in at boardgamegeek.com.
2. Open https://boardgamegeek.com/using_the_xml_api
3. Register an application and copy the token into `BGG_API_TOKEN`.

**ntfy topic.** Topics on ntfy.sh are public to anyone who knows the name.
`NTFY_TOPIC` in `.env.example` is a long random example so a stranger cannot
guess it and read your price alerts. Generate your own and put the same value
in the ntfy app (subscribe to that topic):

```bash
openssl rand -hex 16
```

Set `NTFY_TOPIC` to that string. Leave `NTFY_TOKEN` empty unless you run a
server that requires auth.

`SYNC_INTERVAL_HOURS=4` is the default for a store the first time it is
inserted. Changing it later does not rewrite a store that is already in the
database — use the UI for that.

Alert thresholds (`DROP_PERCENT`, `DROP_WINDOW_DAYS`, `DROP_MIN_SAMPLES`,
`ALERT_COOLDOWN_DAYS`) override the `alerts` block in
`config/watchlist.yaml`.

## 4. Start and stop

```bash
docker compose up -d --build
```

Open http://localhost:8765

```bash
docker compose logs -f     # watch the log
docker compose stop        # stop, keep the database
docker compose start       # start again
docker compose down        # stop and remove the container; ./gamedrop-data remains
```

The database is `./gamedrop-data`. `config/` is mounted read-only, so edits to
the YAML apply on the next restart without rebuilding.

## 5. Test a notification

After `NTFY_TOPIC` is set and the app is up:

```bash
curl -X POST http://localhost:8765/api/settings/test/ntfy
```

The ntfy app should show "Connection test". The same button is in the UI at
http://localhost:8765/settings

## 6. Watchlist

`config/watchlist.yaml` is the list of games. On startup, a game that is not
already there is added and watched. A watch you turned off stays off. A game
you added in the UI is not removed just because it is absent from the file.

**Add a game:** append an entry and restart.

```yaml
  - title: "Azul"
    bgg_id: 230802
```

```bash
docker compose restart
```

Use a real BoardGameGeek id. If you are not sure, leave `bgg_id` empty and a
`# TODO` comment rather than guessing. Ids already in the file came from
Wikidata's BoardGameGeek property because the BGG API answered 401 without a
token. Entries with an empty `bgg_id` still need a human check.

A shop listing is attached automatically only when its cleaned-up title
matches the game title or an `aliases` entry exactly. Anything else stays its
own row until you link it in the UI.

**Remove a game:** delete or comment out the YAML entry (so a later restart
does not create it again) and turn the watch off in the UI, or:

```bash
curl http://localhost:8765/api/watchlist/
curl -X DELETE http://localhost:8765/api/watchlist/ITEM_ID
```

Target-price and back-in-stock alerts exist but are off. Turn one on with:

```bash
curl -X PATCH http://localhost:8765/api/watchlist/ITEM_ID \
  -H 'Content-Type: application/json' \
  -d '{"notify_target_reached": true, "notify_back_in_stock": true, "target_price": 40}'
```

### What counts as a drop

ntfy is used only when a watched product is in stock and its price is at least
15% below the average of recorded prices from the last 30 days. Both numbers
are the settings above.

If the window has fewer than 3 prices, the comparison uses the compare-at
price (the shop's MSRP) when the snapshot has one, otherwise the earliest
price recorded. With neither, nothing is sent. A move smaller than the
threshold is ignored. The same product at the same price is not sent again for
7 days; after that, if it is still that far under the baseline, it can be
sent again.

## 7. Stores

`config/stores.yaml` is inserted once. Later edits to a store that already
exists (including the interval) are ignored — change those in the UI. The
file's comments list shops that were tried and left out, including Amazon and
Walmart, which are out of scope.

To slow one Shopify shop down after it is refused: UI → Stores → that shop →
**Sync every (h)** → 12 or 24 → save. Do not keep clicking Sync now while it
is blocked.

## 8. Without Docker

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/). The UI in this mode is
the API docs unless you also build the frontend; Docker is what serves the
full site.

```bash
cd backend
cp ../.env.example .env
# edit .env — BGG_API_TOKEN and NTFY_TOPIC
uv sync
uv run uvicorn main:app --host 127.0.0.1 --port 8765
```

The watchlist and store files are read from `../config/` when `WATCHLIST_PATH`
and `STORES_PATH` are unset. Stop the server with Ctrl-C. It does not start
on login; use Docker for that.
