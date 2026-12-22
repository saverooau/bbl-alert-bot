# BBL alert bot

Follows live Big Bash League matches and sends you an alert when something
happens that history says matters: a wicket, a big swing in who's likely to
win, or a market (innings total, first-wicket runs, runs in overs 1-6,
sixes, fours) that past BBL innings say is very likely to go one way.
Every number shows how many past innings it is based on.

**It only alerts.** Nothing in here places, closes or cashes out a bet on
any site. Online in-play betting isn't allowed in Australia, so treat
in-match alerts as information; any bet is your own call.

## What's inside

| Part | File | Status |
|---|---|---|
| History: Cricsheet BBL ball-by-ball, 2011 to now | `bbl_alert_bot/cricsheet.py` | working |
| Win chance (small model per over) and market projections | `bbl_alert_bot/history.py` | working |
| Alert rules | `bbl_alert_bot/engine.py` | working |
| Reports (first wicket, chases, batter strike rates) | `bbl_alert_bot/stats.py` | working |
| Calibration check | `bbl_alert_bot/evaluate.py` | working |
| Live feed: Sportmonks Cricket API v2 | `bbl_alert_bot/live/sportmonks.py` | written from the docs, not yet tested on a live match |
| Bookmaker odds | `bbl_alert_bot/odds.py` | slot ready, off by default |
| Alerts to your phone: Telegram, plus screen and `alerts.log` | `bbl_alert_bot/notify.py` | ready, needs your bot token |

Plain Python 3.11+, no packages to install.

## Try it without the live feed

```bash
python -m bbl_alert_bot download            # get Cricsheet data (free)
python -m bbl_alert_bot replay latest       # replay the newest match through the alerts
python -m bbl_alert_bot chance --innings 2 --score 112/3 --overs 10.1 --target 230
python -m bbl_alert_bot stats --since 2022-11-01
python -m bbl_alert_bot evaluate --test-season 2025/26
```

## Run it live

1. Get your API token from your Sportmonks dashboard. **Never paste it into
   code, config.toml or a chat.**
2. Put it in an environment variable on the computer that runs the bot:
   - Mac/Linux: `export SPORTMONKS_TOKEN=...` in the terminal
   - Windows PowerShell: `$env:SPORTMONKS_TOKEN="..."`
   - GitHub Actions: repo **Settings > Secrets and variables > Actions >
     New repository secret**, name `SPORTMONKS_TOKEN`.
3. `python -m bbl_alert_bot find-league` and put the id in `config.toml`.
4. `python -m bbl_alert_bot watch --dump raw/` during a match. It checks
   every 30 seconds. `--dump` saves the raw feed so the mapping can be
   checked against real data on the first run.

**Watch a match** (`.github/workflows/watch.yml`) starts two ways:

- **From the BBL timetable** while the repo is public: the workflow has one
  start time per game, 15 minutes before the first ball, taken from the
  Sportmonks fixture list (`timetable.jsonl`). A quick check confirms the
  game is still on before watching. In a private repo these scheduled runs
  are skipped and use no minutes. If the timetable changes, refresh it with
  `timetable` and `sync-schedule` (see `bbl_alert_bot/schedule.py`).
- **By hand:** press Run workflow (or the button in the app).

The watcher stops 45 minutes after the last live game, or after 5.5 hours.
It needs the repo secrets `SPORTMONKS_TOKEN`, `TELEGRAM_BOT_TOKEN` and
`TELEGRAM_CHAT_ID`. While it runs, Telegram gets a scoreboard message that
updates itself, plus alerts.

## The phone app

`app/index.html` is a one-page app (published privately on claude.ai) with
the Watch a match button, a win-chance and value checker you fill from the
TV score, and first-wicket stats. It works offline from `app/model.json`.
After new matches, rebuild both with `python -m bbl_alert_bot export-model`.

## Telegram alerts

1. In Telegram, open **@BotFather** (blue tick), send `/newbot`, and pick a
   name and a username ending in `bot`. BotFather replies with a token.
   **Don't paste the token into any chat, code or config file.**
2. Open your new bot in Telegram and press **Start** (or send "hi"), so it
   can message you.
3. On your computer, set the token and look up your chat id:
   ```bash
   export TELEGRAM_BOT_TOKEN=...        # PowerShell: $env:TELEGRAM_BOT_TOKEN="..."
   python -m bbl_alert_bot telegram-chat-id
   export TELEGRAM_CHAT_ID=123456789    # the number it printed
   python -m bbl_alert_bot test-alert
   ```
4. To run on GitHub, add both as repo secrets: **Settings > Secrets and
   variables > Actions > New repository secret**, named
   `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`. Keep the chat id out of
   files in the repo.

No computer? After steps 1 and 2, add only the `TELEGRAM_BOT_TOKEN` secret
on github.com, then open **Actions > Telegram test alert > Run workflow**.
It finds your chat and sends a test alert (a minute or less of Actions time).

## How the numbers work

- **Win chance:** for each over of each innings, a small logistic model
  fitted on past BBL innings at that stage, using the score (or runs still
  needed) and wickets. Checked on the 2025/26 season after training on the
  seasons before: when it said 70-79% it happened 74% of the time, and when
  it said 90%+ it happened 95% of the time (`evaluate`).
- **Markets:** find past innings in a similar spot (balls bowled, score,
  wickets) and look at where they finished. If too few match, the search
  widens and very wide searches are skipped.
- **Value alerts:** only with an odds feed on. Fires when
  our chance x decimal odds > 1 + `min_edge`.

What this does **not** show yet: that it makes money. That needs past
bookmaker prices to test against, and those aren't in Cricsheet. The bot
doesn't know team line-ups, pitch, weather or toss, which the bookmakers do.

## Settings

All in `config.toml`: which lines to watch, how strong a pattern must be,
how big a swing triggers an alert, and the odds feed.

## Tests

```bash
python -m unittest discover -s tests
```

Data: [Cricsheet](https://cricsheet.org) (ODC-BY). Live: [Sportmonks](https://docs.sportmonks.com/v2/cricket-api).
