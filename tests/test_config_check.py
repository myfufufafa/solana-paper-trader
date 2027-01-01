"""Tests for the config doctor (no network)."""
import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from paper_trader.config_check import render_config_text, validate_config

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def example():
    with open(os.path.join(ROOT, "config.example.json")) as f:
        return json.load(f)


def paths(report, kind="errors"):
    return [e["path"] for e in report[kind]]


class TestConfigCheck(unittest.TestCase):
    def test_example_config_is_clean(self):
        r = validate_config(example())
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["warnings"], [])

    def test_non_object_root_rejected(self):
        r = validate_config([1, 2])
        self.assertFalse(r["ok"])
        self.assertEqual(paths(r), ["(root)"])

    def test_missing_section_and_key_named(self):
        cfg = example()
        del cfg["paper"]
        del cfg["strategy"]["trade_usd"]
        r = validate_config(cfg)
        self.assertIn("paper", paths(r))
        self.assertIn("strategy.trade_usd", paths(r))

    def test_bool_is_not_a_number(self):
        cfg = example()
        cfg["strategy"]["trade_usd"] = True
        r = validate_config(cfg)
        self.assertIn("strategy.trade_usd", paths(r))

    def test_non_finite_rejected(self):
        cfg = example()
        cfg["paper"]["starting_usd"] = float("inf")
        self.assertIn("paper.starting_usd",
                      paths(validate_config(cfg)))

    def test_string_number_rejected(self):
        cfg = example()
        cfg["loop"]["poll_seconds"] = "30"
        self.assertIn("loop.poll_seconds",
                      paths(validate_config(cfg)))

    def test_zero_poll_is_error_not_busy_loop(self):
        cfg = example()
        cfg["loop"]["poll_seconds"] = 0
        self.assertIn("loop.poll_seconds",
                      paths(validate_config(cfg)))

    def test_tp1_above_tp2_error(self):
        cfg = example()
        cfg["strategy"]["tp1_pct"] = 0.6
        self.assertIn("strategy.tp1_pct",
                      paths(validate_config(cfg)))

    def test_tp1_contradicts_default_tp2(self):
        cfg = example()
        del cfg["strategy"]["tp2_pct"]
        cfg["strategy"]["tp1_pct"] = 0.6  # default tp2 is 0.50
        self.assertIn("strategy.tp1_pct",
                      paths(validate_config(cfg)))

    def test_trail_at_or_above_tp1_error(self):
        cfg = example()
        cfg["strategy"]["trail_pct"] = 0.25
        self.assertIn("strategy.trail_pct",
                      paths(validate_config(cfg)))

    def test_min_mcap_above_max_mcap_error(self):
        cfg = example()
        cfg["discovery"]["min_mcap_usd"] = 600000
        self.assertIn("discovery.min_mcap_usd",
                      paths(validate_config(cfg)))

    def test_trade_larger_than_balance_error(self):
        cfg = example()
        cfg["strategy"]["trade_usd"] = 11.0
        self.assertIn("strategy.trade_usd",
                      paths(validate_config(cfg)))

    def test_slots_that_can_never_fill_warn_only(self):
        cfg = example()
        cfg["strategy"]["max_positions"] = 20  # 20 x $1 > $10
        r = validate_config(cfg)
        self.assertTrue(r["ok"], r)
        self.assertIn("strategy.max_positions", paths(r, "warnings"))

    def test_unknown_key_warns_typo(self):
        cfg = example()
        cfg["strategy"]["tp1_pcnt"] = 0.3
        r = validate_config(cfg)
        self.assertTrue(r["ok"], r)
        self.assertIn("strategy.tp1_pcnt", paths(r, "warnings"))

    def test_empty_allowed_dexes_error(self):
        cfg = example()
        cfg["discovery"]["allowed_dexes"] = []
        self.assertIn("discovery.allowed_dexes",
                      paths(validate_config(cfg)))

    def test_min_score_out_of_range_error_high_warns(self):
        cfg = example()
        cfg["discovery"]["min_score"] = 11
        self.assertIn("discovery.min_score",
                      paths(validate_config(cfg)))
        cfg["discovery"]["min_score"] = 9
        r = validate_config(cfg)
        self.assertTrue(r["ok"], r)
        self.assertIn("discovery.min_score", paths(r, "warnings"))

    def test_fractional_max_positions_error(self):
        cfg = example()
        cfg["strategy"]["max_positions"] = 2.5
        self.assertIn("strategy.max_positions",
                      paths(validate_config(cfg)))

    def test_gates_validated(self):
        cfg = example()
        cfg["strategy"]["gates"]["revenge_losses"] = 0
        self.assertIn("strategy.gates.revenge_losses",
                      paths(validate_config(cfg)))

    def test_tp1_below_fee_floor_warns(self):
        cfg = example()
        cfg["strategy"]["trade_usd"] = 0.03  # TP1 gain $0.0075
        r = validate_config(cfg)
        self.assertIn("strategy.tp1_pct", paths(r, "warnings"))

    def test_input_not_mutated(self):
        cfg = example()
        before = copy.deepcopy(cfg)
        validate_config(cfg)
        self.assertEqual(cfg, before)

    def test_render_text(self):
        cfg = example()
        cfg["loop"]["poll_seconds"] = 0
        text = render_config_text(validate_config(cfg))
        self.assertIn("ERROR   loop.poll_seconds", text)
        self.assertIn("config INVALID: 1 error(s)", text)
        ok_text = render_config_text(validate_config(example()))
        self.assertIn("config OK (0 warning(s))", ok_text)


if __name__ == "__main__":
    unittest.main()
