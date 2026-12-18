import unittest
from datetime import date, timedelta

from harnesstat import cli, profile, term  # noqa: F401  (importing cli catches syntax newer than 3.11)


def summary(**over):
    t = {"n": 100, "in_tok": 1000, "out_tok": 2000, "cache_read": 500_000, "cache_write": 0, "reasoning": 0, "cost": 0, "unpriced": []}
    base = {"tools": {"claude": t}, "models": {"m1": t, "m2": t}, "daily": [], "heat": [], "session_count": 5}
    base.update(over)
    return base


class ProfileTest(unittest.TestCase):
    def test_level_curve_and_next_threshold(self):
        lvl, floor, nxt = profile.level_of(100_000)
        self.assertEqual((lvl, floor, nxt), (2, 100_000, 225_000))
        self.assertEqual(profile.level_of(0)[0], 1)

    def test_xp_weights_output_over_cache(self):
        t = {"in_tok": 10, "out_tok": 10, "cache_read": 1000, "cache_write": 0}
        self.assertEqual(profile.xp_of(t), 10 + 40 + 10)

    def test_streaks(self):
        today = date.today()
        days = [(today - timedelta(days=i)).isoformat() for i in (0, 1, 2, 10, 11)]
        self.assertEqual(profile.streaks(days), (3, 3))
        old = [(today - timedelta(days=i)).isoformat() for i in (5, 6)]
        self.assertEqual(profile.streaks(old), (2, 0))
        self.assertEqual(profile.streaks([]), (0, 0))

    def test_chronotype_and_badges(self):
        heat = [{"dow": 1, "hour": 2, "n": 150}, {"dow": 6, "hour": 3, "n": 60}]
        daily = [{"day": "2026-01-01", "n": 600}]
        p = profile.build(summary(heat=heat, daily=daily))
        self.assertTrue(p["title"].startswith("Night-Owl"))
        got = {b["name"]: b["unlocked"] for b in p["badges"]}
        self.assertTrue(got["Night shift"])
        self.assertTrue(got["Heavy day"])
        self.assertTrue(got["Weekend warrior"])
        self.assertFalse(got["Iron will"])

    def test_empty_summary_does_not_crash(self):
        p = profile.build({"tools": {}, "models": {}, "daily": [], "heat": [], "session_count": 0})
        self.assertEqual(p["level"], 1)
        self.assertEqual(p["party"], [])

    def test_party_share_and_attribute_range(self):
        p = profile.build(summary())
        self.assertAlmostEqual(sum(m["share"] for m in p["party"]), 1.0)
        self.assertTrue(all(0 <= v <= 100 for v in p["attributes"].values()))

    def test_terminal_card_and_table_render(self):
        p = profile.build(summary())
        for on in (False, True):
            card = term.render_card(p, "all time", on)
            self.assertIn("claude", card)
            self.assertIn("LV", card)
        rows = {"claude": summary()["tools"]["claude"]}
        self.assertIn("total", term.render_table(rows, "tool", ["x"], False))


if __name__ == "__main__":
    unittest.main()
