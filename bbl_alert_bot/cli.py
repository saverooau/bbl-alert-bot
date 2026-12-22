"""Command line: python -m bbl_alert_bot <command>

  download                 get the latest Cricsheet BBL data
  stats                    history reports (first wicket, chases, batters)
  chance                   chances for a score you type in
  replay MATCH_ID          replay a past match ball by ball through the alerts
  evaluate                 check how well-calibrated the chances are
  find-league              look up the BBL league id on Sportmonks
  watch                    follow live BBL matches and send alerts
  export-model             save the model for the phone app (app/model.json)
  telegram-chat-id         show your Telegram chat id (message your bot first)
  test-alert               send one test alert to check Telegram works
"""

from __future__ import annotations

import argparse
import sys
import time
import tomllib
from pathlib import Path

from . import cricsheet
from .engine import AlertEngine
from .history import HistoryModel
from .notify import ConsoleNotifier, make_notifier, telegram_chat_ids
from .odds import make_provider
from .state import LiveState, innings_states


def load_config(path: Path) -> dict:
    if path.exists():
        with path.open("rb") as f:
            return tomllib.load(f)
    return {}


def _matches(args, cfg) -> list:
    json_dir = Path(args.data) / "cricsheet_json"
    if not any(json_dir.glob("*.json")):
        print("No Cricsheet data yet, downloading...", file=sys.stderr)
        cricsheet.download(Path(args.data))
    since = args.since or cfg.get("history", {}).get("since")
    return cricsheet.load_matches(json_dir, since=since)


def _model(args, cfg, matches, exclude=None) -> HistoryModel:
    n = int(cfg.get("history", {}).get("min_samples", 40))
    return HistoryModel(matches, min_samples=n, exclude=exclude)


