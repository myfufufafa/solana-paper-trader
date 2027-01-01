# solana-paper-trader

Paper-trade newly listed Solana memecoins at live prices — no wallet, no
private key, no real money. A clean, stdlib-only extraction of the paper
engine from a live Jupiter trading bot that ran on Solana mainnet in
November 2026 (paper + real modes). This repo is the **paper half only**:
every fill is simulated at live Dexscreener prices with 0.3% slippage
and ~$0.0004 network fee per fill, so paper results don't look better
than reality.

## Strategy (v3)

New-coin momentum, small and disciplined:

- **Discovery** — Dexscreener's 30 newest profiled tokens, filtered to
  Solana pairs ≤24h old, market cap $5k–$500k, 24h volume ≥$1k, with a
  social footprint; rejects tokens that already pumped >100% in 1h or
  moved >10% in 5 minutes (buying the top is how you become exit
  liquidity).
- **Safety audit (before every buy)** — on-chain mint check via Solana
  RPC + RugCheck: freeze authority, dangerous Token-2022 extensions
  (transfer hook, permanent delegate, transfer fee…), mint authority,
  top-holder concentration, creator rug history.
- **Exits** — TP1 +25% sells 50%, runner sells all at +50% or on a
  trailing stop back to +20%; stop-loss −15%; rug signals (crash >10%
  in one poll, or pair liquidity −40% since buy) sell everything at
  once; 24h timeout.
- **Discipline gates** — 2 consecutive losses → 24h no-entry cooldown;
  3 losses in a day → stop entries for the day. Gates persist across
  restarts (a restart once wiped a cooldown and the bot bought 2 rugs).

## What this is NOT

- Not financial advice. Paper results are not a promise of real profit;
  the original bot's real-money P&L was negative (−$0.47 over its first
  days at $1/trade — fees eat small trades alive).
- Not a rug detector. The audit is a heuristic screen: it catches
  classic patterns, not intent. A token named "RUGSEM" once passed the
  filter because its numbers looked fine.
- Don't claim the strategy is "validated" before 30+ paper trades —
  every trade is journaled to CSV for that review.

## Quick start

```bash
cp config.example.json config.json   # edit thresholds if you like
python3 run.py --self-test           # logic tests, no network
python3 run.py --check-config        # validate config.json, no network
python3 run.py --report              # journal performance report
python3 run.py --compare-journals old.csv trades-paper.csv  # history check
python3 run.py --scan-once          # one live discovery scan
python3 run.py --demo                # scan, buy $1 (paper), sell at once
python3 run.py --iterations 3        # 3 poll cycles, then stop
python3 run.py                       # loop forever (30s poll)
```

Python 3.10+, no dependencies — only the standard library plus `curl`
(for chunked HTTP responses that `urllib` chokes on behind some proxies).
Logs to `logs/bot.log`, trades to `trades-paper.csv`, discipline state to
`state-paper.json`.

## Layout

| Module | What it does |
| --- | --- |
| `paper_trader/strategy.py` | Entry/exit rules + discipline gates |
| `paper_trader/paper.py` | Paper wallet: cash, positions, slippage, fees |
| `paper_trader/discovery.py` | New-token scan + filter (Dexscreener) |
| `paper_trader/ranking.py` | Candidate ranking: rubric score, threshold, mint dedup, per-dex quota |
| `paper_trader/audit.py` | On-chain mint audit + RugCheck (fail-open on RPC failure, fail-closed on bad mint) |
| `paper_trader/prices.py` | Live USD prices, median across pairs (one pool can lie) |
| `paper_trader/regime.py` | SOL 24h change as a market-regime gate |
| `paper_trader/http.py` | `curl` GET JSON with retries + `urllib` fallback |
| `paper_trader/state.py` | Atomic JSON state (gates survive restarts) |
| `paper_trader/journal.py` | CSV trade journal |
| `paper_trader/report.py` | Journal performance report (fail-closed parse, per-position PnL) |
| `paper_trader/review.py` | Journal review compare: append-only growth vs rewritten history |
| `paper_trader/config_check.py` | Config doctor: fail-fast validation before the loop starts |

## Tests

```bash
python3 run.py --self-test
# or: python3 -m unittest discover -s tests -v
```

103 tests, all offline (fixtures only). Live smoke test: `--scan-once`
against Dexscreener + a `--demo` buy/sell round-trip.

## Journal report

```bash
python3 run.py --report trades-paper.csv            # text
python3 run.py --report trades-paper.csv --report-format json
```

