"""Honest check: train on earlier seasons, test on a later one.

Shows whether the chances the bot gives are well calibrated (when it says
70%, does it happen about 70% of the time?). This does NOT show profit:
that needs historical bookmaker prices, which we don't have yet.
"""

from __future__ import annotations

from collections import defaultdict

from .cricsheet import Match
from .history import HistoryModel
from .state import innings_states

CHECK_OVERS = (6, 10, 15)


def evaluate(matches: list[Match], test_season: str, min_samples: int = 40) -> str:
    train = [m for m in matches if m.season < test_season]
    test = [m for m in matches if m.season == test_season and m.clean]
    if not train or not test:
        return f"Need matches before and in {test_season}."
    model = HistoryModel(train, min_samples=min_samples)
    preds = []  # (prob, outcome)
    for m in test:
        for idx in (0, 1):
            won = m.winner == m.innings[idx].team
            at = {s.balls: s for s in innings_states(m, idx)}  # last state at each ball count
            for o in CHECK_OVERS:
                s = at.get(o * 6)
                if s is None or (s.target and s.runs >= s.target):
                    continue
                e = model.win_prob(s)
                if e.prob is not None:
                    preds.append((e.prob, won))
    brier = sum((p - o) ** 2 for p, o in preds) / len(preds)
    base = sum(o for _, o in preds) / len(preds)
    brier_base = sum((base - o) ** 2 for _, o in preds) / len(preds)
    buckets = defaultdict(list)
    for p, o in preds:
        buckets[min(9, int(p * 10))].append(o)
    out = [f"Win-chance check: trained on {model.matches_used} matches before {test_season}, "
           f"tested on {len(test)} matches in {test_season} at overs {CHECK_OVERS}.",
           f"  Brier score {brier:.3f} (lower is better; a coin-flip guess of {base:.0%} scores {brier_base:.3f})",
           "  When the bot said ... it happened:"]
    for b in sorted(buckets):
        v = buckets[b]
        out.append(f"    {b * 10:3d}-{b * 10 + 9}%: {sum(v) / len(v):4.0%} of {len(v)}")
    return "\n".join(out)
