"""Candidate ranking pipeline: score -> threshold -> dedup -> quota.

Discovery used to return filter-passing candidates in profile order
(newest first) and stop at the limit, so a barely-passing candidate
beat a much stronger one listed later, the same mint profiled twice
was checked twice, and one noisy dex could fill every slot. The audit
budget (on-chain RPC + RugCheck per candidate) was spent in arrival
order, not on the best candidates.

This module is the ranking stage between the filter and the audit,
written from the pipeline pattern of aggregator projects (score with
an explicit rubric, filter by threshold, merge duplicates, balance
quotas so one source cannot dominate) — reimplemented here for token
candidates, no code adopted:

- **Rubric score 0-10**, four named components (liquidity depth,
  turnover, freshness, momentum calm). Every component is reported,
  so a score can be explained, not just trusted.
- **Missing data is named, not assumed good.** A pump.fun bonding
  curve reports no USD liquidity: that component gets a neutral
  mid-low value and ``liq`` is listed in ``missing``. Missing
  momentum readings score low and are listed too.
- **Threshold** (``min_score``): below it, a candidate is dropped
  with the reason counted, never silently.
- **Dedup by mint**: exact duplicates merge, keeping the highest
  score; the merged count is reported. Same-symbol different-mint
  copycat clusters are *reported* in the summary but not dropped —
  hiding them would hide the risk; the operator decides.
- **Per-dex quota** (``max_per_dex``): caps how many slots one dex
  can take in the ranked list.
- **Deterministic order**: score desc, then 24h volume desc, then
  mint ascending — same input, same ranking, every run.

Malformed numbers (bool, NaN/inf, negative market cap) raise
``RankingError`` naming the mint: a candidate whose stats cannot be
trusted must not be ranked as if they were fine.

Stdlib only, fully offline. Scoring is a heuristic ordering aid,
not a prediction that a token will go up.
"""
import math

MAX_SCORE = 10.0


class RankingError(ValueError):
    """A candidate's stats are malformed and cannot be scored."""


def _num(cand, field, *, required=False, allow_negative=False):
    value = cand.get(field)
    if value is None:
        if required:
            raise RankingError(
                f"{cand.get('mint', '?')}: missing required {field}")
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RankingError(
            f"{cand.get('mint', '?')}: {field} not numeric: {value!r}")
    if not math.isfinite(value):
        raise RankingError(
            f"{cand.get('mint', '?')}: {field} not finite: {value!r}")
    if not allow_negative and value < 0:
        raise RankingError(
            f"{cand.get('mint', '?')}: {field} negative: {value!r}")
    return float(value)


def _band(value, bands):
    """First band whose floor ``value`` reaches wins; bands desc."""
    for floor, points in bands:
        if value >= floor:
            return points
    return 0.0


def score_candidate(cand):
    """Score one filter-passing candidate. Returns (score, detail).

    ``detail`` = {"components": {name: points}, "missing": [fields]}.
    """
    if not isinstance(cand, dict) or not cand.get("mint"):
        raise RankingError(f"candidate without mint: {cand!r}")
    mcap = _num(cand, "mcap", required=True)
    if mcap <= 0:
        raise RankingError(f"{cand['mint']}: mcap must be > 0")
    vol24 = _num(cand, "vol24", required=True)
    liq = _num(cand, "liq")
    age_h = _num(cand, "age_h")
    chg_h1 = _num(cand, "chg_h1", allow_negative=True)
    chg_m5 = _num(cand, "chg_m5", allow_negative=True)

    missing = []
    if liq is None:
        # Bonding-curve pairs report no USD liquidity. Neutral
        # mid-low, and named — not treated as deep liquidity.
        liquidity = 1.0
        missing.append("liq")
    else:
        liquidity = _band(liq / mcap, [(0.5, 3.0), (0.25, 2.5),
                                       (0.1, 2.0), (0.05, 1.0),
                                       (0.0, 0.5)])
        if liq == 0:
            liquidity = 0.0
    turnover = _band(vol24 / mcap, [(2.0, 3.0), (1.0, 2.5), (0.5, 2.0),
                                    (0.2, 1.5), (0.05, 1.0), (0.0, 0.5)])
    if vol24 == 0:
        turnover = 0.0
    if age_h is None:
        freshness = 0.5
        missing.append("age_h")
    elif age_h <= 1:
        freshness = 2.0
    elif age_h <= 4:
        freshness = 1.5
    elif age_h <= 12:
        freshness = 1.0
    elif age_h <= 24:
        freshness = 0.5
    else:
        freshness = 0.0
    if chg_h1 is None or chg_m5 is None:
        momentum = 0.5
        if chg_h1 is None:
            missing.append("chg_h1")
        if chg_m5 is None:
            missing.append("chg_m5")
    elif 0 <= chg_h1 <= 50 and abs(chg_m5) <= 5:
        momentum = 2.0
    elif -20 <= chg_h1 <= 100 and abs(chg_m5) <= 10:
        momentum = 1.0
    else:
        momentum = 0.0

    components = {"liquidity": liquidity, "turnover": turnover,
                  "freshness": freshness, "momentum": momentum}
    score = round(sum(components.values()), 2)
    return score, {"components": components, "missing": missing}