Parses the journal strictly (exact header, validated rows, line numbers
in errors) and reports per **closed position** — a TP1 partial sell
plus the runner exit is one trade, not two: win rate, realized PnL,
expectancy, profit factor, max drawdown of the cumulative curve,
consecutive-loss streak, exit-reason counts, and still-open positions.
Below 30 closed positions the verdict is `insufficient_sample` — the
"don't claim validated" rule above, enforced in code. A sell with no
matching open quantity is an error, never silently dropped. See
`examples/journal-sample.csv` + `examples/report-sample.txt` (fictional).

## Journal review compare

```bash
python3 run.py --compare-journals journal-last-week.csv trades-paper.csv
python3 run.py --compare-journals a.csv b.csv --report-format json
```

A journal is evidence; a later review must not quietly rewrite it.
This checks whether the newer journal still starts with the older
one row-for-row exactly: `append_only` (history intact, new rows
appended — delta of closed positions / realized PnL / wins /
losses reported), `history_changed` (an earlier row was edited,
removed, or reordered — first divergence named, both summaries
kept), or `truncated` (rows vanished from the end). A rewritten
journal that no longer summarizes (e.g. a removed BUY leaves an
orphan SELL) is flagged with its error, not crashed on. See
`examples/journal-sample-after.csv` + `examples/compare-sample.txt`
(fictional).

Discipline gates judge **closed positions**, not sell events: a TP1
partial win does not reset the consecutive-loss streak early, and a
runner loss after a bigger TP1 win is not a losing trade.

## Candidate ranking

Discovery used to return filter-passing candidates in profile order
(newest first) and stop at the limit — a barely-passing candidate
beat a stronger one listed later, and the on-chain audit budget was
spent in arrival order. Now the pipeline is filter → **rank** →
audit in ranked order until the limit passes:

- **Rubric score 0–10**: liquidity depth (liq/mcap, 0–3), turnover
  (vol24/mcap, 0–3), freshness (pair age, 0–2), momentum calm
  (h1/m5 in sane bands, 0–2). Every component is reported.
- **Missing data is named, not assumed good**: a pump.fun bonding
  curve reports no USD liquidity, so that component scores a
  neutral 1.0 and `liq` is listed under `missing`.
- **Threshold + quota**: `discovery.min_score` (example: 3.0) drops
  weak candidates with the drop counted; `discovery.max_per_dex`
  (example: 2) stops one dex filling every slot.
- **Dedup by mint** (duplicates merged, best score kept);
  same-symbol different-mint copycat clusters are reported, not
  hidden. Order is deterministic: score, then volume, then mint.
- Malformed stats (NaN, negative mcap, bool) raise an error naming
  the mint instead of being ranked as if fine.

Scoring is a heuristic ordering aid, not a prediction. See
`examples/ranking-sample.txt` (fictional candidates).

## Config doctor

```bash
python3 run.py --check-config                 # config.json
python3 run.py --check-config --config other.json --report-format json
```

A bad config used to fail late: a missing key crashed inside a poll
cycle, and a plausible-but-wrong config (`tp1_pct` above `tp2_pct`,
`min_mcap_usd` above `max_mcap_usd`, `poll_seconds: 0`) ran forever
doing nothing — or busy-looping the price API. Now the whole config
is validated offline before startup, and the loop refuses to start
on errors:

- **Errors** (exit 1): missing required keys/sections, wrong types
  (`bool` is not a number, `"30"` is not 30), non-finite or
  out-of-range values, and cross-field contradictions — TP1 >= TP2
  (checked against code defaults, so `tp1_pct: 0.6` alone still
  contradicts the default TP2 0.50), trail >= TP1, min mcap > max
  mcap, trade size larger than the whole paper balance, empty
  `allowed_dexes`.
- **Warnings** (exit 0): unknown keys (a typo'd key is silently
  ignored by the code, so the operator's intent never took effect),
  slots that can never fill (`max_positions x trade_usd` over the
  balance), TP1 gains under the round-trip fee floor, very fast
  polling, `min_score` so high almost nothing can pass.
- Every finding names its dotted path and the offending value.
  Validation never mutates the config and never fills in defaults —
  it judges what the operator actually wrote. See
  `examples/config-check-sample.txt` (fictional).

## Known findings (from the live bot, Nov 2026)

- Jupiter Quote API was unreachable from this VM (connection closed, no
  response) while Dexscreener and Solana public RPC worked — prices here
  come from Dexscreener, not Jupiter.
- Dexscreener returns *all* pairs containing a mint; a single pool can
  report a wild price (BONK/Meteora once reported 0.01114 vs ~0.00000217
  real). Median across pairs fixes it.
- Pump.fun tokens on the bonding curve use Token-2022 with only the
  metadata extension — Token-2022 alone is not a rejection signal.

## License

MIT — see `LICENSE`.
