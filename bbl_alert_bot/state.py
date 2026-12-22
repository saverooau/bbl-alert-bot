"""Match state: one snapshot of a live innings.

The same LiveState is built from three places, so the alert engine never
cares where it came from:
  * Cricsheet history (to build the pattern tables),
  * a Cricsheet replay (to test the bot offline),
  * the Sportmonks live feed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterator

from .cricsheet import Innings, Match

BALLS_PER_INNINGS = 120
FIRST_SIX_OVERS = 36  # balls


@dataclass
class LiveState:
    match_key: str
    batting_team: str
    bowling_team: str
    innings: int  # 1 or 2
    balls: int  # legal balls bowled so far
    runs: int
    wickets: int
    target: int | None = None  # runs needed to win, 2nd innings only
    first_wicket_runs: int | None = None  # score when 1st wicket fell; None if not yet
    runs_first_six: int = 0  # runs scored in overs 1-6 so far
    sixes: int = 0
    fours: int = 0
    batters: list[str] = field(default_factory=list)
    last_wicket: dict | None = None  # {"player_out", "kind", "runs", "balls"}
    finished: bool = False
    venue: str = ""
    note: str = ""

    @property
    def overs_text(self) -> str:
        return f"{self.balls // 6}.{self.balls % 6}"

    @property
    def score_text(self) -> str:
        return f"{self.runs}/{self.wickets} ({self.overs_text} ov)"

    @property
    def runs_needed(self) -> int | None:
        return None if self.target is None else self.target - self.runs

    @property
    def balls_left(self) -> int:
        return BALLS_PER_INNINGS - self.balls


def innings_states(match: Match, idx: int) -> Iterator[LiveState]:
    """Yield the state after every delivery of innings `idx` (0 or 1)."""
    inn: Innings = match.innings[idx]
    other = [t for t in match.teams if t != inn.team]
    s = LiveState(
        match_key=match.match_id,
        batting_team=inn.team,
        bowling_team=other[0] if other else "",
        innings=idx + 1,
        balls=0,
        runs=0,
        wickets=0,
        target=inn.target_runs if idx == 1 else None,
        venue=match.venue,
    )
    yield _copy(s)
    for i, d in enumerate(inn.deliveries):
        if s.balls < FIRST_SIX_OVERS:
            s.runs_first_six += d.runs_total
        s.runs += d.runs_total
        if d.legal:
            s.balls += 1
        if d.runs_batter == 6:
            s.sixes += 1
        elif d.runs_batter == 4:
            s.fours += 1
        s.batters = [d.batter, d.non_striker]
        if d.wicket:
            s.wickets += 1
            if s.first_wicket_runs is None:
                s.first_wicket_runs = s.runs
            s.last_wicket = {
                "player_out": d.player_out,
                "kind": d.wicket_kind,
                "runs": s.runs,
                "balls": s.balls,
            }
        else:
            s.last_wicket = None
        last = i == len(inn.deliveries) - 1
        s.finished = last
        yield _copy(s)


def _copy(s: LiveState) -> LiveState:
    return LiveState(**{**s.__dict__, "batters": list(s.batters)})
