"""The alert engine: live state in, alerts out.

Alert types
  1. Wicket: who's out, the new score, and the updated chances.
  2. Innings break / result.
  3. Win swing: the batting side's chance moved a lot since the last alert.
  4. Strong pattern: a market (innings total, first-wicket runs, runs in
     overs 1-6, sixes, fours) is very likely to go over or under a line,
     based on enough similar past innings.
  5. Value: our chance beats the bookmaker's price by a margin. Only fires
     when an odds feed is switched on (see odds.py).

Every alert shows how many past innings the number is based on.
The engine never places, closes or cashes out a bet.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .history import Estimate, HistoryModel
from .notify import Notifier
from .odds import NoOdds, OddsProvider, Price
from .state import LiveState

MARKET_NAMES = {
    "total": "innings total",
    "first_wicket": "first-wicket runs",
    "first_six": "runs in overs 1-6",
    "sixes": "sixes in the innings",
    "fours": "fours in the innings",
}

DEFAULT_CONFIG = {
    "alerts": {"wickets": True, "innings_end": True, "win_swing": 0.15, "swing_gap_balls": 6,
               "strong_signal": 0.75, "max_widen": 3, "min_samples": 40},
    "markets": {"total_lines": [160.5, 170.5], "first_wicket_lines": [20.5, 30.5],
                "first_six_lines": [45.5], "sixes_lines": [6.5], "fours_lines": []},
    "value": {"min_edge": 0.05, "min_samples": 60},
}


@dataclass
class _Memory:
    wickets: dict = field(default_factory=dict)  # innings -> wickets alerted
    innings_seen: set = field(default_factory=set)
    last_win: dict = field(default_factory=dict)  # innings -> prob at last alert
    last_swing_ball: dict = field(default_factory=dict)  # innings -> balls at last swing alert
    strong_sent: set = field(default_factory=set)
    value_sent: dict = field(default_factory=dict)  # key -> edge at last alert
    finished: bool = False


def _pct(p: float | None) -> str:
    return "?" if p is None else f"{round(p * 100)}%"


def _merge(base: dict, extra: dict | None) -> dict:
    out = {k: dict(v) for k, v in base.items()}
    for k, v in (extra or {}).items():
        if isinstance(v, dict):
            out.setdefault(k, {}).update(v)
    return out


class AlertEngine:
    def __init__(self, model: HistoryModel, notifier: Notifier,
                 odds: OddsProvider | None = None, config: dict | None = None):
        self.model = model
        self.notifier = notifier
        self.odds = odds or NoOdds()
        self.cfg = _merge(DEFAULT_CONFIG, config)
        self.mem: dict[str, _Memory] = {}

    # ------------------------------------------------------------------
    def process(self, s: LiveState) -> list[tuple[str, str]]:
        mem = self.mem.setdefault(s.match_key, _Memory())
        if mem.finished:
            return []
        a = self.cfg["alerts"]
        alerts: list[tuple[str, str]] = []
        win = self.model.win_prob(s)

        # innings break: first time we see the 2nd innings
        if s.innings not in mem.innings_seen:
            mem.innings_seen.add(s.innings)
            mem.wickets.setdefault(s.innings, s.wickets)
            mem.last_win[s.innings] = win.prob
            if s.innings == 2 and a["innings_end"]:
                alerts.append(self._innings_break(s, win))

        # wickets
        if a["wickets"] and s.wickets > mem.wickets.get(s.innings, 0):
            alerts.append(self._wicket(s, win))
            mem.wickets[s.innings] = s.wickets
            mem.last_win[s.innings] = win.prob

        # big swing in the win chance
        last = mem.last_win.get(s.innings)
        gap_ok = s.balls - mem.last_swing_ball.get(s.innings, -99) >= a["swing_gap_balls"]
        if win.prob is not None and last is not None and win.n >= a["min_samples"] \
                and gap_ok and abs(win.prob - last) >= a["win_swing"]:
            alerts.append((
                f"Swing: {s.batting_team} now {_pct(win.prob)} to win",
                f"{s.batting_team} {s.score_text}{self._chase_text(s)}. "
                f"Was {_pct(last)} at the last alert. Model fitted on {win.n} past innings at this stage.",
            ))
            mem.last_win[s.innings] = win.prob
            mem.last_swing_ball[s.innings] = s.balls

        alerts += self._strong_patterns(s, mem)
        alerts += self._value(s, win, mem)

        if s.finished and s.innings == 2 and a["innings_end"]:
            mem.finished = True
            alerts.append(self._result(s))

        for title, body in alerts:
            self.notifier.send(title, body)
        return alerts

    def card_text(self, s: LiveState) -> str:
        """The live scoreboard: score, win chance and where markets are heading."""
        win = self.model.win_prob(s)
        lines = [f"🏏 LIVE  {s.batting_team} v {s.bowling_team}",
                 f"{s.batting_team} {s.score_text}{self._chase_text(s)}",
                 f"{s.batting_team} win chance: {_pct(win.prob)}"]
        for metric, label in (("total", "Total"), ("first_wicket", "1st-wicket runs"),
                              ("first_six", "Overs 1-6 runs"), ("sixes", "Sixes")):
            e = self.model.projection(s, metric)
            if e and e.n:
                lines.append(f"{label}: about {round(e.median)} ({round(e.pct(0.25))}-{round(e.pct(0.75))}, {e.n} past)")
        if s.batters:
            lines.append("In: " + ", ".join(b for b in s.batters if b))
        lines.append("Updates itself. Alerts come as separate messages.")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    def _chase_text(self, s: LiveState) -> str:
        if s.innings == 2 and s.target is not None:
            return f", needs {s.runs_needed} off {s.balls_left}"
        return ""

    def _projection_line(self, s: LiveState) -> str:
        if s.innings != 1 or s.wickets >= 10 or s.finished:
            return ""
        e = self.model.projection(s, "total")
        if not e or not e.n:
            return ""
        return (f"\nProjected total: {round(e.median)} "
                f"(middle half {round(e.pct(0.25))} to {round(e.pct(0.75))}), from {e.n} past innings.")

    def _wicket(self, s: LiveState, win: Estimate) -> tuple[str, str]:
        w = s.last_wicket or {}
        who = w.get("player_out") or "Wicket"
        how = f" ({w['kind']})" if w.get("kind") else ""
        body = f"{s.batting_team} {s.score_text}{self._chase_text(s)}."
        if s.wickets == 1 and s.first_wicket_runs is not None:
            body += f"\nFirst wicket fell at {s.first_wicket_runs}."
        body += (f"\n{s.batting_team} chance to win: {_pct(win.prob)}"
                 f" (model fitted on {win.n} past innings at this stage).")
        body += self._projection_line(s)
        return f"WICKET: {who}{how}", body

    def _innings_break(self, s: LiveState, win: Estimate) -> tuple[str, str]:
        first = s.target - 1 if s.target else None
        return (
            f"Innings break: {s.batting_team} need {s.target}",
            f"{s.bowling_team} made {first}. {s.batting_team} chance to win the chase: "
            f"{_pct(win.prob)} (from {win.n} past chases).",
        )

    def _result(self, s: LiveState) -> tuple[str, str]:
        if s.target is not None and s.runs >= s.target:
            winner = s.batting_team
        elif s.target is not None and s.runs == s.target - 1:
            winner = "Tie"
        else:
            winner = s.bowling_team
        return (f"Result: {winner}" + ("" if winner == "Tie" else " won"),
                f"Final score in the chase: {s.batting_team} {s.score_text}.")

    def _strong_patterns(self, s: LiveState, mem: _Memory) -> list[tuple[str, str]]:
        a, mk = self.cfg["alerts"], self.cfg["markets"]
        out = []
        for metric in MARKET_NAMES:
            lines = mk.get(f"{metric}_lines") or []
            if not lines:
                continue
            e = self.model.projection(s, metric)
            if not e or e.n < a["min_samples"] or e.widened > a["max_widen"]:
                continue
            for line in lines:
                p = e.p_over(line)
                if p is None:
                    continue
                side = "over" if p >= a["strong_signal"] else "under" if p <= 1 - a["strong_signal"] else None
                if not side:
                    continue
                key = (s.innings, metric, line, side)
                if key in mem.strong_sent:
                    continue
                mem.strong_sent.add(key)
                chance = p if side == "over" else 1 - p
                out.append((
                    f"Pattern: {MARKET_NAMES[metric]} {side} {line} ({_pct(chance)})",
                    f"{s.batting_team} {s.score_text}. In {e.n} similar past innings, "
                    f"{MARKET_NAMES[metric]} finished {side} {line} {_pct(chance)} of the time "
                    f"(middle value {e.median:g}).",
                ))
        return out

    def _value(self, s: LiveState, win: Estimate, mem: _Memory) -> list[tuple[str, str]]:
        v = self.cfg["value"]
        try:
            prices = self.odds.prices(s.batting_team, s.bowling_team)
        except Exception as exc:  # odds feed down: keep alerting without it
            print(f"[odds] skipped: {exc}")
            return []
        out = []
        for pr in prices:
            p, n = self._our_chance(s, pr, win)
            if p is None or n < v["min_samples"]:
                continue
            edge = p * pr.decimal_odds - 1
            key = (s.innings, pr.market, pr.selection, pr.line, pr.bookmaker)
            prev = mem.value_sent.get(key)
            if edge < v["min_edge"] or (prev is not None and edge < prev + 0.05):
                continue
            mem.value_sent[key] = edge
            line = f" {pr.line}" if pr.line is not None else ""
            out.append((
                f"Value: {pr.selection}{line} at {pr.decimal_odds:.2f} ({pr.bookmaker})",
                f"Our chance {_pct(p)} vs the price's {_pct(pr.implied)} (edge {edge * 100:.0f}%), "
                f"from {n} similar past innings. {s.batting_team} {s.score_text}.\n"
                "Information only: online in-play betting isn't allowed in Australia.",
            ))
        return out

    def _our_chance(self, s: LiveState, pr: Price, win: Estimate):
        if pr.market == "match_winner":
            if win.prob is None:
                return None, 0
            p = win.prob if pr.selection == s.batting_team else 1 - win.prob
            return p, win.n
        e = self.model.projection(s, pr.market)
        if not e or pr.line is None or not e.n:
            return None, 0
        p = e.p_over(pr.line)
        return (p if pr.selection == "over" else 1 - p), e.n
