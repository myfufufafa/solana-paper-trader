"""Tests for discovery filter + audit decisions + regime (no network)."""
import sys
import os
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from paper_trader.audit import (TOKEN_2022_PROGRAM, TOKEN_PROGRAM,
                                audit_decision, parse_rugcheck_report,
                                top_holders_pct)
from paper_trader.discovery import passes_filter
from paper_trader.regime import regime_from_change

CFG = {"max_age_hours": 24, "min_mcap_usd": 5000,
       "max_mcap_usd": 500000, "min_vol24_usd": 1000}
GOOD_PROF = {"mint": "M1", "social": True, "has_desc": True}
GOOD_STATS = {"symbol": "NEW", "dex": "pumpfun", "age_h": 0.5,
              "mcap": 50000, "vol24": 20000, "liq": None}


class TestDiscoveryFilter(unittest.TestCase):
    def test_good_candidate_passes(self):
        self.assertTrue(passes_filter(GOOD_PROF, GOOD_STATS, CFG)[0])

    def test_raydium_rejected(self):
        self.assertFalse(passes_filter(
            GOOD_PROF, {**GOOD_STATS, "dex": "raydium", "liq": 20000},
            CFG)[0])

    def test_mcap_too_high_rejected(self):
        self.assertFalse(passes_filter(
            GOOD_PROF, {**GOOD_STATS, "mcap": 900000}, CFG)[0])

    def test_old_pair_rejected(self):
        self.assertFalse(passes_filter(
            GOOD_PROF, {**GOOD_STATS, "age_h": 30}, CFG)[0])

    def test_no_volume_rejected(self):
        self.assertFalse(passes_filter(
            GOOD_PROF, {**GOOD_STATS, "vol24": 10}, CFG)[0])

    def test_no_social_rejected(self):
        self.assertFalse(passes_filter(
            {"mint": "M2", "social": False, "has_desc": False},
            GOOD_STATS, CFG)[0])

    def test_amm_low_liq_rejected(self):
        self.assertFalse(passes_filter(
            GOOD_PROF, {**GOOD_STATS, "dex": "raydium", "liq": 100},
            CFG)[0])

    def test_no_pair_rejected(self):
        self.assertFalse(passes_filter(GOOD_PROF, None, CFG)[0])

    def test_already_pumped_h1_rejected(self):
        self.assertFalse(passes_filter(
            GOOD_PROF, {**GOOD_STATS, "chg_h1": 566}, CFG)[0])
        self.assertTrue(passes_filter(
            GOOD_PROF, {**GOOD_STATS, "chg_h1": 50}, CFG)[0])

    def test_volatile_m5_rejected(self):
        self.assertFalse(passes_filter(
            GOOD_PROF, {**GOOD_STATS, "chg_m5": -15}, CFG)[0])
        self.assertFalse(passes_filter(
            GOOD_PROF, {**GOOD_STATS, "chg_m5": 12}, CFG)[0])
        self.assertTrue(passes_filter(
            GOOD_PROF, {**GOOD_STATS, "chg_m5": 5}, CFG)[0])
        self.assertTrue(passes_filter(
            GOOD_PROF, {**GOOD_STATS, "chg_m5": None}, CFG)[0])


CLEAN = {"owner": TOKEN_PROGRAM, "mint_authority": None,
         "freeze_authority": None, "supply": 1_000_000_000_000_000,
         "decimals": 6, "extensions": []}


class TestAudit(unittest.TestCase):
    def test_clean_pumpfun_passes(self):
        self.assertEqual(audit_decision(CLEAN, "pumpfun"), (True, "lolos"))

    def test_freeze_authority_kills(self):
        self.assertFalse(audit_decision(
            {**CLEAN, "freeze_authority": "X"}, "pumpfun")[0])

    def test_token2022_metadata_only_passes(self):
        t = {**CLEAN, "owner": TOKEN_2022_PROGRAM,
             "extensions": ["metadataPointer", "tokenMetadata"]}
        self.assertEqual(audit_decision(t, "pumpfun"), (True, "lolos"))

    def test_token2022_transfer_hook_kills(self):
        t = {**CLEAN, "owner": TOKEN_2022_PROGRAM,
             "extensions": ["transferHook"]}
        self.assertFalse(audit_decision(t, "pumpfun")[0])

    def test_token2022_transfer_fee_kills(self):
        t = {**CLEAN, "owner": TOKEN_2022_PROGRAM,
             "extensions": ["transferFeeConfig"]}
        self.assertFalse(audit_decision(t, "pumpfun")[0])

    def test_mint_authority_non_pumpfun_kills(self):
        self.assertFalse(audit_decision(
            {**CLEAN, "mint_authority": "X"}, "raydium")[0])

    def test_missing_mint_kills(self):
        self.assertFalse(audit_decision(None, "pumpfun")[0])

    def test_concentrated_holders_kill(self):
        self.assertFalse(audit_decision(CLEAN, "pumpfun",
                                        holders_pct=45.0)[0])
        self.assertEqual(audit_decision(CLEAN, "pumpfun",
                                        holders_pct=12.0), (True, "lolos"))
        self.assertEqual(audit_decision(CLEAN, "pumpfun",
                                        holders_pct=None), (True, "lolos"))

    def test_creator_rugged_kills(self):
        self.assertFalse(audit_decision(
            CLEAN, "pumpfun", creator_rugged=True)[0])
        self.assertEqual(audit_decision(
            CLEAN, "pumpfun", creator_rugged=False), (True, "lolos"))

    def test_top_holders_excludes_largest(self):
        self.assertEqual(
            top_holders_pct([("curve", 800.0), ("a", 60.0), ("b", 40.0)],
                            1000.0), 10.0)

    def test_rugcheck_parsing(self):
        rc = parse_rugcheck_report({
            "score": 24001,
            "topHolders": [{"address": "curve", "pct": 29.8},
                           {"address": "a", "pct": 3.3}],
            "risks": [{"name": "Creator history of rugged tokens"}]})
        self.assertTrue(rc["creator_rugged"])
        self.assertAlmostEqual(rc["top10_pct"], 33.1, places=1)
        self.assertIsNone(parse_rugcheck_report({"error": "not found"}))


class TestRegime(unittest.TestCase):
    def test_risk_off(self):
        self.assertEqual(regime_from_change(-9.0)[0], "RISK_OFF")

    def test_neutral(self):
        self.assertEqual(regime_from_change(-5.0)[0], "NEUTRAL")

    def test_ok(self):
        self.assertEqual(regime_from_change(1.0)[0], "OK")

    def test_unknown(self):
        self.assertEqual(regime_from_change(None)[0], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
