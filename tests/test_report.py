"""Offline tests for paper_trader.report + the journal-qty regression."""
import csv
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from paper_trader.journal import HEADER  # noqa: E402
from paper_trader.report import (  # noqa: E402
    JournalError, parse_journal, render_text, summarize)


def row(ts, side, mint, qty, price, pnl=0.0, why="", symbol="TOK"):
    return [ts, "paper", side, mint, symbol, qty, price, "", pnl, why]


def write_journal(rows, header=HEADER):
    fd, path = tempfile.mkstemp(suffix=".csv")
    with os.fdopen(fd, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return path


class ReportTest(unittest.TestCase):
    def summary(self, rows):
        path = write_journal(rows)
        self.addCleanup(os.remove, path)
        return summarize(parse_journal(path))

    def test_partial_tp1_plus_runner_is_one_position(self):
        s = self.summary([
            row(1, "BUY", "M1", 100, 0.01),
            row(2, "SELL", "M1", 50, 0.0125, 0.12, "TP1 +25%"),
            row(3, "SELL", "M1", 50, 0.015, 0.24, "TP2 +50%"),
        ])
        self.assertEqual(s["closed_positions"], 1)
        self.assertEqual(s["sells"], 2)
        self.assertEqual(s["realized_pnl_usd"], 0.36)
        self.assertEqual(s["wins"], 1)
        self.assertEqual(s["exit_reasons"], {"TP1": 1, "TP2": 1})

    def test_open_position_not_counted_closed(self):
        s = self.summary([
            row(1, "BUY", "M1", 100, 0.01),
            row(2, "SELL", "M1", 50, 0.0125, 0.12, "TP1 +25%"),
        ])
        self.assertEqual(s["closed_positions"], 0)
        self.assertEqual(len(s["open_positions"]), 1)
        self.assertEqual(s["open_positions"][0]["realized_pnl_usd"], 0.12)
        self.assertIsNone(s["win_rate"])

    def test_metrics_win_loss_drawdown_streak(self):
        rows = []
        ts = 0
        for i, pnl in enumerate([0.30, -0.15, -0.15, 0.10, -0.05]):
            ts += 1
            rows.append(row(ts, "BUY", f"M{i}", 100, 0.01))
            ts += 1
            rows.append(row(ts, "SELL", f"M{i}", 100, 0.01, pnl, "SL -15%"))
        s = self.summary(rows)
        self.assertEqual((s["wins"], s["losses"]), (2, 3))
        self.assertEqual(s["win_rate"], 0.4)
        self.assertEqual(s["realized_pnl_usd"], 0.05)
        self.assertEqual(s["expectancy_usd"], 0.01)
        self.assertEqual(s["gross_profit_usd"], 0.40)
        self.assertEqual(s["gross_loss_usd"], -0.35)
        self.assertAlmostEqual(s["profit_factor"], 0.40 / 0.35, places=4)
        self.assertEqual(s["max_drawdown_usd"], 0.30)  # 0.30 -> 0.00
        self.assertEqual(s["max_consecutive_losses"], 2)
        self.assertEqual(s["best_usd"], 0.30)
        self.assertEqual(s["worst_usd"], -0.15)

    def test_profit_factor_none_without_losses(self):
        s = self.summary([
            row(1, "BUY", "M1", 10, 1.0),
            row(2, "SELL", "M1", 10, 1.5, 5.0, "TP2 +50%"),
        ])
        self.assertIsNone(s["profit_factor"])
        self.assertIsNone(s["avg_loss_usd"])

    def test_verdict_insufficient_below_30(self):
        s = self.summary([
            row(1, "BUY", "M1", 10, 1.0),
            row(2, "SELL", "M1", 10, 1.5, 5.0, "TP2 +50%"),
        ])
        self.assertEqual(s["verdict"], "insufficient_sample")
        self.assertIn("do not claim", render_text(s))

    def test_verdict_met_at_30(self):
        rows = []
        for i in range(30):
            rows.append(row(2 * i + 1, "BUY", f"M{i}", 10, 1.0))
            rows.append(row(2 * i + 2, "SELL", f"M{i}", 10, 1.1, 1.0,
                            "timeout 24.0 jam"))
        s = self.summary(rows)
        self.assertEqual(s["verdict"], "sample_size_met")
        self.assertEqual(s["exit_reasons"], {"TIMEOUT": 30})

    def test_orphan_sell_rejected(self):
        with self.assertRaises(JournalError):
            self.summary([row(1, "SELL", "M1", 10, 1.0, 1.0, "SL")])

    def test_oversell_rejected(self):
        with self.assertRaises(JournalError):
            self.summary([
                row(1, "BUY", "M1", 10, 1.0),
                row(2, "SELL", "M1", 11, 1.0, 1.0, "SL"),
            ])

    def test_rebuy_same_mint_after_close_is_new_position(self):
        s = self.summary([
            row(1, "BUY", "M1", 10, 1.0),
            row(2, "SELL", "M1", 10, 0.9, -1.0, "SL -15%"),
            row(3, "BUY", "M1", 10, 0.9),
            row(4, "SELL", "M1", 10, 1.2, 3.0, "TP2 +50%"),
        ])
        self.assertEqual(s["closed_positions"], 2)
        self.assertEqual(s["realized_pnl_usd"], 2.0)

    def test_header_mismatch_rejected(self):
        path = write_journal([], header=["ts", "side"])
        self.addCleanup(os.remove, path)
        with self.assertRaises(JournalError):
            parse_journal(path)

    def test_bad_rows_rejected_with_line_number(self):
        for bad in (row(1, "HOLD", "M1", 10, 1.0),
                    row(1, "BUY", "M1", -10, 1.0),
                    row(1, "BUY", "M1", 10, 0),
                    row(1, "BUY", "M1", 10, 1.0, pnl=0.5),
                    row(-1, "BUY", "M1", 10, 1.0),
                    row(1, "BUY", "", 10, 1.0),
                    row(1, "BUY", "M1", "many", 1.0)):
            path = write_journal([bad])
            self.addCleanup(os.remove, path)
            with self.assertRaises(JournalError) as ctx:
                parse_journal(path)
            self.assertIn("line 2", str(ctx.exception))

    def test_empty_journal_header_only(self):
        s = self.summary([])
        self.assertEqual(s["closed_positions"], 0)
        self.assertEqual(s["verdict"], "insufficient_sample")
        self.assertIn("win rate n/a", render_text(s))


class JournalQtyRegressionTest(unittest.TestCase):
    """poll_once must journal the qty actually sold on a partial TP1.

    Regression: qty was read from the position AFTER wallet.sell()
    mutated it, so a 50% TP1 journaled 25% of the original quantity —
    which would also make the report above reject the journal as an
    oversell/under-close mismatch.
    """

    def test_tp1_journals_half_original_qty(self):
        import run as run_mod

        cfg = {
            "paper": {"starting_usd": 10.0},
            "strategy": {"trade_usd": 1.0, "max_positions": 3,
                         "timeout_hours": 24, "cooldown_hours": 24},
            "discovery": {"scan_every_seconds": 10 ** 9},
            "state_file": os.path.join(tempfile.mkdtemp(), "state.json"),
            "journal_file": os.path.join(tempfile.mkdtemp(), "j.csv"),
        }
        import logging
        trader = run_mod.Trader(cfg, logging.getLogger("test"))
        trader.last_scan = 10 ** 12  # no discovery scan this poll
        fill, qty = trader.wallet.buy("MINT1", 1.0, 0.01, now=1000.0)
        trader.wallet.positions["MINT1"]["symbol"] = "TOK"

        orig_prices = run_mod.token_prices_usd
        orig_stats = run_mod.fetch_pair_stats
        run_mod.token_prices_usd = lambda mints: {"MINT1": 0.013}
        run_mod.fetch_pair_stats = lambda mint: None
        try:
            trader.poll_once(now=2000.0)  # +30% -> TP1 sells 50%
        finally:
            run_mod.token_prices_usd = orig_prices
            run_mod.fetch_pair_stats = orig_stats

        rows = parse_journal(cfg["journal_file"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["side"], "SELL")
        self.assertAlmostEqual(rows[0]["qty"], qty * 0.5, places=9)


if __name__ == "__main__":
    unittest.main()
