#!/usr/bin/env python3
"""solana-paper-trader — paper-trade newly listed Solana tokens.

Every fill is simulated at live Dexscreener prices (median pair) with
0.3% slippage + ~$0.0004 network fee per fill, so paper results do not
look better than reality. No wallet, no private key, no real money.

    python3 run.py                      # loop forever (poll every N sec)
    python3 run.py --iterations 3       # 3 poll cycles, then stop
    python3 run.py --scan-once          # one discovery scan, print candidates
    python3 run.py --demo               # scan live, buy $1 of a new coin,
                                        # sell it immediately (demo only)
    python3 run.py --self-test          # logic tests, no network

Strategy (v3): TP1 +25% sells 50%, runner sells all at +50% or on a
trailing stop back to +20%; SL -15%; rug signals (crash >10% in one
poll, or pair liquidity -40% since buy) sell everything at once;
24h timeout. Discipline gates: 2 consecutive losses -> 24h no-entry
cooldown; 3 losses in a day -> stop entries for the day.
"""
import argparse
import json
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from paper_trader.config_check import (  # noqa: E402
    render_config_text, validate_config)
from paper_trader.discovery import fetch_pair_stats, scan_new_coins  # noqa: E402
from paper_trader.journal import log_trade  # noqa: E402
from paper_trader.paper import PaperWallet  # noqa: E402
from paper_trader.prices import token_prices_usd  # noqa: E402
from paper_trader.report import (  # noqa: E402
    JournalError, parse_journal, render_text, summarize)
from paper_trader.review import (  # noqa: E402
    compare_journals, render_compare_text)
from paper_trader.regime import regime_check  # noqa: E402
from paper_trader.state import load_state, save_state  # noqa: E402
from paper_trader.strategy import NewCoinStrategy  # noqa: E402


def load_config(path="config.json"):
    with open(path) as f:
        return json.load(f)


def setup_logging(log_file):
    if log_file:
        os.makedirs(os.path.dirname(log_file) or ".", exist_ok=True)
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(message)s",
            handlers=[logging.FileHandler(log_file), logging.StreamHandler()],
        )
    else:
        logging.basicConfig(level=logging.INFO,
                            format="%(asctime)s %(levelname)s %(message)s")
    return logging.getLogger("solana-paper-trader")


BUY_FAIL_COOLDOWN_S = 900      # 15 min: don't retry a mint that just
# failed to buy (slippage) — retrying the same coin every scan wastes
# scans while other passing candidates are never tried.
BUY_FAIL_LONG_COOLDOWN_S = 86400  # 24h: a token whose structure can't
# be bought at all (wrong quote mint / HTTP 400) will never succeed.


def _is_structural_buy_error(e):
    """True if the buy error is structural, not slippage."""
    msg = str(e)
    return ("6063" in msg or "UnsupportedQuoteMint" in msg
            or "HTTP 400" in msg)


def drop_recently_failed(cands, buy_fail_at, now, buy_fail_long_at=None):
    """Drop candidates that failed to buy <15 min ago (slippage), or
    failed structurally <24h ago."""
    out = []
    for c in cands:
        t = buy_fail_at.get(c["mint"])
        if t is not None and now - t < BUY_FAIL_COOLDOWN_S:
            continue
        if buy_fail_long_at:
            tl = buy_fail_long_at.get(c["mint"])
            if tl is not None and now - tl < BUY_FAIL_LONG_COOLDOWN_S:
                continue
        out.append(c)
    return out


