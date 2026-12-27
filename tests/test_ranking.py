"""Tests for the candidate ranking pipeline (no network)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from paper_trader.ranking import (RankingError, rank_candidates,
                                  render_ranking_text, score_candidate)

STRONG = {"mint": "MintStrong", "symbol": "STR", "dex": "pumpswap",
          "age_h": 0.5, "mcap": 50000, "vol24": 100000, "liq": 30000,
          "chg_h1": 20, "chg_m5": 2}
WEAK = {"mint": "MintWeak", "symbol": "WEK", "dex": "pumpfun",
        "age_h": 20, "mcap": 400000, "vol24": 2000, "liq": None,
        "chg_h1": None, "chg_m5": None}


class TestScore(unittest.TestCase):
    def test_strong_candidate_scores_high(self):
        score, detail = score_candidate(STRONG)
        # liq 0.6->3, turnover 2.0->3, fresh 2, momentum 2
        self.assertEqual(score, 10.0)
        self.assertEqual(detail["missing"], [])

    def test_weak_candidate_scores_low_and_names_missing(self):
        score, detail = score_candidate(WEAK)
        # liq missing->1, turnover 0.005->0.5, fresh 0.5, momentum 0.5
        self.assertEqual(score, 2.5)
        self.assertEqual(detail["missing"], ["liq", "chg_h1", "chg_m5"])

    def test_zero_liquidity_and_volume_score_zero(self):
        score, detail = score_candidate(
            {**STRONG, "liq": 0, "vol24": 0})
        self.assertEqual(detail["components"]["liquidity"], 0.0)
        self.assertEqual(detail["components"]["turnover"], 0.0)
        self.assertEqual(score, 4.0)

    def test_momentum_bands(self):
        calm = score_candidate({**STRONG, "chg_h1": 50, "chg_m5": -5})[1]
        self.assertEqual(calm["components"]["momentum"], 2.0)
        warm = score_candidate({**STRONG, "chg_h1": 80, "chg_m5": 9})[1]
        self.assertEqual(warm["components"]["momentum"], 1.0)
        falling = score_candidate(
            {**STRONG, "chg_h1": -60, "chg_m5": -9})[1]
        self.assertEqual(falling["components"]["momentum"], 0.0)

    def test_malformed_stats_rejected(self):
        for bad in ({**STRONG, "mcap": None}, {**STRONG, "mcap": 0},
                    {**STRONG, "mcap": -5}, {**STRONG, "vol24": "x"},
                    {**STRONG, "liq": float("nan")},
                    {**STRONG, "age_h": True},
                    {**STRONG, "chg_h1": float("inf")},
                    {"symbol": "NOMINT"}):
            with self.assertRaises(RankingError, msg=str(bad)):
                score_candidate(bad)


class TestRank(unittest.TestCase):
    def test_orders_by_score_not_arrival(self):
        ranked, summary = rank_candidates([WEAK, STRONG])
        self.assertEqual([c["mint"] for c in ranked],
                         ["MintStrong", "MintWeak"])
        self.assertEqual(summary["ranked"], 2)
        self.assertNotIn("score", WEAK)  # inputs not mutated

    def test_duplicate_mint_merged_keeping_best(self):
        worse = {**STRONG, "vol24": 1000}
        ranked, summary = rank_candidates([worse, STRONG, dict(STRONG)])
        self.assertEqual(len(ranked), 1)
        self.assertEqual(ranked[0]["score"], 10.0)
        self.assertEqual(summary["duplicates_merged"], 2)

    def test_threshold_drops_and_counts(self):
        ranked, summary = rank_candidates(
            [STRONG, WEAK], {"min_score": 3.0})
        self.assertEqual([c["mint"] for c in ranked], ["MintStrong"])
        self.assertEqual(summary["below_threshold"], 1)

    def test_per_dex_quota(self):
        cands = [{**STRONG, "mint": f"Mint{i}", "symbol": f"S{i}"}
                 for i in range(4)]
        other = {**STRONG, "mint": "MintOther", "symbol": "OTH",
                 "dex": "pumpfun", "vol24": 90000}
        ranked, summary = rank_candidates(
            cands + [other], {"max_per_dex": 2})
        self.assertEqual(len(ranked), 3)
        self.assertEqual(summary["quota_dropped"], 2)
        self.assertEqual(
            sum(1 for c in ranked if c["dex"] == "pumpswap"), 2)

    def test_limit_counts_over_limit(self):
        cands = [{**STRONG, "mint": f"Mint{i}", "symbol": f"S{i}",
                  "vol24": 100000 - i} for i in range(5)]
        ranked, summary = rank_candidates(cands, limit=2)
        self.assertEqual(len(ranked), 2)
        self.assertEqual(summary["over_limit"], 3)

    def test_copycat_cluster_reported_not_dropped(self):
        copycat = {**STRONG, "mint": "MintCopy", "vol24": 50000}
        ranked, summary = rank_candidates([STRONG, copycat])
        self.assertEqual(len(ranked), 2)
        self.assertEqual(summary["symbol_clusters"],
                         {"STR": ["MintCopy", "MintStrong"]})

    def test_deterministic_tiebreak(self):
        a = {**STRONG, "mint": "MintB", "symbol": "B"}
        b = {**STRONG, "mint": "MintA", "symbol": "A"}
        ranked, _ = rank_candidates([a, b])
        self.assertEqual([c["mint"] for c in ranked],
                         ["MintA", "MintB"])  # same score+vol: mint asc

    def test_bad_config_rejected(self):
        for cfg in ({"min_score": 11}, {"min_score": "3"},
                    {"max_per_dex": 0}, {"max_per_dex": 1.5}):
            with self.assertRaises(RankingError, msg=str(cfg)):
                rank_candidates([STRONG], cfg)
        with self.assertRaises(RankingError):
            rank_candidates([STRONG], limit=0)

    def test_empty_input(self):
        ranked, summary = rank_candidates([])
        self.assertEqual(ranked, [])
        self.assertEqual(summary["input"], 0)
        self.assertEqual(summary["ranked"], 0)

    def test_render_text(self):
        ranked, summary = rank_candidates([WEAK, STRONG],
                                          {"min_score": 3.0})
        text = render_ranking_text(ranked, summary)
        self.assertIn("STR score 10.00/10", text)
        self.assertIn("below threshold 1", text)


if __name__ == "__main__":
    unittest.main()
