"""Journal review compare: did history change, or only grow?

Pattern studied from HKUDS/Vibe-Trading (MIT; README read via API,
nothing cloned or copied): compare two paper-trading reviews and, if
earlier records changed between them, flag the difference while
keeping both snapshots intact — a review must never quietly rewrite
the evidence it is based on.

Here the journal CSV is the evidence. ``compare_journals`` checks
whether the newer journal still starts with the older one, row for
row, exactly (append-only growth), and reports both summaries plus
the delta. Three verdicts:

- ``append_only`` — every old row is still there, unchanged, in
  order; new rows (if any) were only appended.
- ``history_changed`` — an old row was edited, removed, or reordered
  (first divergence is named). Both summaries are still reported;
  neither snapshot is discarded.
- ``truncated`` — the new journal is a strict prefix of the old:
  rows vanished from the end with no replacement.

Row identity is the full parsed record (ts, mode, side, mint,
symbol, qty, price, sol, pnl, why). Note qty/price/pnl compare as
parsed floats, so ``1.0`` vs ``1.00`` is not a change, but any value
change is. Stdlib only, fully offline.
"""
from .journal import HEADER
from .report import JournalError, summarize

_FIELDS = [f for f in HEADER]  # identity = every journal column


def _identity(row):
    return tuple(row[f] for f in _FIELDS)


def compare_journals(before_rows, after_rows):
    """Compare two validated journal row lists (see report.parse_journal)."""
    before_ids = [_identity(r) for r in before_rows]
    after_ids = [_identity(r) for r in after_rows]

    divergence = None  # 0-based row index of first mismatch
    for i, (b, a) in enumerate(zip(before_ids, after_ids)):
        if b != a:
            divergence = i
            break

    if divergence is not None:
        verdict = "history_changed"
    elif len(after_rows) < len(before_rows):
        verdict = "truncated"
    else:
        verdict = "append_only"

    # A rewritten journal may no longer summarize at all (e.g. a
    # removed BUY leaves an orphan SELL). That is evidence, not a
    # reason to crash: keep the verdict, report the error per side.
    def safe(rows):
        try:
            return summarize(rows), None
        except JournalError as e:
            return None, str(e)
    before, before_error = safe(before_rows)
    after, after_error = safe(after_rows)
    appended = (after_rows[len(before_rows):]
                if verdict == "append_only" else [])
    if before is not None and after is not None:
        delta = {
            "closed_positions": (after["closed_positions"]
                                 - before["closed_positions"]),
            "realized_pnl_usd": round(after["realized_pnl_usd"]
                                      - before["realized_pnl_usd"], 4),
            "wins": after["wins"] - before["wins"],
            "losses": after["losses"] - before["losses"],
            "open_positions": (len(after["open_positions"])
                               - len(before["open_positions"])),
        }
    else:
        delta = {"closed_positions": None, "realized_pnl_usd": None,
                 "wins": None, "losses": None, "open_positions": None}
    return {
        "verdict": verdict,
        "rows_before": len(before_rows),
        "rows_after": len(after_rows),
        "appended_rows": len(appended),
        "appended_buys": sum(1 for r in appended if r["side"] == "BUY"),
        "appended_sells": sum(1 for r in appended if r["side"] == "SELL"),
        "first_divergence_row": (divergence + 1
                                 if divergence is not None else None),
        "first_divergence_line": (before_rows[divergence]["_line"]
                                  if divergence is not None else None),
        "before": before,
        "before_error": before_error,
        "after": after,
        "after_error": after_error,
        "delta": delta,
    }


def render_compare_text(result):
    r = result
    d = r["delta"]
    lines = ["Paper journal review compare"]
    if r["verdict"] == "append_only":
        lines.append(
            f"  verdict: append_only — all {r['rows_before']} earlier "
            f"rows unchanged; {r['appended_rows']} new row(s) appended "
            f"({r['appended_buys']} buy(s), "
            f"{r['appended_sells']} sell(s))")
    elif r["verdict"] == "truncated":
        lines.append(
            f"  verdict: truncated — journal shrank from "
            f"{r['rows_before']} to {r['rows_after']} rows; "
            f"{r['rows_before'] - r['rows_after']} rows vanished")
    else:
        lines.append(
            f"  verdict: history_changed — earlier records differ "
            f"from row {r['first_divergence_row']} "
            f"(journal line {r['first_divergence_line']}); "
            f"both snapshots kept, trust neither delta blindly")
    for label in ("before", "after"):
        s = r[label]
        if s is None:
            lines.append(
                f"  {label}: {r['rows_' + label]} rows, "
                f"does not summarize: {r[label + '_error']}")
        else:
            lines.append(
                f"  {label}: {r['rows_' + label]} rows, "
                f"closed {s['closed_positions']}, "
                f"open {len(s['open_positions'])}, "
                f"realized ${s['realized_pnl_usd']:+.4f}, "
                f"verdict {s['verdict']}")
    if d["closed_positions"] is None:
        lines.append("  delta: n/a (a snapshot does not summarize)")
    else:
        lines.append(
            f"  delta: closed {d['closed_positions']:+d}, "
            f"realized ${d['realized_pnl_usd']:+.4f}, "
            f"wins {d['wins']:+d}, losses {d['losses']:+d}, "
            f"open {d['open_positions']:+d}")
    return "\n".join(lines) + "\n"
