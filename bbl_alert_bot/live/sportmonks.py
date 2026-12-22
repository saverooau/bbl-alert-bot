"""Sportmonks Cricket API v2 live feed.

Docs: https://docs.sportmonks.com/v2/cricket-api
Your token is read from the SPORTMONKS_TOKEN environment variable. Never put
it in code, config files or chat; see the README for how to store it.

NOTE: this mapping was written from the Sportmonks docs without a live
response to test against. Run `python -m bbl_alert_bot watch --dump raw/`
during a match to save the raw JSON, then check `to_state()` against it.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from ..state import FIRST_SIX_OVERS, LiveState

BASE = "https://cricket.sportmonks.com/api/v2.0"
FIXTURE_INCLUDES = ",".join([
    "localteam", "visitorteam", "league", "venue", "runs",
    "balls.score", "balls.batsman", "balls.batsmanout", "batting.batsman",
])


class SportmonksError(RuntimeError):
    pass


class Sportmonks:
    def __init__(self, token: str | None = None, timeout: int = 20):
        self.token = token or os.environ.get("SPORTMONKS_TOKEN")
        if not self.token:
            raise SportmonksError(
                "SPORTMONKS_TOKEN is not set. Add it as an environment variable or GitHub secret; "
                "never paste it into code or chat.")
        self.timeout = timeout

    def _get(self, path: str, **params) -> dict:
        params["api_token"] = self.token
        url = f"{BASE}/{path}?{urllib.parse.urlencode(params)}"
        try:
            with urllib.request.urlopen(url, timeout=self.timeout) as resp:  # noqa: S310
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            # never echo the URL: it holds the token
            raise SportmonksError(f"Sportmonks returned HTTP {exc.code} for /{path}") from None

    def leagues(self) -> list[dict]:
        return self._get("leagues").get("data", [])

    def find_bbl_league_id(self) -> int | None:
        for lg in self.leagues():
            name = (lg.get("name") or "").lower()
            if "big bash" in name and "women" not in name:
                return lg.get("id")
        return None

    def live_fixtures(self, league_id: int | None = None) -> list[dict]:
        data = self._get("livescores", include="league").get("data", [])
        out = []
        for fx in data:
            lg = (fx.get("league") or {}).get("data", fx.get("league")) or {}
            if league_id is not None:
                if fx.get("league_id") == league_id:
                    out.append(fx)
            elif "big bash" in str(lg.get("name", "")).lower():
                out.append(fx)
        return out

    def fixtures_between(self, league_id: int, start: str, end: str) -> list[dict]:
        """BBL fixtures between two dates (YYYY-MM-DD), any status."""
        return self._get("fixtures", **{"filter[league_id]": league_id,
                                        "filter[starts_between]": f"{start},{end}"}).get("data", [])

    def fixture(self, fixture_id: int) -> dict:
        return self._get(f"fixtures/{fixture_id}", include=FIXTURE_INCLUDES).get("data", {})


# ----------------------------------------------------------------------
def _items(obj) -> list:
    """Sportmonks v2 wraps includes as {"data": [...]}; accept both shapes."""
    if obj is None:
        return []
    if isinstance(obj, dict) and "data" in obj:
        obj = obj["data"]
    return obj if isinstance(obj, list) else [obj]


def _one(obj) -> dict:
    items = _items(obj)
    return items[0] if items else {}


def overs_to_balls(overs) -> int:
    o = float(overs or 0)
    whole = int(o)
    return whole * 6 + int(round((o - whole) * 10))


def _ball_runs(score: dict) -> int:
    return int(score.get("runs") or 0) + int(score.get("noball_runs") or 0)


class LiveTracker:
    """Turns successive fixture responses into LiveStates.

    Keeps a few numbers between polls (runs after 6 overs, score at the
    first wicket) as a fallback where the ball list can't be trusted.
    """

    def __init__(self):
        self._snap: dict[tuple, dict] = {}

    def to_state(self, fx: dict) -> LiveState | None:
        runs = sorted(_items(fx.get("runs")), key=lambda r: r.get("inning", 0))
        if not runs:
            return None
        cur = runs[-1]
        inning = int(cur.get("inning", 1))
        teams = {t.get("id"): t.get("name", "") for t in
                 (_one(fx.get("localteam")), _one(fx.get("visitorteam")))}
        bat_id = cur.get("team_id")
        bowl_id = next((tid for tid in teams if tid != bat_id), None)
        balls_bowled = overs_to_balls(cur.get("overs"))
        score, wkts = int(cur.get("score") or 0), int(cur.get("wickets") or 0)

        target = None
        if inning >= 2:
            target = fx.get("rpc_target") or (int(runs[0].get("score") or 0) + 1)

        sb = f"S{inning}"
        balls = [b for b in _items(fx.get("balls"))
                 if b.get("scoreboard") == sb or (not b.get("scoreboard") and b.get("team_id") == bat_id)]
        balls.sort(key=lambda b: (float(b.get("ball") or 0), b.get("id") or 0))

        key = (fx.get("id"), inning)
        snap = self._snap.setdefault(key, {})
        ball_sum = sum(_ball_runs(_one(b.get("score"))) for b in balls)
        trust_balls = bool(balls) and ball_sum == score

        sixes = sum(1 for b in balls if _one(b.get("score")).get("six"))
        fours = sum(1 for b in balls if _one(b.get("score")).get("four"))

        # runs in overs 1-6
        if trust_balls:
            first_six = sum(_ball_runs(_one(b.get("score"))) for b in balls
                            if float(b.get("ball") or 0) < 6)
        else:
            if balls_bowled <= FIRST_SIX_OVERS:
                snap["first_six"] = score
            # started watching after over 6: unknown, but that market is settled anyway
            first_six = snap.get("first_six", 0)

        # score when the first wicket fell
        first_wkt = None
        if wkts > 0:
            if trust_balls:
                running = 0
                for b in balls:
                    sc = _one(b.get("score"))
                    running += _ball_runs(sc)
                    if sc.get("is_wicket"):
                        first_wkt = running
                        break
            if first_wkt is None:
                fows = [bt for bt in _items(fx.get("batting"))
                        if bt.get("scoreboard") == sb and (bt.get("fow_balls") or 0) > 0]
                if fows:
                    first_wkt = int(min(fows, key=lambda x: x["fow_balls"]).get("fow_score") or 0)
            if first_wkt is None:
                first_wkt = snap.get("first_wkt", score)
            snap.setdefault("first_wkt", first_wkt)

        last_wicket = None
        wicket_balls = [b for b in balls if _one(b.get("score")).get("is_wicket")]
        if wicket_balls:
            wb = wicket_balls[-1]
            out_p = _one(wb.get("batsmanout")) or _one(wb.get("batsman"))
            last_wicket = {"player_out": out_p.get("fullname") or out_p.get("lastname"),
                           "kind": _one(wb.get("score")).get("name"), "runs": score, "balls": balls_bowled}

        batters = []
        for bt in _items(fx.get("batting")):
            if bt.get("scoreboard") == sb and bt.get("active"):
                p = _one(bt.get("batsman"))
                batters.append(p.get("fullname") or str(bt.get("player_id")))

        status = str(fx.get("status") or "")
        return LiveState(
            match_key=str(fx.get("id")),
            batting_team=teams.get(bat_id, str(bat_id)),
            bowling_team=teams.get(bowl_id, str(bowl_id)),
            innings=inning,
            balls=balls_bowled,
            runs=score,
            wickets=wkts,
            target=target,
            first_wicket_runs=first_wkt,
            runs_first_six=first_six,
            sixes=sixes,
            fours=fours,
            batters=batters,
            last_wicket=last_wicket,
            finished=status.lower().startswith("finished"),
            venue=_one(fx.get("venue")).get("name", ""),
            note=str(fx.get("note") or ""),
        )


def dump(fx: dict, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / f"fixture_{fx.get('id')}_{len(_items(fx.get('balls')))}.json"
    p.write_text(json.dumps(fx, indent=1))
    return p
