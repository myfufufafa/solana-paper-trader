"""Tests for journal review compare + discipline-gate close semantics."""
import logging
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from paper_trader.journal import HEADER  # noqa: E402
from paper_trader.report import parse_journal  # noqa: E402
from paper_trader.review import compare_journals, render_compare_text  # noqa: E402


def write_journal(rows):
    fd, path = tempfile.mkstemp(suffix=".csv")
    with os.fdopen(fd, "w") as f:
        f.write(",".join(HEADER) + "\n")
        for r in rows:
            f.write(r + "\n")
    return path


def row(ts, side, mint, qty, price, pnl=0.0, why="x"):
    return f"{ts},paper,{side},{mint},TOK,{qty},{price},,{pnl},{why}"


BASE = [
    row(1000, "BUY", "M1", 100, 0.01),
    row(2000, "SELL", "M1", 50, 0.0125, 0.1246, "TP1 +25%"),
    row(3000, "SELL", "M1", 50, 0.015, 0.2496, "TP2 +50%"),
]


class CompareJournalsTest(unittest.TestCase):
    def compare(self, before, after):
        pb, pa = write_journal(before), write_journal(after)
        self.addCleanup(os.remove, pb)
        self.addCleanup(os.remove, pa)
        return compare_journals(parse_journal(pb), parse_journal(pa))

    def test_identical_is_append_only_zero_delta(self):
        r = self.compare(BASE, BASE)
        self.assertEqual(r["verdict"], "append_only")
        self.assertEqual(r["appended_rows"], 0)
        self.assertEqual(r["delta"]["closed_positions"], 0)
        self.assertEqual(r["delta"]["realized_pnl_usd"], 0.0)

    def test_appended_rows_and_delta(self):
        after = BASE + [row(4000, "BUY", "M2", 100, 0.01),
                        row(5000, "SELL", "M2", 100, 0.0085, -0.1504,
                            "SL -15%")]
        r = self.compare(BASE, after)
        self.assertEqual(r["verdict"], "append_only")
        self.assertEqual((r["appended_rows"], r["appended_buys"],
                          r["appended_sells"]), (2, 1, 1))
        self.assertEqual(r["delta"]["closed_positions"], 1)
        self.assertEqual(r["delta"]["losses"], 1)
        self.assertAlmostEqual(r["delta"]["realized_pnl_usd"], -0.1504)
        self.assertIn("append_only", render_compare_text(r))

    def test_edited_earlier_row_is_history_changed(self):
        after = [BASE[0],
                 row(2000, "SELL", "M1", 50, 0.0125, 0.9999, "TP1 +25%"),
                 BASE[2]]
        r = self.compare(BASE, after)
        self.assertEqual(r["verdict"], "history_changed")
        self.assertEqual(r["first_divergence_row"], 2)
        self.assertEqual(r["first_divergence_line"], 3)
        # Both snapshots kept: before/after summaries both present.
        self.assertAlmostEqual(r["before"]["realized_pnl_usd"], 0.3742)
        self.assertAlmostEqual(r["after"]["realized_pnl_usd"], 1.2495)
        self.assertIn("history_changed", render_compare_text(r))

    def test_removed_middle_row_is_history_changed(self):
        r = self.compare(BASE, [BASE[0], BASE[2]])
        self.assertEqual(r["verdict"], "history_changed")
        self.assertEqual(r["first_divergence_row"], 2)

    def test_reordered_rows_are_history_changed(self):
        # Reordering also breaks summarization (orphan SELL): the
        # compare must still flag it, not crash.
        r = self.compare(BASE, [BASE[1], BASE[0], BASE[2]])
        self.assertEqual(r["verdict"], "history_changed")
        self.assertEqual(r["first_divergence_row"], 1)
        self.assertIsNone(r["after"])
        self.assertIn("exceeds open quantity", r["after_error"])
        self.assertIsNone(r["delta"]["closed_positions"])
        self.assertIn("does not summarize", render_compare_text(r))

    def test_truncated(self):
        r = self.compare(BASE, BASE[:1])
        self.assertEqual(r["verdict"], "truncated")
        self.assertEqual(r["appended_rows"], 0)
        self.assertIn("truncated", render_compare_text(r))

    def test_float_formatting_is_not_a_change(self):
        after = [row(1000, "BUY", "M1", "100.00", "0.0100"),
                 BASE[1], BASE[2]]
        r = self.compare(BASE, after)
        self.assertEqual(r["verdict"], "append_only")

    def test_empty_before(self):
        r = self.compare([], BASE)
        self.assertEqual(r["verdict"], "append_only")
        self.assertEqual(r["appended_rows"], 3)
        self.assertEqual(r["delta"]["closed_positions"], 1)


