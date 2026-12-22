"""Run with: python -m unittest discover -s tests"""

import json
import tempfile
import unittest
from pathlib import Path

from bbl_alert_bot.cricsheet import load_matches
from bbl_alert_bot.engine import AlertEngine
from bbl_alert_bot.history import HistoryModel
from bbl_alert_bot.live.sportmonks import LiveTracker, overs_to_balls
from bbl_alert_bot.notify import ListNotifier
from bbl_alert_bot.state import LiveState, innings_states


def _innings(team, runs_per_ball, wicket_balls=(), target=None):
    overs, i = [], 0
    for o in range(20):
        dels = []
        for _ in range(6):
            d = {"batter": f"{team} B{i % 3}", "bowler": "X", "non_striker": "Y",
                 "runs": {"batter": runs_per_ball, "extras": 0, "total": runs_per_ball}}
            if i in wicket_balls:
                d["wickets"] = [{"player_out": f"{team} B{i % 3}", "kind": "caught"}]
            dels.append(d)
            i += 1
        overs.append({"over": o, "deliveries": dels})
    inn = {"team": team, "overs": overs}
    if target:
        inn["target"] = {"runs": target, "overs": 20}
    return inn


def _write_matches(folder: Path, n: int = 30):
    for k in range(n):
        strong = k % 2 == 0
        a = _innings("A", 1, wicket_balls={10, 50})
        b = _innings("B", 2 if strong else 0, wicket_balls={5, 30, 60}, target=121)
        m = {"info": {"dates": [f"2023-01-{k + 1:02d}"], "season": "2022/23", "venue": "Ground",
                      "teams": ["A", "B"], "overs": 20,
                      "outcome": {"winner": "B" if strong else "A", "by": {"runs": 1}}},
             "innings": [a, b]}
        (folder / f"{1000 + k}.json").write_text(json.dumps(m))


class BotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        _write_matches(Path(cls.tmp.name))
        cls.matches = load_matches(Path(cls.tmp.name))
        cls.model = HistoryModel(cls.matches, min_samples=10)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_states_follow_the_score(self):
        end = list(innings_states(self.matches[0], 0))[-1]
        self.assertEqual((end.runs, end.balls, end.wickets), (120, 120, 2))
        self.assertEqual(end.first_wicket_runs, 11)
        self.assertEqual(end.runs_first_six, 36)

    def test_projection_has_sample_size(self):
        s = LiveState("t", "A", "B", 1, 60, 60, 1)
        e = self.model.projection(s, "total")
        self.assertGreaterEqual(e.n, 10)
        self.assertAlmostEqual(e.median, 120, delta=5)

    def test_chase_win_chance_moves_the_right_way(self):
        ahead = self.model.win_prob(LiveState("t", "B", "A", 2, 60, 110, 2, target=121))
        behind = self.model.win_prob(LiveState("t", "B", "A", 2, 60, 10, 2, target=121))
        self.assertGreater(ahead.prob, behind.prob)

    def test_engine_alerts_on_wicket_and_result(self):
        note = ListNotifier()
        eng = AlertEngine(self.model, note, config={"alerts": {"min_samples": 10}})
        m = self.matches[0]
        for idx in (0, 1):
            for s in innings_states(m, idx):
                eng.process(s)
        titles = [t for t, _ in note.sent]
        self.assertTrue(any(t.startswith("WICKET") for t in titles))
        self.assertTrue(any(t.startswith("Innings break") for t in titles))
        self.assertTrue(any(t.startswith("Result") for t in titles))

    def test_no_betting_code(self):
        root = Path(__file__).resolve().parents[1] / "bbl_alert_bot"
        text = " ".join(p.read_text().lower() for p in root.rglob("*.py"))
        for word in ("place_bet", "cash_out(", "cashout("):
            self.assertNotIn(word, text)


class TelegramTests(unittest.TestCase):
    def test_send_and_chat_ids_without_network(self):
        from bbl_alert_bot.notify import TelegramNotifier, telegram_chat_ids
        calls = []
        orig = TelegramNotifier._call
        TelegramNotifier._call = lambda self, m, p=None: calls.append((m, p)) or {
            "result": [{"message": {"chat": {"id": 42, "first_name": "Me"}}}]}
        try:
            TelegramNotifier(token="t", chat_id="42").send("Hi", "body")
            self.assertEqual(calls[0][0], "sendMessage")
            self.assertEqual(calls[0][1]["chat_id"], "42")
            self.assertEqual(telegram_chat_ids(token="t"), [("42", "Me")])
        finally:
            TelegramNotifier._call = orig

    def test_needs_secrets(self):
        import os
        from bbl_alert_bot.notify import TelegramNotifier
        old = {k: os.environ.pop(k, None) for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")}
        try:
            with self.assertRaises(RuntimeError):
                TelegramNotifier()
        finally:
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v


class ScheduleTests(unittest.TestCase):
    def test_cron_lines_from_timetable(self):
        import datetime as dt
        from bbl_alert_bot.schedule import cron_lines
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.jsonl"
            p.write_text('{"id": 1, "starting_at": "2026-12-23T08:15:00.000000Z", "round": "10th Match"}\n'
                         '{"id": 2, "starting_at": "2026-12-20T08:15:00.000000Z", "round": "old"}\n')
            lines = cron_lines(p, early=15, now=dt.datetime(2026, 12, 22, tzinfo=dt.timezone.utc))
        self.assertEqual(len(lines), 1)
        self.assertIn('"0 8 23 12 *"', lines[0])


class SportmonksMappingTests(unittest.TestCase):
    """Shape follows the Sportmonks v2 docs; recheck against a real dump."""

    def test_overs(self):
        self.assertEqual(overs_to_balls(10.1), 61)
        self.assertEqual(overs_to_balls("19.5"), 119)

    def test_to_state(self):
        fx = {
            "id": 5, "status": "2nd Innings",
            "localteam": {"data": {"id": 1, "name": "Sydney Sixers"}},
            "visitorteam": {"data": {"id": 2, "name": "Perth Scorchers"}},
            "runs": {"data": [
                {"team_id": 2, "inning": 1, "score": 180, "wickets": 6, "overs": 20},
                {"team_id": 1, "inning": 2, "score": 7, "wickets": 1, "overs": 0.3},
            ]},
            "balls": {"data": [
                {"ball": 0.1, "scoreboard": "S2", "team_id": 1, "score": {"data": {"runs": 4, "four": True}}},
                {"ball": 0.2, "scoreboard": "S2", "team_id": 1, "score": {"data": {"runs": 3}}},
                {"ball": 0.3, "scoreboard": "S2", "team_id": 1,
                 "score": {"data": {"runs": 0, "is_wicket": True, "name": "Catch Out"}},
                 "batsmanout": {"data": {"fullname": "Josh Philippe"}}},
            ]},
        }
        s = LiveTracker().to_state(fx)
        self.assertEqual((s.innings, s.balls, s.runs, s.wickets, s.target), (2, 3, 7, 1, 181))
        self.assertEqual(s.batting_team, "Sydney Sixers")
        self.assertEqual(s.first_wicket_runs, 7)
        self.assertEqual(s.fours, 1)
        self.assertEqual(s.last_wicket["player_out"], "Josh Philippe")


if __name__ == "__main__":
    unittest.main()
