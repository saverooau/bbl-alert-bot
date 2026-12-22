"""Pattern tables built from Cricsheet history.

The approach is deliberately simple and easy to check: to estimate anything
about a live innings, find past BBL innings that were in a similar spot
(same balls bowled, close score, same wickets) and look at what happened
next. Every estimate carries its sample size, so you can see how much
history sits behind it. If too few past innings match, the search widens
step by step and the alert says how wide it had to go.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable

from .cricsheet import Match
from .state import FIRST_SIX_OVERS, LiveState, innings_states

# (balls +/-, runs +/-, wickets +/-), tried in order until enough samples.
TOLERANCE_STEPS = [(3, 10, 0), (3, 15, 0), (6, 20, 0), (6, 25, 1), (12, 40, 1), (18, 60, 2)]

METRICS = ("total", "first_wicket", "first_six", "sixes", "fours")


@dataclass
class Rec:
    match_id: str
    season: str
    innings: int
    balls: int
    runs: int
    wickets: int
    needed: int | None  # 2nd innings only
    fw_open: bool  # True while the 1st wicket hasn't fallen
    first_six: int
    sixes: int
    fours: int
    final: dict  # metric -> final value
    batting_won: bool


@dataclass
class Estimate:
    n: int
    values: list[float] = field(default_factory=list)
    prob: float | None = None
    widened: int = 0  # 0 = tightest match, higher = searched wider

    @property
    def median(self) -> float | None:
        return statistics.median(self.values) if self.values else None

    def p_over(self, line: float) -> float | None:
        if not self.values:
            return None
        return sum(1 for v in self.values if v > line) / len(self.values)

    def pct(self, q: float) -> float | None:
        if not self.values:
            return None
        v = sorted(self.values)
        return v[min(len(v) - 1, int(q * len(v)))]


class HistoryModel:
    def __init__(self, matches: list[Match], min_samples: int = 40, exclude: set[str] | None = None):
        self.min_samples = min_samples
        self.by_balls: dict[tuple[int, int], list[Rec]] = defaultdict(list)
        self.matches_used = 0
        self._fits: dict = {}
        exclude = exclude or set()
        for m in matches:
            if not m.clean or m.match_id in exclude:
                continue
            self.matches_used += 1
            for idx in (0, 1):
                self._add_innings(m, idx)

    def _add_innings(self, m: Match, idx: int) -> None:
        states = list(innings_states(m, idx))
        end = states[-1]
        final = {
            "total": end.runs,
            # if no wicket fell, the opening stand is the whole total
            "first_wicket": end.first_wicket_runs if end.first_wicket_runs is not None else end.runs,
            "first_six": end.runs_first_six,
            "sixes": end.sixes,
            "fours": end.fours,
        }
        won = m.winner == m.innings[idx].team
        seen_balls = set()
        # keep the last state for each legal-ball count (after extras settle)
        for s in reversed(states):
            if s.balls in seen_balls:
                continue
            seen_balls.add(s.balls)
            self.by_balls[(idx + 1, s.balls)].append(
                Rec(
                    match_id=m.match_id,
                    season=m.season,
                    innings=idx + 1,
                    balls=s.balls,
                    runs=s.runs,
                    wickets=s.wickets,
                    needed=(s.target - s.runs) if s.target is not None else None,
                    fw_open=s.first_wicket_runs is None,
                    first_six=s.runs_first_six,
                    sixes=s.sixes,
                    fours=s.fours,
                    final=final,
                    batting_won=won,
                )
            )

    # ---- core search -------------------------------------------------
    def _search(self, innings: int, balls: int, key: Callable[[Rec], float], target_val: float,
                wickets: int | None, extra: Callable[[Rec], bool] | None = None):
        for step, (db, dr, dw) in enumerate(TOLERANCE_STEPS):
            found = []
            for b in range(max(0, balls - db), min(120, balls + db) + 1):
                for r in self.by_balls.get((innings, b), ()):
                    if abs(key(r) - target_val) > dr:
                        continue
                    if wickets is not None and abs(r.wickets - wickets) > dw:
                        continue
                    if extra and not extra(r):
                        continue
                    found.append(r)
            if len(found) >= self.min_samples or step == len(TOLERANCE_STEPS) - 1:
                return found, step
        return [], len(TOLERANCE_STEPS) - 1

    # ---- public estimates --------------------------------------------
    def win_prob(self, s: LiveState) -> Estimate:
        """Chance that the batting team wins from here.

        Uses a small logistic model fitted separately for each over of each
        innings (score/runs needed and wickets as inputs). That keeps the
        chance smooth from ball to ball instead of jumping around when the
        set of matching past innings changes.
        """
        if s.innings == 2 and s.target is not None:
            needed = s.target - s.runs
            if needed <= 0:
                return Estimate(n=0, prob=1.0)
            if s.balls >= 120 or s.wickets >= 10:
                return Estimate(n=0, prob=0.0)
            x0 = needed
        else:
            x0 = s.runs
        over = min(19, s.balls // 6)
        fit = self._win_fit(s.innings if s.target is not None or s.innings == 1 else 1, over)
        if fit is None:
            return Estimate(n=0)
        w, n = fit
        x = [1.0, x0 / 50, s.wickets / 5, (s.balls - over * 6) / 6]
        return Estimate(n=n, prob=_sigmoid(sum(a * b for a, b in zip(w, x))))

    def _win_fit(self, innings: int, over: int):
        key = (innings, over)
        if key in self._fits:
            return self._fits[key]
        X, y, ids = [], [], set()
        for b in range(max(0, over * 6 - 6), min(120, over * 6 + 12)):
            for r in self.by_balls.get((innings, b), ()):
                if innings == 2 and (r.needed is None or r.needed <= 0 or r.wickets >= 10):
                    continue
                x0 = r.needed if innings == 2 else r.runs
                X.append([1.0, x0 / 50, r.wickets / 5, (b - over * 6) / 6])
                y.append(1.0 if r.batting_won else 0.0)
                ids.add(r.match_id)
        fit = (_logistic(X, y), len(ids)) if len(ids) >= 20 else None
        self._fits[key] = fit
        return fit

    def projection(self, s: LiveState, metric: str) -> Estimate | None:
        """Distribution of where `metric` ends up, given the state now.

        Returns None when the market is already settled or doesn't apply.
        """
        if metric == "total":
            if s.innings != 1:
                return None
            cur, key, extra = s.runs, (lambda r: r.runs), None
        elif metric == "first_wicket":
            if s.first_wicket_runs is not None:
                return None
            cur, key, extra = s.runs, (lambda r: r.runs), (lambda r: r.fw_open)
        elif metric == "first_six":
            if s.balls >= FIRST_SIX_OVERS:
                return None
            cur, key, extra = s.runs_first_six, (lambda r: r.first_six), None
        elif metric in ("sixes", "fours"):
            if s.innings != 1:
                return None
            cur = getattr(s, metric)
            # match on score, and keep only innings with about the same count so far
            key = (lambda r: r.runs)
            extra = (lambda r, m=metric, c=cur: abs(getattr(r, m) - c) <= 1)
            recs, step = self._search(s.innings, s.balls, key, s.runs, s.wickets, extra)
            values = [cur + (r.final[metric] - _now(r, metric)) for r in recs]
            return Estimate(n=len(values), values=values, widened=step)
        else:
            raise ValueError(f"unknown metric {metric}")
        # wickets matter for everything except the first-wicket market (always 0 there)
        recs, step = self._search(s.innings, s.balls, key, cur, s.wickets, extra)
        values = [cur + (r.final[metric] - _now(r, metric)) for r in recs]
        return Estimate(n=len(values), values=values, widened=step)


def _now(r: Rec, metric: str) -> int:
    return {
        "total": r.runs,
        "first_wicket": r.runs,
        "first_six": r.first_six,
        "sixes": r.sixes,
        "fours": r.fours,
    }[metric]


def _sigmoid(z: float) -> float:
    if z < -30:
        return 0.0
    if z > 30:
        return 1.0
    return 1 / (1 + math.exp(-z))


def _logistic(X: list[list[float]], y: list[float], ridge: float = 1.0, iters: int = 25) -> list[float]:
    """Plain logistic regression by Newton's method (no numpy needed)."""
    k = len(X[0])
    w = [0.0] * k
    for _ in range(iters):
        g = [-ridge * wi for wi in w]
        g[0] += ridge * w[0]  # don't shrink the intercept
        H = [[(ridge if i == j and i else 0.0) for j in range(k)] for i in range(k)]
        for xi, yi in zip(X, y):
            p = _sigmoid(sum(a * b for a, b in zip(w, xi)))
            d = yi - p
            v = p * (1 - p)
            for i in range(k):
                g[i] += d * xi[i]
                for j in range(k):
                    H[i][j] += v * xi[i] * xi[j]
        step = _solve(H, g)
        w = [a + b for a, b in zip(w, step)]
        if max(abs(x) for x in step) < 1e-6:
            break
    return w


def _solve(A: list[list[float]], b: list[float]) -> list[float]:
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(M[r][c]))
        M[c], M[piv] = M[piv], M[c]
        if abs(M[c][c]) < 1e-12:
            return [0.0] * n
        for r in range(n):
            if r != c:
                f = M[r][c] / M[c][c]
                for j in range(c, n + 1):
                    M[r][j] -= f * M[c][j]
    return [M[i][n] / M[i][i] for i in range(n)]
