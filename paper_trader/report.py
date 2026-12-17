"""Journal performance report: what the paper trades actually did.

The journal (``trades-paper.csv``) is the only evidence the strategy
works or not, so this module reads it strictly and reports honestly:

- **Fail-closed parsing.** The header must match the journal schema
  exactly; every row is validated (timestamp, side, positive qty/price,
  numeric PnL) with its line number in the error. A corrupt journal
  produces an error, never a quietly wrong report.
- **Positions, not sell events.** A TP1 partial sell plus a runner exit
  is ONE trade. Buys/sells are matched per mint; a position counts as
  closed only when its quantity reaches zero, and its PnL is the sum
  of its sell PnLs. A sell with no matching open quantity is an error
  (orphan sell), not silently dropped.
- **Sample-size honesty.** Below ``MIN_TRADES_FOR_VERDICT`` closed
  positions the verdict is ``insufficient_sample`` — the README rule
  ("don't claim validated before 30+ paper trades") enforced in code,
  not just prose. Win rate / expectancy are still shown, labelled as
  small-sample numbers.
- **One canonical summary, two renderers** (text + JSON dict), so the
  human and machine views can never drift apart.

Stdlib only, fully offline.
"""
import csv
import math

from .journal import HEADER

MIN_TRADES_FOR_VERDICT = 30
_QTY_EPS = 1e-9


class JournalError(ValueError):
    """The journal file does not match the expected schema."""


def _num(value, field, line):
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise JournalError(f"line {line}: {field} not numeric: {value!r}")
    if not math.isfinite(out):
        raise JournalError(f"line {line}: {field} not finite: {value!r}")
    return out


def parse_journal(path):
    """Read + validate a journal CSV. Returns a list of row dicts."""
    with open(path, newline="") as f:
        reader = csv.reader(f)
        try:
            header = next(reader)
        except StopIteration:
            raise JournalError("empty journal file")
        if header != HEADER:
            raise JournalError(
                f"header mismatch: expected {HEADER}, got {header}")
        rows = []
        for line, raw in enumerate(reader, start=2):
            if not raw or all(not c.strip() for c in raw):
                continue
            if len(raw) != len(HEADER):
                raise JournalError(
                    f"line {line}: expected {len(HEADER)} fields, "
                    f"got {len(raw)}")
            row = dict(zip(HEADER, raw))
            ts = _num(row["ts"], "ts", line)
            if ts < 0 or ts != int(ts):
                raise JournalError(f"line {line}: bad ts {row['ts']!r}")
            row["ts"] = int(ts)
            if row["side"] not in ("BUY", "SELL"):
                raise JournalError(f"line {line}: bad side {row['side']!r}")
            if not row["mint"].strip():
                raise JournalError(f"line {line}: empty mint")
            row["qty"] = _num(row["qty"], "qty", line)
            row["price_usd"] = _num(row["price_usd"], "price_usd", line)
            row["pnl_usd"] = _num(row["pnl_usd"], "pnl_usd", line)
            if row["qty"] <= 0:
                raise JournalError(f"line {line}: qty must be > 0")
            if row["price_usd"] <= 0:
                raise JournalError(f"line {line}: price_usd must be > 0")
            if row["side"] == "BUY" and row["pnl_usd"] != 0:
                raise JournalError(
                    f"line {line}: BUY row with nonzero pnl_usd")
            row["_line"] = line
            rows.append(row)
    return rows


def _exit_category(why):
    """Bucket a free-text exit reason: 'TP1 +25%' -> 'TP1', etc."""
    text = (why or "").strip()
    if not text:
        return "unspecified"
    return text.split()[0].rstrip(":").upper()