def rank_candidates(cands, cfg=None, limit=None):
    """Score, threshold, dedup, quota-balance and order candidates.

    ``cfg`` keys (all optional): ``min_score`` (default 0),
    ``max_per_dex`` (default None = no cap). ``limit`` caps the
    returned list after quotas. Returns (ranked, summary); each
    ranked candidate is a copy with ``score``/``score_detail`` added
    (inputs are not mutated). Summary counts every drop by reason.
    """
    cfg = cfg or {}
    min_score = cfg.get("min_score", 0)
    if (isinstance(min_score, bool)
            or not isinstance(min_score, (int, float))
            or not math.isfinite(min_score)
            or not 0 <= min_score <= MAX_SCORE):
        raise RankingError(f"bad min_score: {min_score!r}")
    max_per_dex = cfg.get("max_per_dex")
    if max_per_dex is not None and (
            isinstance(max_per_dex, bool)
            or not isinstance(max_per_dex, int) or max_per_dex < 1):
        raise RankingError(f"bad max_per_dex: {max_per_dex!r}")
    if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int)
            or limit < 1):
        raise RankingError(f"bad limit: {limit!r}")

    summary = {"input": len(cands), "duplicates_merged": 0,
               "below_threshold": 0, "quota_dropped": 0,
               "over_limit": 0, "symbol_clusters": {}}

    by_mint = {}
    for cand in cands:
        score, detail = score_candidate(cand)
        entry = dict(cand, score=score, score_detail=detail)
        mint = entry["mint"]
        if mint in by_mint:
            summary["duplicates_merged"] += 1
            if score <= by_mint[mint]["score"]:
                continue
        by_mint[mint] = entry

    kept = []
    for entry in by_mint.values():
        if entry["score"] < min_score:
            summary["below_threshold"] += 1
        else:
            kept.append(entry)

    kept.sort(key=lambda e: (-e["score"], -(e.get("vol24") or 0),
                             e["mint"]))

    # Copycat clusters: same symbol, different mints. Reported,
    # not dropped.
    symbols = {}
    for entry in kept:
        symbol = (entry.get("symbol") or "").strip().upper()
        if symbol:
            symbols.setdefault(symbol, []).append(entry["mint"])
    summary["symbol_clusters"] = {
        s: sorted(mints) for s, mints in sorted(symbols.items())
        if len(mints) > 1}

    if max_per_dex is not None:
        per_dex = {}
        balanced = []
        for entry in kept:
            dex = entry.get("dex") or "unknown"
            if per_dex.get(dex, 0) >= max_per_dex:
                summary["quota_dropped"] += 1
                continue
            per_dex[dex] = per_dex.get(dex, 0) + 1
            balanced.append(entry)
        kept = balanced

    if limit is not None and len(kept) > limit:
        summary["over_limit"] = len(kept) - limit
        kept = kept[:limit]

    summary["ranked"] = len(kept)
    return kept, summary


def render_ranking_text(ranked, summary):
    lines = [
        "Candidate ranking "
        f"(input {summary['input']}, ranked {summary['ranked']}, "
        f"duplicates merged {summary['duplicates_merged']}, "
        f"below threshold {summary['below_threshold']}, "
        f"quota dropped {summary['quota_dropped']}, "
        f"over limit {summary['over_limit']})",
    ]
    for i, entry in enumerate(ranked, start=1):
        comp = entry["score_detail"]["components"]
        missing = entry["score_detail"]["missing"]
        lines.append(
            f"  {i}. {entry.get('symbol') or entry['mint'][:8]} "
            f"score {entry['score']:.2f}/10 "
            f"(liq {comp['liquidity']:.1f} turn {comp['turnover']:.1f} "
            f"fresh {comp['freshness']:.1f} mom {comp['momentum']:.1f})"
            + (f" missing: {','.join(missing)}" if missing else ""))
    for symbol, mints in summary["symbol_clusters"].items():
        lines.append(
            f"  copycat cluster: {symbol} x{len(mints)} "
            f"({', '.join(m[:8] for m in mints)})")
    return "\n".join(lines) + "\n"