class Trader:
    """One paper-trading loop: scan -> buy -> manage exits -> journal."""

    def __init__(self, cfg, log):
        self.cfg = cfg
        self.log = log
        self.wallet = PaperWallet(cfg["paper"]["starting_usd"])
        self.strategy = NewCoinStrategy(cfg["strategy"])
        self.state_path = cfg.get("state_file", "state-paper.json")
        self.state = load_state(self.state_path)
        # Restore discipline gates (never reset on restart: a restart
        # once wiped a revenge cooldown and the bot bought 2 rugs).
        self.strategy.cooldown_until = self.state.get("cooldown_until", 0.0)
        self.strategy.bought_at = self.state.get("bought_at", {})
        self.buy_fail_at = {}
        self.buy_fail_long_at = {}
        self.last_scan = 0.0

    def save(self):
        self.state["cooldown_until"] = self.strategy.cooldown_until
        self.state["bought_at"] = self.strategy.bought_at
        save_state(self.state_path, self.state)

    def poll_once(self, now):
        """One cycle: manage open positions, scan for new entries."""
        mints = list(self.wallet.positions)
        prices = token_prices_usd(mints) if mints else {}
        liq = {}
        for mint in mints:
            stats = fetch_pair_stats(mint)
            if stats and stats.get("liq") is not None:
                liq[mint] = stats["liq"]
        for mint, why, frac in self.strategy.decide_exits(
                self.wallet, prices, now, liq):
            pos = self.wallet.positions[mint]
            change = (prices[mint] / pos["entry"] - 1) * 100
            qty_sold = pos["qty"] * frac  # before sell() mutates qty
            prior_realized = pos.get("realized_pnl_usd", 0.0)
            pnl, fill = self.wallet.sell(mint, prices[mint], now, frac)
            if mint not in self.wallet.positions:
                # Position fully closed: gates judge the NET result
                # (TP1 + runner), not each sell event. A TP1 win must
                # not reset the loss streak early, and a runner loss
                # after a bigger TP1 win is not a losing trade.
                self.strategy.note_close(
                    round(prior_realized + pnl, 4), now)
            self.log.info("SELL %s %+.2f%% %s pnl=$%.4f",
                          pos.get("symbol", mint[:8]), change, why, pnl)
            log_trade(self.cfg.get("journal_file", "trades-paper.csv"),
                      {"ts": int(now), "mode": "paper", "side": "SELL",
                       "mint": mint, "symbol": pos.get("symbol", ""),
                       "qty": qty_sold, "price_usd": fill,
                       "sol": "", "pnl_usd": pnl, "why": why})
            self.save()

        if self.strategy.slots_free(self.wallet) <= 0:
            return
        if now - self.last_scan < self.cfg["discovery"]["scan_every_seconds"]:
            return
        self.last_scan = now
        zone, why = regime_check()
        if zone == "RISK_OFF":
            self.log.info("regime %s (%s): no new entries", zone, why)
            return
        allowed, reason = self.strategy.entry_allowed(now)
        if not allowed:
            self.log.info("gate: no new entries (%s)", reason)
            return
        cands, checked = scan_new_coins(self.cfg["discovery"])
        cands = drop_recently_failed(cands, self.buy_fail_at, now,
                                     self.buy_fail_long_at)
        mint = self.strategy.pick(self.wallet, cands, now)
        if not mint:
            self.log.info("scan: %d checked, %d passed, no buy",
                          len(checked), len(cands))
            return
        cand = next(c for c in cands if c["mint"] == mint)
        price = token_prices_usd([mint]).get(mint)
        if not price:
            return
        fill, qty = self.wallet.buy(mint, self.cfg["strategy"]["trade_usd"],
                                    price, now)
        self.wallet.positions[mint]["symbol"] = cand.get("symbol", "")
        self.wallet.positions[mint]["liq_at_buy"] = cand.get("liq")
        self.strategy.note_buy(mint, now)
        self.log.info("BUY %s $%.2f @ $%.8g",
                      cand.get("symbol", mint[:8]),
                      self.cfg["strategy"]["trade_usd"], fill)
        log_trade(self.cfg.get("journal_file", "trades-paper.csv"),
                  {"ts": int(now), "mode": "paper", "side": "BUY",
                   "mint": mint, "symbol": cand.get("symbol", ""),
                   "qty": qty, "price_usd": fill, "sol": "",
                   "pnl_usd": 0.0, "why": "new coin scan"})
        self.save()

    def run(self, iterations=None):
        n = 0
        while iterations is None or n < iterations:
            try:
                self.poll_once(time.time())
            except Exception as e:  # noqa: BLE001 - log and keep looping
                self.log.exception("poll failed: %s", e)
            n += 1
            if iterations is None or n < iterations:
                time.sleep(self.cfg["loop"]["poll_seconds"])