def _parse_score(text: str) -> tuple[int, int]:
    runs, _, wk = text.partition("/")
    return int(runs), int(wk or 0)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bbl_alert_bot", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default="data", help="data folder (default: data)")
    ap.add_argument("--config", default="config.toml")
    ap.add_argument("--since", help="only use matches on or after this date, e.g. 2020-12-01")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("download")
    sub.add_parser("stats")
    c = sub.add_parser("chance")
    c.add_argument("--innings", type=int, default=1)
    c.add_argument("--score", required=True, help="e.g. 112/3")
    c.add_argument("--overs", required=True, help="e.g. 10.1")
    c.add_argument("--target", type=int, help="runs needed to win (2nd innings)")
    r = sub.add_parser("replay")
    r.add_argument("match_id", help="Cricsheet match id, e.g. 1462474 ('latest' for the newest)")
    ev = sub.add_parser("evaluate")
    ev.add_argument("--test-season", default=None, help="e.g. 2025/26 (default: latest full season)")
    sub.add_parser("find-league")
    sub.add_parser("feed-check", help="check the Sportmonks feed; sends nothing")
    sy = sub.add_parser("sync-schedule", help="write watch.yml start times from timetable.jsonl")
    sy.add_argument("--early", type=int, default=15, help="start this many minutes before each game")
    tt = sub.add_parser("timetable", help="print BBL fixtures from Sportmonks as JSON lines")
    tt.add_argument("--to", default=None, help="last date, YYYY-MM-DD (default: 60 days ahead)")
    ng = sub.add_parser("next-game", help="exit 0 if a BBL game is live or starts soon")
    ng.add_argument("--within", type=int, default=30, help="minutes ahead to look (default 30)")
    sub.add_parser("telegram-chat-id")
    x = sub.add_parser("export-model")
    x.add_argument("out", nargs="?", default="app/model.json")
    sub.add_parser("test-alert")
    w = sub.add_parser("watch")
    w.add_argument("--interval", type=int, default=30, help="seconds between checks (default 30)")
    w.add_argument("--once", action="store_true", help="check once and exit")
    w.add_argument("--dump", help="save raw Sportmonks JSON to this folder")
    w.add_argument("--stop-after-idle", type=int, default=0,
                   help="stop after this many minutes with no live BBL match (0 = never)")
    w.add_argument("--max-minutes", type=int, default=0, help="stop after this many minutes (0 = never)")
    args = ap.parse_args(argv)
    cfg = load_config(Path(args.config))

    if args.cmd == "download":
        out = cricsheet.download(Path(args.data))
        print(f"Saved {len(list(out.glob('*.json')))} matches to {out}")
        return 0

    if args.cmd == "stats":
        from .stats import batter_report, chase_report, first_wicket_report
        ms = _matches(args, cfg)
        print(f"{len(ms)} matches from {ms[0].date} to {ms[-1].date}\n")
        print(first_wicket_report(ms), "\n")
        print(chase_report(ms), "\n")
        print(batter_report(ms))
        return 0

    if args.cmd == "chance":
        ms = _matches(args, cfg)
        model = _model(args, cfg, ms)
        runs, wk = _parse_score(args.score)
        o = float(args.overs)
        balls = int(o) * 6 + int(round((o - int(o)) * 10))
        s = LiveState("manual", "Batting side", "Bowling side", args.innings, balls, runs, wk,
                      target=args.target)
        e = model.win_prob(s)
        print(f"{s.score_text}: batting side wins {e.prob:.0%} (from {e.n} similar past innings)")
        if args.innings == 1:
            t = model.projection(s, "total")
            print(f"Projected total {t.median:g}, middle half {t.pct(0.25)}-{t.pct(0.75)} ({t.n} innings)")
        return 0

    if args.cmd == "replay":
        ms = _matches(args, cfg)
        if args.match_id == "latest":
            m = [x for x in ms if x.clean][-1]
        else:
            m = next((x for x in ms if x.match_id == args.match_id), None)
            if m is None:
                print("Match not found (check --since)")
                return 1
        model = _model(args, cfg, ms, exclude={m.match_id})
        print(f"Replaying {m.date} {' v '.join(m.teams)} at {m.venue} "
              f"(history: {model.matches_used} other matches)")
        engine = AlertEngine(model, ConsoleNotifier(), config=cfg)
        for idx in range(min(2, len(m.innings))):
            for s in innings_states(m, idx):
                engine.process(s)
        return 0

    if args.cmd == "export-model":
        from .export import export
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        export(_matches(args, cfg), out)
        print(f"Saved {out} ({out.stat().st_size // 1024} KB)")
        return 0

    if args.cmd == "telegram-chat-id":
        import os
        if not os.environ.get("TELEGRAM_BOT_TOKEN"):
            print("Set TELEGRAM_BOT_TOKEN first (never paste it into chat or code).")
            return 2
        chats = telegram_chat_ids()
        if not chats:
            print("No messages yet. Open your bot in Telegram, press Start or send 'hi', then run this again.")
            return 1
        for cid, name in chats:
            print(f"TELEGRAM_CHAT_ID={cid}   ({name})")
        return 0

    if args.cmd == "test-alert":
        import os
        from .notify import TelegramNotifier
        if not os.environ.get("TELEGRAM_BOT_TOKEN"):
            print("TELEGRAM_BOT_TOKEN is not set.")
            return 2
        chat_id = os.environ.get("TELEGRAM_CHAT_ID") or str(cfg.get("telegram", {}).get("chat_id") or "")
        if not chat_id:
            chats = telegram_chat_ids()
            if not chats:
                print("No chat found. Open your bot in Telegram, press Start, then try again.")
                return 1
            chat_id = chats[0][0]
            print(f"Found chat id {chat_id}. Save it as TELEGRAM_CHAT_ID so alerts keep working.")
        TelegramNotifier(chat_id=chat_id, raise_errors=True).send(
            "Test alert", "If this reached your phone, BBL alerts are ready.")
        print("Test alert sent.")
        return 0

    if args.cmd == "sync-schedule":
        from .schedule import sync
        n = sync(Path("timetable.jsonl"), Path(".github/workflows/watch.yml"), early=args.early)
        print(f"watch.yml now starts before {n} BBL games.")
        return 0

    if args.cmd == "evaluate":
        from .evaluate import evaluate
        ms = _matches(args, cfg)
        seasons = sorted({x.season for x in ms})
        test = args.test_season or (seasons[-2] if len(seasons) > 1 else seasons[-1])
        print(evaluate(ms, test))
        return 0

    from .live.sportmonks import LiveTracker, Sportmonks, SportmonksError, dump
    try:
        sm = Sportmonks()
    except SportmonksError as exc:
        print(exc)
        return 2

    if args.cmd == "find-league":
        lid = sm.find_bbl_league_id()
        print(f"Big Bash League id: {lid}  (put it in config.toml under [live] league_id)")
        return 0

    if args.cmd == "timetable":
        import datetime as dt
        import json as _json
        lid = cfg.get("live", {}).get("league_id") or sm.find_bbl_league_id()
        today = dt.date.today()
        end = args.to or (today + dt.timedelta(days=60)).isoformat()
        for fx in sorted(sm.fixtures_between(lid, today.isoformat(), end), key=lambda f: str(f.get("starting_at"))):
            print("FIXTURE " + _json.dumps({k: fx.get(k) for k in ("id", "starting_at", "status", "round",
                                                                   "localteam_id", "visitorteam_id")}))
        return 0

    if args.cmd == "next-game":
        import datetime as dt
        lid = cfg.get("live", {}).get("league_id") or sm.find_bbl_league_id()
        if sm.live_fixtures(lid):
            print("A BBL game is live now.")
            return 0
        now = dt.datetime.now(dt.timezone.utc)
        day = dt.timedelta(days=1)
        for fx in sm.fixtures_between(lid, (now - day).date().isoformat(), (now + day).date().isoformat()):
            status = str(fx.get("status") or "")
            if status.lower().startswith(("finished", "aban", "cancl", "postp")):
                continue
            try:
                start = dt.datetime.fromisoformat(str(fx.get("starting_at")).replace("Z", "+00:00"))
            except ValueError:
                continue
            mins = (start - now).total_seconds() / 60
            if -300 <= mins <= args.within:
                print(f"BBL game {fx.get('id')} starts at {start:%H:%M} UTC (status {status or 'not started'}).")
                return 0
        print(f"No BBL game live or starting in the next {args.within} minutes.")
        return 1

    if args.cmd == "feed-check":
        from .live.sportmonks import _items
        lid = sm.find_bbl_league_id()
        print(f"BBL league id on Sportmonks: {lid}")
        import datetime as dt
        today = dt.date.today()
        upcoming = sm.fixtures_between(lid, today.isoformat(), (today + dt.timedelta(days=2)).isoformat())
        for fx in upcoming[:6]:
            print(f"  fixture {fx.get('id')}: starts {fx.get('starting_at')} status {fx.get('status')!r}")
        live = sm.live_fixtures(lid)
        print(f"Live BBL fixtures now: {len(live)}")
        for fx in live[:2]:
            full = sm.fixture(fx["id"])
            print(f"Fixture {full.get('id')}: status {full.get('status')!r}, note {full.get('note')!r}")
            print("  top-level keys:", sorted(full.keys()))
            for inc in ("runs", "balls", "batting", "localteam", "visitorteam"):
                items = _items(full.get(inc))
                print(f"  {inc}: {len(items)} items; first item keys: {sorted(items[0].keys()) if items else []}")
            balls = _items(full.get("balls"))
            if balls:
                print("  last ball:", {k: balls[-1].get(k) for k in ("ball", "scoreboard", "team_id")},
                      "score:", balls[-1].get("score"))
            for r in _items(full.get("runs")):
                print("  runs:", {k: r.get(k) for k in ("inning", "team_id", "score", "wickets", "overs")})
            s = LiveTracker().to_state(full)
            print("  parsed:", s)
            if s:
                ms = _matches(args, cfg)
                print(AlertEngine(_model(args, cfg, ms), ConsoleNotifier(), config=cfg).card_text(s))
        return 0

    if args.cmd == "watch":
        ms = _matches(args, cfg)
        model = _model(args, cfg, ms)
        notifier = make_notifier(cfg)
        engine = AlertEngine(model, notifier, odds=make_provider(cfg.get("odds", {})), config=cfg)
        tracker = LiveTracker()
        league_id = cfg.get("live", {}).get("league_id")
        print(f"Watching BBL (history: {model.matches_used} matches). Ctrl+C to stop.")
        started = last_live = time.time()
        while True:
            try:
                live = sm.live_fixtures(league_id)
                if not live:
                    print(time.strftime("%H:%M:%S"), "no live BBL match")
                else:
                    last_live = time.time()
                for fx in live:
                    full = sm.fixture(fx["id"])
                    if args.dump:
                        dump(full, Path(args.dump))
                    s = tracker.to_state(full)
                    if s:
                        print(time.strftime("%H:%M:%S"), s.batting_team, s.score_text)
                        engine.process(s)
                        notifier.live_card(s.match_key, engine.card_text(s))
            except SportmonksError as exc:
                print("Sportmonks:", exc)
            except OSError as exc:
                print("Network problem:", exc)
            if args.once:
                return 0
            now = time.time()
            if args.stop_after_idle and now - last_live > args.stop_after_idle * 60:
                print(f"No live BBL match for {args.stop_after_idle} minutes, stopping.")
                return 0
            if args.max_minutes and now - started > args.max_minutes * 60:
                print("Time limit reached, stopping.")
                return 0
            time.sleep(args.interval)

    return 0