class GateCloseSemanticsTest(unittest.TestCase):
    """Discipline gates judge closed positions, not sell events.

    Regression: poll_once called note_close on EVERY sell, so a TP1
    partial win reset the consecutive-loss streak before the position
    closed, and a runner loss after a bigger TP1 win counted as a
    losing trade toward the revenge cooldown.
    """

    def make_trader(self):
        import run as run_mod
        cfg = {
            "paper": {"starting_usd": 10.0},
            "strategy": {"trade_usd": 1.0, "max_positions": 3,
                         "timeout_hours": 24, "cooldown_hours": 24},
            "discovery": {"scan_every_seconds": 10 ** 9},
            "state_file": os.path.join(tempfile.mkdtemp(), "state.json"),
            "journal_file": os.path.join(tempfile.mkdtemp(), "j.csv"),
        }
        trader = run_mod.Trader(cfg, logging.getLogger("test"))
        trader.last_scan = 10 ** 12
        return run_mod, trader

    def poll(self, run_mod, trader, price, now):
        orig_p, orig_s = run_mod.token_prices_usd, run_mod.fetch_pair_stats
        run_mod.token_prices_usd = lambda mints: {"MINT1": price}
        run_mod.fetch_pair_stats = lambda mint: None
        try:
            trader.poll_once(now=now)
        finally:
            run_mod.token_prices_usd, run_mod.fetch_pair_stats = orig_p, orig_s

    def test_tp1_partial_does_not_reset_loss_streak(self):
        run_mod, trader = self.make_trader()
        trader.strategy.consec_losses = 1
        trader.wallet.buy("MINT1", 1.0, 0.01, now=1000.0)
        self.poll(run_mod, trader, 0.013, now=2000.0)  # TP1 sells 50%
        self.assertIn("MINT1", trader.wallet.positions)
        self.assertEqual(trader.strategy.consec_losses, 1)
        self.assertEqual(trader.strategy.losses_today, 0)

    def test_runner_loss_after_bigger_tp1_win_is_not_a_loss(self):
        run_mod, trader = self.make_trader()
        trader.strategy.consec_losses = 1
        trader.wallet.buy("MINT1", 1.0, 0.01, now=1000.0)
        self.poll(run_mod, trader, 0.013, now=2000.0)   # TP1 +~30% half
        # Runner falls back to trailing +20% exit: still net positive.
        self.poll(run_mod, trader, 0.012, now=3000.0)
        self.assertNotIn("MINT1", trader.wallet.positions)
        self.assertEqual(trader.strategy.consec_losses, 0)
        self.assertEqual(trader.strategy.losses_today, 0)
        self.assertEqual(trader.strategy.cooldown_until, 0.0)

    def test_net_loss_close_counts_once(self):
        run_mod, trader = self.make_trader()
        trader.wallet.buy("MINT1", 1.0, 0.01, now=1000.0)
        self.poll(run_mod, trader, 0.008, now=2000.0)   # SL -20% all
        self.assertNotIn("MINT1", trader.wallet.positions)
        self.assertEqual(trader.strategy.consec_losses, 1)
        self.assertEqual(trader.strategy.losses_today, 1)


if __name__ == "__main__":
    unittest.main()