def self_test():
    """Run the unittest suite (no network)."""
    import unittest
    loader = unittest.TestLoader()
    suite = loader.discover("tests", pattern="test_*.py")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--iterations", type=int, default=None)
    ap.add_argument("--scan-once", action="store_true")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--report", nargs="?", const="trades-paper.csv",
                    metavar="JOURNAL",
                    help="performance report from a journal CSV "
                         "(default trades-paper.csv), no network")
    ap.add_argument("--report-format", choices=("text", "json"),
                    default="text")
    ap.add_argument("--check-config", action="store_true",
                    help="validate the config file and exit "
                         "(0 = ok, 1 = errors), no network")
    ap.add_argument("--compare-journals", nargs=2,
                    metavar=("BEFORE", "AFTER"),
                    help="compare two journal snapshots: append-only "
                         "growth vs rewritten history, no network")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    if args.report:
        try:
            summary = summarize(parse_journal(args.report))
        except (OSError, JournalError) as e:
            print(f"report failed: {e}", file=sys.stderr)
            return 1
        if args.report_format == "json":
            print(json.dumps(summary, indent=2))
        else:
            print(render_text(summary), end="")
        return 0

    if args.compare_journals:
        try:
            result = compare_journals(
                parse_journal(args.compare_journals[0]),
                parse_journal(args.compare_journals[1]))
        except (OSError, JournalError) as e:
            print(f"compare failed: {e}", file=sys.stderr)
            return 1
        if args.report_format == "json":
            print(json.dumps(result, indent=2))
        else:
            print(render_compare_text(result), end="")
        return 0

    try:
        cfg = load_config(args.config)
    except (OSError, ValueError) as e:
        print(f"config load failed: {e}", file=sys.stderr)
        return 1
    report = validate_config(cfg)
    if args.check_config:
        if args.report_format == "json":
            print(json.dumps(report, indent=2))
        else:
            print(render_config_text(report), end="")
        return 0 if report["ok"] else 1
    if not report["ok"]:
        # Fail fast: a contradictory config would otherwise run
        # forever doing nothing (or busy-loop the price API).
        print(render_config_text(report), end="", file=sys.stderr)
        return 1
    for w in report["warnings"]:
        print(f"config warning {w['path']}: {w['message']}",
              file=sys.stderr)
    log = setup_logging(cfg.get("loop", {}).get("log_file"))

    if args.scan_once or args.demo:
        cands, checked = scan_new_coins(cfg["discovery"], limit=5)
        print(f"checked {len(checked)}, passed {len(cands)}")
        for c in cands:
            print(f"  {c.get('symbol')} {c['mint'][:12]}.. "
                  f"score={c.get('score', 0):.2f}/10 "
                  f"mcap=${c.get('mcap') or 0:,.0f} "
                  f"vol24=${c.get('vol24') or 0:,.0f} "
                  f"age={c.get('age_h') or 0:.1f}h")
        if args.demo and cands:
            w = PaperWallet(cfg["paper"]["starting_usd"])
            s = NewCoinStrategy(cfg["strategy"])
            c = cands[0]
            price = token_prices_usd([c["mint"]]).get(c["mint"])
            if price:
                fill, qty = w.buy(c["mint"], cfg["strategy"]["trade_usd"],
                                  price, time.time())
                pnl, sell_fill = w.sell(c["mint"], price, time.time())
                print(f"demo buy {c.get('symbol')} @ ${fill:.8g} "
                      f"-> sell @ ${sell_fill:.8g} pnl=${pnl:.4f} "
                      f"(fees only, same price)")
        return 0

    Trader(cfg, log).run(args.iterations)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
