"""Tests for strategy v3 + paper wallet (no network)."""
import sys
import os
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from paper_trader.paper import PaperWallet
from paper_trader.strategy import NewCoinStrategy
from run import _is_structural_buy_error, drop_recently_failed


def fresh_strat():
    return NewCoinStrategy({"trade_usd": 1.0, "max_positions": 3,
                            "tp1_pct": 0.25, "tp2_pct": 0.50,
                            "trail_pct": 0.20, "sl_pct": 0.15,
                            "rug_drop_pct": 0.10, "liq_drop_pct": 0.40,
                            "timeout_hours": 24, "cooldown_hours": 24})


def exits(s, w, prices, now, liq=None):
    return [(m, f) for m, _, f in s.decide_exits(w, prices, now, liq)]


class TestStrategy(unittest.TestCase):
    def test_hold_below_tp1(self):
        s, w = fresh_strat(), PaperWallet(10.0)
        w.buy("M1", 1.0, 0.000002, 1000)
        self.assertEqual(s.decide_exits(w, {"M1": 0.0000022}, 2000), [])

    def test_tp1_sells_half(self):
        s, w = fresh_strat(), PaperWallet(10.0)
        w.buy("M1", 1.0, 0.000002, 1000)
        self.assertEqual(exits(s, w, {"M1": 0.00000251}, 3000), [("M1", 0.5)])

    def test_tp2_after_tp1_sells_all(self):
        s, w = fresh_strat(), PaperWallet(10.0)
        w.buy("M1", 1.0, 0.000002, 1000)
        w.positions["M1"]["tp1_done"] = True
        self.assertEqual(exits(s, w, {"M1": 0.00000301}, 4000), [("M1", 1.0)])

    def test_trailing_stop_after_tp1(self):
        s, w = fresh_strat(), PaperWallet(10.0)
        w.buy("M1", 1.0, 0.000002, 1000)
        w.positions["M1"]["tp1_done"] = True
        s.decide_exits(w, {"M1": 0.0000026}, 2000)  # +30%, record poll price
        self.assertEqual(exits(s, w, {"M1": 0.0000024}, 3000), [("M1", 1.0)])

    def test_stop_loss(self):
        s, w = fresh_strat(), PaperWallet(10.0)
        w.buy("M1", 1.0, 0.000002, 1000)
        self.assertEqual(exits(s, w, {"M1": 0.0000017}, 2000), [("M1", 1.0)])

    def test_rug_crash_one_poll(self):
        s, w = fresh_strat(), PaperWallet(10.0)
        w.buy("M1", 1.0, 0.000002, 1000)
        s.decide_exits(w, {"M1": 0.000002}, 1500)
        self.assertEqual(exits(s, w, {"M1": 0.0000018}, 2000), [("M1", 1.0)])

    def test_rug_liquidity_drop(self):
        s, w = fresh_strat(), PaperWallet(10.0)
        w.buy("M1", 1.0, 0.000002, 1000)
        w.positions["M1"]["liq_at_buy"] = 10000
        self.assertEqual(
            exits(s, w, {"M1": 0.000002}, 2000, {"M1": 5000}), [("M1", 1.0)])

    def test_timeout_24h(self):
        s, w = fresh_strat(), PaperWallet(10.0)
        w.buy("M1", 1.0, 0.000002, 1000)
        self.assertEqual(
            exits(s, w, {"M1": 0.000002}, 1000 + 25 * 3600), [("M1", 1.0)])

    def test_revenge_gate_blocks_entries(self):
        s = fresh_strat()
        s.note_close(-0.5, 1000)
        s.note_close(-0.5, 2000)  # 2 consecutive losses -> cooldown
        ok, _ = s.entry_allowed(3000)
        self.assertFalse(ok)
        ok, _ = s.entry_allowed(3000 + 25 * 3600)
        self.assertTrue(ok)

    def test_max_losses_per_day(self):
        s = fresh_strat()
        s.note_close(-0.5, 1000)
        s.note_close(0.5, 2000)   # win resets consecutive count
        s.note_close(-0.5, 3000)
        s.note_close(-0.5, 4000)  # 2nd consecutive loss -> cooldown anyway
        ok, _ = s.entry_allowed(5000)
        self.assertFalse(ok)


class TestPaperWallet(unittest.TestCase):
    def test_buy_charges_slippage_and_fee(self):
        w = PaperWallet(10.0)
        fill, qty = w.buy("M1", 1.0, 0.000002, 1000)
        self.assertAlmostEqual(fill, 0.000002 * 1.003)
        self.assertAlmostEqual(w.cash, 10.0 - 1.0 - 0.0004, places=6)

    def test_sell_half_marks_tp1(self):
        w = PaperWallet(10.0)
        w.buy("M1", 1.0, 0.000002, 1000)
        pnl, _ = w.sell("M1", 0.0000025, 2000, fraction=0.5)
        self.assertTrue(w.positions["M1"]["tp1_done"])
        self.assertGreater(pnl, 0)

    def test_sell_all_closes_position(self):
        w = PaperWallet(10.0)
        w.buy("M1", 1.0, 0.000002, 1000)
        w.sell("M1", 0.0000017, 2000)
        self.assertNotIn("M1", w.positions)

    def test_value_sums_cash_and_positions(self):
        w = PaperWallet(10.0)
        w.buy("M1", 1.0, 0.000002, 1000)
        self.assertAlmostEqual(w.value({"M1": 0.000002}), 10.0 - 0.0004,
                               places=2)


class TestBuyFailCooldown(unittest.TestCase):
    def test_recent_fail_dropped(self):
        cands = [{"mint": "A"}, {"mint": "B"}, {"mint": "C"}]
        got = [c["mint"] for c in drop_recently_failed(cands, {"A": 1000}, 1300)]
        self.assertEqual(got, ["B", "C"])

    def test_old_fail_retried(self):
        cands = [{"mint": "A"}, {"mint": "B"}, {"mint": "C"}]
        got = [c["mint"] for c in drop_recently_failed(cands, {"A": 1000}, 2200)]
        self.assertEqual(got, ["A", "B", "C"])

    def test_structural_fail_24h(self):
        cands = [{"mint": "A"}, {"mint": "B"}, {"mint": "C"}]
        got = [c["mint"] for c in drop_recently_failed(
            cands, {}, 4600, {"A": 1000})]
        self.assertEqual(got, ["B", "C"])
        got = [c["mint"] for c in drop_recently_failed(
            cands, {}, 91000, {"A": 1000})]
        self.assertEqual(got, ["A", "B", "C"])

    def test_structural_error_detection(self):
        self.assertTrue(_is_structural_buy_error(RuntimeError("6063")))
        self.assertTrue(_is_structural_buy_error(
            RuntimeError("trade-local HTTP 400")))
        self.assertFalse(_is_structural_buy_error(RuntimeError("6004")))


if __name__ == "__main__":
    unittest.main()
