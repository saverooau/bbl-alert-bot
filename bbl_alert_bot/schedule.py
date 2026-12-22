"""Turn the BBL timetable into start times in the Watch a match workflow.

GitHub Actions only starts scheduled runs from times written in the
workflow file, so each game gets its own line, a few minutes before it
starts. Refresh after timetable changes:
    python -m bbl_alert_bot timetable --to 2027-02-28 | sed 's/^FIXTURE //' > timetable.jsonl
    python -m bbl_alert_bot sync-schedule
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

START = "    # timetable start"
END = "    # timetable end"


def cron_lines(timetable: Path, early: int = 15, now: dt.datetime | None = None) -> list[str]:
    now = now or dt.datetime.now(dt.timezone.utc)
    out = []
    for line in timetable.read_text().splitlines():
        if not line.strip():
            continue
        fx = json.loads(line)
        start = dt.datetime.fromisoformat(str(fx["starting_at"]).replace("Z", "+00:00"))
        if start < now:
            continue
        t = start - dt.timedelta(minutes=early)
        local = start.astimezone(dt.timezone(dt.timedelta(hours=11)))
        out.append(f'    - cron: "{t.minute} {t.hour} {t.day} {t.month} *"   '
                   f'# {fx.get("round", "")}, {local:%a %d %b %I:%M %p} Sydney')
    return out


def sync(timetable: Path, workflow: Path, early: int = 15) -> int:
    lines = cron_lines(timetable, early)
    text = workflow.read_text()
    a, b = text.index(START), text.index(END)
    text = text[:a] + START + "\n" + "\n".join(lines) + "\n" + text[b:]
    workflow.write_text(text)
    return len(lines)