def summarize(rows):
    """Canonical performance summary from validated journal rows."""
    open_pos = {}   # mint -> {"qty", "symbol", "pnl", "sells"}
    closed = []     # {"mint", "symbol", "pnl", "sells", "closed_ts"}
    buys = sells = 0
    exit_reasons = {}
    for row in rows:
        mint = row["mint"]
        if row["side"] == "BUY":
            buys += 1
            pos = open_pos.setdefault(
                mint, {"qty": 0.0, "symbol": row["symbol"],
                       "pnl": 0.0, "sells": 0})
            pos["qty"] += row["qty"]
            if row["symbol"]:
                pos["symbol"] = row["symbol"]
        else:
            sells += 1
            pos = open_pos.get(mint)
            if pos is None or row["qty"] > pos["qty"] + _QTY_EPS:
                raise JournalError(
                    f"line {row['_line']}: SELL {row['qty']} of {mint} "
                    f"exceeds open quantity "
                    f"{0.0 if pos is None else pos['qty']}")
            pos["qty"] -= row["qty"]
            pos["pnl"] = round(pos["pnl"] + row["pnl_usd"], 4)
            pos["sells"] += 1
            cat = _exit_category(row["why"])
            exit_reasons[cat] = exit_reasons.get(cat, 0) + 1
            if pos["qty"] <= _QTY_EPS:
                closed.append({"mint": mint, "symbol": pos["symbol"],
                               "pnl_usd": pos["pnl"],
                               "sells": pos["sells"],
                               "closed_ts": row["ts"]})
                del open_pos[mint]

    pnls = [c["pnl_usd"] for c in closed]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    gross_profit = round(sum(wins), 4)
    gross_loss = round(sum(losses), 4)
    realized = round(sum(pnls), 4)

    # Max drawdown of the cumulative realized-PnL curve (closed order).
    cum = peak = max_dd = 0.0
    max_consec_losses = consec = 0
    for p in pnls:
        cum = round(cum + p, 4)
        peak = max(peak, cum)
        max_dd = max(max_dd, round(peak - cum, 4))
        consec = consec + 1 if p < 0 else 0
        max_consec_losses = max(max_consec_losses, consec)

    n = len(closed)
    return {
        "buys": buys,
        "sells": sells,
        "closed_positions": n,
        "open_positions": [
            {"mint": m, "symbol": p["symbol"], "qty": p["qty"],
             "realized_pnl_usd": p["pnl"]}
            for m, p in sorted(open_pos.items())],
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": n - len(wins) - len(losses),
        "win_rate": round(len(wins) / n, 4) if n else None,
        "realized_pnl_usd": realized,
        "gross_profit_usd": gross_profit,
        "gross_loss_usd": gross_loss,
        "profit_factor": (round(gross_profit / abs(gross_loss), 4)
                          if gross_loss else None),
        "expectancy_usd": round(realized / n, 4) if n else None,
        "avg_win_usd": (round(gross_profit / len(wins), 4)
                        if wins else None),
        "avg_loss_usd": (round(gross_loss / len(losses), 4)
                         if losses else None),
        "best_usd": max(pnls) if pnls else None,
        "worst_usd": min(pnls) if pnls else None,
        "max_drawdown_usd": max_dd,
        "max_consecutive_losses": max_consec_losses,
        "exit_reasons": dict(sorted(exit_reasons.items())),
        "min_trades_for_verdict": MIN_TRADES_FOR_VERDICT,
        "verdict": ("insufficient_sample" if n < MIN_TRADES_FOR_VERDICT
                    else "sample_size_met"),
    }


def render_text(summary):
    s = summary
    def money(v):
        return "n/a" if v is None else f"${v:+.4f}"
    lines = [
        "Paper journal report",
        f"  buys {s['buys']}  sells {s['sells']}  "
        f"closed positions {s['closed_positions']}  "
        f"open {len(s['open_positions'])}",
        f"  wins {s['wins']}  losses {s['losses']}  "
        f"breakeven {s['breakeven']}  "
        f"win rate {'n/a' if s['win_rate'] is None else format(s['win_rate'], '.1%')}",
        f"  realized PnL {money(s['realized_pnl_usd'])}  "
        f"expectancy/position {money(s['expectancy_usd'])}",
        f"  gross profit {money(s['gross_profit_usd'])}  "
        f"gross loss {money(s['gross_loss_usd'])}  "
        f"profit factor {s['profit_factor'] if s['profit_factor'] is not None else 'n/a'}",
        f"  avg win {money(s['avg_win_usd'])}  "
        f"avg loss {money(s['avg_loss_usd'])}  "
        f"best {money(s['best_usd'])}  worst {money(s['worst_usd'])}",
        f"  max drawdown ${s['max_drawdown_usd']:.4f}  "
        f"max consecutive losses {s['max_consecutive_losses']}",
    ]
    if s["exit_reasons"]:
        lines.append("  exits: " + ", ".join(
            f"{k} x{v}" for k, v in s["exit_reasons"].items()))
    for p in s["open_positions"]:
        lines.append(f"  open: {p['symbol'] or p['mint'][:8]} "
                     f"qty {p['qty']:.6g} "
                     f"realized {money(p['realized_pnl_usd'])}")
    if s["verdict"] == "insufficient_sample":
        lines.append(
            f"  verdict: insufficient_sample — "
            f"{s['closed_positions']}/{s['min_trades_for_verdict']} "
            f"closed positions; do not claim the strategy is validated")
    else:
        lines.append(
            f"  verdict: sample_size_met — "
            f"{s['closed_positions']} closed positions "
            f"(>= {s['min_trades_for_verdict']}); judge expectancy, "
            f"not win rate alone")
    return "\n".join(lines) + "\n"
