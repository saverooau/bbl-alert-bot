"""Plain-text history reports (the analyses we ran by hand, as code)."""

from __future__ import annotations

import statistics
from collections import defaultdict

from .cricsheet import Match
from .state import innings_states


def _summary(vals: list[int], lines: list[float]) -> str:
    if not vals:
        return "no data"
    parts = [f"{len(vals)} innings", f"median {statistics.median(vals):g}",
             f"average {statistics.mean(vals):.1f}"]
    parts += [f"over {ln}: {sum(v > ln for v in vals) / len(vals):.0%}" for ln in lines]
    return ", ".join(parts)


def first_wicket_report(matches: list[Match], lines=(10.5, 20.5, 30.5)) -> str:
    vals, by_team, by_venue = [], defaultdict(list), defaultdict(list)
    for m in matches:
        for inn in m.innings[:2]:
            runs, fw = 0, None
            for d in inn.deliveries:
                runs += d.runs_total
                if d.wicket:
                    fw = runs
                    break
            fw = runs if fw is None else fw
            vals.append(fw)
            by_team[inn.team].append(fw)
            by_venue[m.venue.split(",")[0]].append(fw)
    out = ["First-wicket runs", "  all: " + _summary(vals, list(lines))]
    out.append("  by team (median):")
    for t, v in sorted(by_team.items(), key=lambda kv: statistics.median(kv[1])):
        out.append(f"    {t:24s} {statistics.median(v):5.1f}  ({len(v)} innings)")
    out.append("  by venue (median, 10+ innings):")
    for t, v in sorted(by_venue.items(), key=lambda kv: statistics.median(kv[1])):
        if len(v) >= 10:
            out.append(f"    {t[:40]:40s} {statistics.median(v):5.1f}  ({len(v)} innings)")
    return "\n".join(out)


def chase_report(matches: list[Match], at_over: int = 9) -> str:
    """Score/wickets after `at_over` overs vs runs scored in the rest of the chase."""
    rows = []
    for m in matches:
        if not m.clean:
            continue
        states = list(innings_states(m, 1))
        at = next((s for s in states if s.balls == at_over * 6), None)
        if not at:
            continue
        end = states[-1]
        rows.append((at.runs, at.wickets, end.runs - at.runs, m.winner == m.innings[1].team, end.balls))
    out = [f"Chases: runs in the rest of the innings after {at_over} overs ({len(rows)} chases)"]
    for w in range(0, 7):
        r = [x for x in rows if x[1] == w]
        if len(r) < 5:
            continue
        rest = [x[2] for x in r if x[4] >= 119 or not x[3]]  # innings that ran full length or were lost
        win = sum(x[3] for x in r) / len(r)
        med = statistics.median(rest) if rest else float("nan")
        out.append(f"  {w} down: {len(r):3d} chases, won {win:.0%}, median runs still to come {med:g}")
    return "\n".join(out)


def batter_report(matches: list[Match], from_over: int = 11, min_balls: int = 60, top: int = 30) -> str:
    """Strike rate in overs `from_over`-20 (1-based)."""
    runs, balls = defaultdict(int), defaultdict(int)
    for m in matches:
        for inn in m.innings[:2]:
            for d in inn.deliveries:
                if d.over + 1 < from_over:
                    continue
                runs[d.batter] += d.runs_batter
                if not d.wide:  # wides don't count as balls faced
                    balls[d.batter] += 1
    rows = [(runs[p] * 100 / balls[p], p, balls[p]) for p in balls if balls[p] >= min_balls]
    rows.sort(reverse=True)
    out = [f"Strike rate in overs {from_over}-20 (min {min_balls} balls)"]
    out += [f"  {p:24s} {sr:6.1f}  ({b} balls)" for sr, p, b in rows[:top]]
    return "\n".join(out)
