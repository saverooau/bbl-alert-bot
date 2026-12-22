"""Bookmaker odds: a clean slot, off by default.

The alert engine asks an OddsProvider for prices. With no provider set up
(the default) it simply skips the value check and sends pattern alerts only.

To add a real feed later, write a class with the same `prices()` method and
choose it in config.toml. A starting point for The Odds API (sport key
`cricket_big_bash`) is included, but it stays off until you set it up
yourself: it needs your own API key in the ODDS_API_KEY environment
variable, and it only covers the match-winner market.
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from dataclasses import dataclass


@dataclass
class Price:
    market: str  # "match_winner", "total", "first_wicket", "first_six", "sixes", "fours"
    selection: str  # team name, or "over"/"under"
    decimal_odds: float
    line: float | None = None
    bookmaker: str = ""

    @property
    def implied(self) -> float:
        return 1.0 / self.decimal_odds


class OddsProvider:
    name = "none"

    def prices(self, home: str, away: str) -> list[Price]:
        return []


class NoOdds(OddsProvider):
    """Default: no odds feed. Pattern alerts still work."""


class TheOddsApi(OddsProvider):
    """Match-winner prices from The Odds API (https://the-odds-api.com).

    Reads the key from ODDS_API_KEY. Each call uses your plan's request
    credits, so the engine only calls it every `refresh_seconds`.
    Untested here: no key was used to build it.
    """

    name = "the-odds-api"
    BASE = "https://api.the-odds-api.com/v4/sports/cricket_big_bash/odds/"

    def __init__(self, regions: str = "au", refresh_seconds: int = 300):
        self.key = os.environ.get("ODDS_API_KEY")
        if not self.key:
            raise RuntimeError("ODDS_API_KEY is not set")
        self.regions = regions
        self.refresh_seconds = refresh_seconds
        self._cache: tuple[float, list] | None = None

    def _events(self) -> list:
        import time

        now = time.time()
        if self._cache and now - self._cache[0] < self.refresh_seconds:
            return self._cache[1]
        q = urllib.parse.urlencode({"apiKey": self.key, "regions": self.regions,
                                    "markets": "h2h", "oddsFormat": "decimal"})
        with urllib.request.urlopen(self.BASE + "?" + q, timeout=20) as resp:  # noqa: S310
            data = json.load(resp)
        self._cache = (now, data)
        return data

    def prices(self, home: str, away: str) -> list[Price]:
        out = []
        for ev in self._events():
            teams = {ev.get("home_team"), ev.get("away_team")}
            if not ({home, away} <= teams):
                continue
            for bm in ev.get("bookmakers", []):
                for mk in bm.get("markets", []):
                    if mk.get("key") != "h2h":
                        continue
                    for oc in mk.get("outcomes", []):
                        out.append(Price("match_winner", oc["name"], float(oc["price"]),
                                         bookmaker=bm.get("title", "")))
        return out


def make_provider(cfg: dict) -> OddsProvider:
    kind = (cfg or {}).get("provider", "none")
    if kind == "the-odds-api":
        return TheOddsApi(regions=cfg.get("regions", "au"),
                          refresh_seconds=int(cfg.get("refresh_seconds", 300)))
    return NoOdds()
