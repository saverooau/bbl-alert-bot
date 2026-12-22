"""Download and parse Cricsheet BBL ball-by-ball JSON.

Source: https://cricsheet.org/downloads/bbl_male_json.zip (free, open data).
"""

from __future__ import annotations

import json
import os
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

CRICSHEET_URL = "https://cricsheet.org/downloads/bbl_male_json.zip"
DEFAULT_DATA_DIR = Path(os.environ.get("BBL_DATA_DIR", "data"))


@dataclass
class Delivery:
    over: int  # 0-based over number
    legal: bool  # False for wides and no-balls
    runs_total: int
    runs_batter: int
    batter: str
    bowler: str
    non_striker: str
    wicket: bool = False
    player_out: str | None = None
    wicket_kind: str | None = None
    wide: bool = False


@dataclass
class Innings:
    team: str
    deliveries: list[Delivery]
    target_runs: int | None = None
    target_overs: float | None = None


@dataclass
class Match:
    match_id: str
    date: str
    season: str
    venue: str
    teams: list[str]
    winner: str | None
    method: str | None  # e.g. "D/L" when rain-affected
    overs: int
    innings: list[Innings] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        """A full 20-over match with a result and no rain rule."""
        if self.winner is None or self.method is not None or self.overs != 20:
            return False
        if len(self.innings) < 2:
            return False
        t = self.innings[1].target_overs
        return t is None or t >= 20


def download(data_dir: Path = DEFAULT_DATA_DIR, url: str = CRICSHEET_URL) -> Path:
    """Download and unzip the BBL archive. Returns the folder of JSON files."""
    data_dir.mkdir(parents=True, exist_ok=True)
    zip_path = data_dir / "bbl_male_json.zip"
    out_dir = data_dir / "cricsheet_json"
    urllib.request.urlretrieve(url, zip_path)  # noqa: S310 (fixed https URL)
    with zipfile.ZipFile(zip_path) as zf:
        for name in zf.namelist():
            # only plain .json/.txt files, no paths outside out_dir
            base = os.path.basename(name)
            if not base or not base.endswith((".json", ".txt")):
                continue
            out_dir.mkdir(parents=True, exist_ok=True)
            with zf.open(name) as src, open(out_dir / base, "wb") as dst:
                dst.write(src.read())
    return out_dir


def parse_match(path: Path) -> Match:
    d = json.loads(Path(path).read_text())
    info = d["info"]
    outcome = info.get("outcome", {})
    m = Match(
        match_id=Path(path).stem,
        date=info["dates"][0],
        season=str(info.get("season", "")),
        venue=info.get("venue", ""),
        teams=list(info.get("teams", [])),
        winner=outcome.get("winner"),
        method=outcome.get("method"),
        overs=int(info.get("overs", 20)),
    )
    for inn in d.get("innings", []):
        if inn.get("super_over"):
            continue
        dels: list[Delivery] = []
        for over in inn.get("overs", []):
            for dv in over["deliveries"]:
                extras = dv.get("extras", {})
                legal = "wides" not in extras and "noballs" not in extras
                wickets = dv.get("wickets", [])
                dels.append(
                    Delivery(
                        over=int(over["over"]),
                        legal=legal,
                        runs_total=int(dv["runs"]["total"]),
                        runs_batter=int(dv["runs"]["batter"]),
                        batter=dv["batter"],
                        bowler=dv["bowler"],
                        non_striker=dv["non_striker"],
                        wicket=bool(wickets),
                        player_out=wickets[0]["player_out"] if wickets else None,
                        wicket_kind=wickets[0]["kind"] if wickets else None,
                        wide="wides" in extras,
                    )
                )
        target = inn.get("target", {})
        m.innings.append(
            Innings(
                team=inn["team"],
                deliveries=dels,
                target_runs=target.get("runs"),
                target_overs=target.get("overs"),
            )
        )
    return m


def load_matches(json_dir: Path, since: str | None = None) -> list[Match]:
    """Load all matches, oldest first. `since` is an ISO date like 2020-12-01."""
    out = []
    for p in sorted(Path(json_dir).glob("*.json")):
        m = parse_match(p)
        if since and m.date < since:
            continue
        out.append(m)
    out.sort(key=lambda m: (m.date, m.match_id))
    return out
