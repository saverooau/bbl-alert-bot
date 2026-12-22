"""Export a compact copy of the history model for the phone app.

The app works offline from this JSON: win-chance formulas per over, and for
each over and wickets-down, how many more runs (or sixes) past innings went
on to score.
"""

from __future__ import annotations

import json
import statistics
from collections import defaultdict
from pathlib import Path

from .cricsheet import Match
from .history import HistoryModel, _now

QUANTILES = [i / 20 for i in range(21)]
PROJ_METRICS = {"total": (1,), "first_six": (1, 2), "first_wicket": (1, 2), "sixes": (1,)}


def _quantiles(vals: list[int]) -> list[float]:
    v = sorted(vals)
    out = []
    for q in QUANTILES:
        pos = q * (len(v) - 1)
        lo = int(pos)
        hi = min(lo + 1, len(v) - 1)
        out.append(round(v[lo] + (v[hi] - v[lo]) * (pos - lo), 1))
    return out


def build(matches: list[Match], min_n: int = 30) -> dict:
    model = HistoryModel(matches)
    win = {}
    for inn in (1, 2):
        win[str(inn)] = []
        for over in range(20):
            fit = model._win_fit(inn, over)
            win[str(inn)].append(None if fit is None else [round(x, 5) for x in fit[0]] + [fit[1]])
    proj: dict = {}
    for metric, innings_list in PROJ_METRICS.items():
        proj[metric] = {}
        for inn in innings_list:
            cells = {}
            for over in range(6 if metric == "first_six" else 20):
                by_w = defaultdict(list)
                ids = defaultdict(set)
                for b in range(over * 6, over * 6 + 6):
                    for r in model.by_balls.get((inn, b), ()):
                        if metric == "first_wicket" and not r.fw_open:
                            continue
                        by_w[r.wickets].append(r.final[metric] - _now(r, metric))
                        ids[r.wickets].add(r.match_id)
                row = {}
                for w in range(10):
                    vals, n = list(by_w.get(w, [])), len(ids.get(w, ()))
                    k = 1
                    while n < min_n and k <= 2:  # borrow from neighbouring wickets
                        for ww in (w - k, w + k):
                            vals += by_w.get(ww, [])
                            n += len(ids.get(ww, ()))
                        k += 1
                    if vals and n >= 10:
                        row[str(w)] = {"n": n, "q": _quantiles(vals)}
                cells[str(over)] = row
            proj[metric][str(inn)] = cells
    # first-wicket runs by team and venue, last 4 seasons
    seasons = sorted({m.season for m in matches})[-4:]
    team, venue = defaultdict(list), defaultdict(list)
    for m in matches:
        if m.season not in seasons:
            continue
        for inn in m.innings[:2]:
            runs, fw = 0, None
            for d in inn.deliveries:
                runs += d.runs_total
                if d.wicket:
                    fw = runs
                    break
            fw = runs if fw is None else fw
            team[inn.team].append(fw)
            venue[m.venue.split(",")[0]].append(fw)
    stats = {
        "seasons": seasons,
        "first_wicket_team": sorted([[t, statistics.median(v), len(v)] for t, v in team.items()], key=lambda x: x[1]),
        "first_wicket_venue": sorted([[t, statistics.median(v), len(v)] for t, v in venue.items() if len(v) >= 10],
                                     key=lambda x: x[1]),
    }
    return {"built_from": f"{matches[0].date} to {matches[-1].date}", "matches": model.matches_used,
            "quantiles": QUANTILES, "win": win, "proj": proj, "stats": stats}


def export(matches: list[Match], path: Path) -> Path:
    """Write model.json, and app/index.html from app/template.html if it's there."""
    data = json.dumps(build(matches), separators=(",", ":"))
    path.write_text(data)
    tpl = path.parent / "template.html"
    if tpl.exists():
        html = tpl.read_text().replace("__MODEL__", data.replace("<", "\\u003c"))
        (path.parent / "index.html").write_text(html)
    return path
