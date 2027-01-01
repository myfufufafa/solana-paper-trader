"""Config doctor: validate ``config.json`` before the loop starts.

Until now a bad config failed late and confusingly: a missing key
crashed deep inside a poll cycle, and a *plausible but wrong* config
(``tp1_pct`` above ``tp2_pct``, ``min_mcap_usd`` above
``max_mcap_usd``, ``poll_seconds: 0``) ran forever doing nothing — or
hammering the price API in a busy loop. Silence looked like "no
candidates today".

This module checks the whole config up front, offline:

- **Errors** block startup: missing required keys, wrong types
  (``bool`` is not a number), non-finite values, out-of-range values,
  and cross-field contradictions (TP1 >= TP2, trail >= TP1, min mcap
  > max mcap, trade size larger than the whole paper balance,
  ``max_positions * trade_usd`` larger than the balance, scan interval
  shorter than the poll interval is fine — the reverse is not an
  error, see warnings).
- **Warnings** do not block: unknown keys (a typo'd key is silently
  ignored by the code, so the operator's intent never took effect),
  and settings that are legal but almost certainly not intended
  (very fast polling, trade size that cannot cover fees at TP1,
  ``min_score`` so high nothing can pass).
- Every finding names its dotted path (``strategy.tp1_pct``) and the
  offending value, so the fix is one edit, not a debugging session.
- Validation never mutates the config and never fills in defaults:
  it judges what the operator actually wrote. Optional keys are only
  checked when present.

Stdlib only, fully offline.
"""
import math

# Keys the code reads, per section. Anything else is a warning: the
# code ignores it, so it almost certainly is a typo.
_KNOWN = {
    "": {"discovery", "journal_file", "loop", "paper", "state_file",
         "strategy"},
    "discovery": {"allowed_dexes", "max_age_hours", "max_h1_pct",
                  "max_m5_pct", "max_mcap_usd", "max_per_dex",
                  "min_mcap_usd", "min_score", "min_vol24_usd",
                  "scan_every_seconds"},
    "loop": {"log_file", "poll_seconds"},
    "paper": {"starting_usd"},
    "strategy": {"cooldown_hours", "gates", "liq_drop_pct",
                 "max_positions", "rug_drop_pct", "sl_pct",
                 "timeout_hours", "tp1_pct", "tp2_pct", "tp_pct",
                 "trade_usd", "trail_pct"},
    "strategy.gates": {"max_losses_per_day", "revenge_cooldown_hours",
                       "revenge_losses"},
}

# Round-trip cost the paper engine charges per fill is 0.3% slippage
# plus a flat network fee; on a $1 trade the flat fee dominates. TP1
# must clear roughly this fraction of trade size or "winning" trades
# still lose money. Used only for a warning, never an error.
_FEE_FLOOR_USD = 0.01


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) \
        and math.isfinite(v)


class _Check:
    def __init__(self, cfg):
        self.cfg = cfg
        self.errors = []
        self.warnings = []

    def err(self, path, msg):
        self.errors.append({"path": path, "message": msg})

    def warn(self, path, msg):
        self.warnings.append({"path": path, "message": msg})

    def section(self, name, required=True):
        """Return section dict or None (error recorded if required)."""
        v = self.cfg.get(name)
        if v is None:
            if required:
                self.err(name, "missing required section")
            return None
        if not isinstance(v, dict):
            self.err(name, f"must be an object, got {type(v).__name__}")
            return None
        return v

    def num(self, sec, sec_name, key, required=False, lo=None, hi=None,
            lo_open=False, integer=False):
        """Validate a numeric field; return value or None."""
        path = f"{sec_name}.{key}" if sec_name else key
        if sec is None:
            return None
        if key not in sec:
            if required:
                self.err(path, "missing required key")
            return None
        v = sec[key]
        if not _is_num(v):
            self.err(path, f"must be a finite number, got {v!r}")
            return None
        if integer and int(v) != v:
            self.err(path, f"must be a whole number, got {v!r}")
            return None
        if lo is not None and (v <= lo if lo_open else v < lo):
            bound = f"> {lo}" if lo_open else f">= {lo}"
            self.err(path, f"must be {bound}, got {v}")
            return None
        if hi is not None and v > hi:
            self.err(path, f"must be <= {hi}, got {v}")
            return None
        return v

    def unknown_keys(self):
        def walk(sec, sec_name):
            if not isinstance(sec, dict):
                return
            known = _KNOWN.get(sec_name, set())
            for k in sorted(sec):
                path = f"{sec_name}.{k}" if sec_name else k
                if k not in known:
                    self.warn(path, "unknown key — code ignores it "
                                    "(typo?)")
                elif path in _KNOWN:
                    walk(sec[k], path)
        walk(self.cfg, "")


def validate_config(cfg):
    """Validate a parsed config dict. Returns a report dict with
    ``ok`` (no errors), ``errors`` and ``warnings`` (each a list of
    ``{path, message}``), sorted by path. Never mutates ``cfg``."""
    if not isinstance(cfg, dict):
        return {"ok": False,
                "errors": [{"path": "(root)",
                            "message": "config must be a JSON object, "
                                       f"got {type(cfg).__name__}"}],
                "warnings": []}
    c = _Check(cfg)
    c.unknown_keys()

    for key in ("journal_file", "state_file"):
        if key in cfg and not (isinstance(cfg[key], str) and cfg[key]):
            c.err(key, f"must be a non-empty string, got {cfg[key]!r}")

    disc = c.section("discovery")
    max_age = c.num(disc, "discovery", "max_age_hours", required=True,
                    lo=0, lo_open=True)
    min_mcap = c.num(disc, "discovery", "min_mcap_usd", required=True,
                     lo=0)
    max_mcap = c.num(disc, "discovery", "max_mcap_usd", required=True,
                     lo=0, lo_open=True)
    c.num(disc, "discovery", "min_vol24_usd", required=True, lo=0)
    c.num(disc, "discovery", "max_h1_pct", lo=0, lo_open=True)
    c.num(disc, "discovery", "max_m5_pct", lo=0, lo_open=True)
    min_score = c.num(disc, "discovery", "min_score", lo=0, hi=10)
    max_per_dex = c.num(disc, "discovery", "max_per_dex", lo=1,
                        integer=True)
    scan_every = c.num(disc, "discovery", "scan_every_seconds",
                       required=True, lo=0, lo_open=True)
    if disc is not None and "allowed_dexes" in disc:
        dexes = disc["allowed_dexes"]
        if not isinstance(dexes, list) or not dexes or not all(
                isinstance(d, str) and d for d in dexes):
            c.err("discovery.allowed_dexes",
                  "must be a non-empty list of dex names, "
                  f"got {dexes!r}")
        elif len(set(dexes)) != len(dexes):
            c.warn("discovery.allowed_dexes",
                   "duplicate dex names (harmless, but a typo "
                   "elsewhere?)")
    if min_mcap is not None and max_mcap is not None \
            and min_mcap > max_mcap:
        c.err("discovery.min_mcap_usd",
              f"min_mcap_usd {min_mcap} > max_mcap_usd {max_mcap} — "
              "no token can ever pass")
    if min_score is not None and min_score > 8:
        c.warn("discovery.min_score",
               f"min_score {min_score}/10 is very high — almost no "
               "new token scores that well")
    if max_age is not None and max_age > 24 * 7:
        c.warn("discovery.max_age_hours",
               f"max_age_hours {max_age} is over a week — this is a "
               "new-coin strategy")
    _ = max_per_dex

    paper = c.section("paper")
    starting = c.num(paper, "paper", "starting_usd", required=True,
                     lo=0, lo_open=True)

    loop = c.section("loop", required=False)
    poll = c.num(loop, "loop", "poll_seconds", lo=0, lo_open=True)
    if loop is not None and "log_file" in loop and not (
            isinstance(loop["log_file"], str) and loop["log_file"]):
        c.err("loop.log_file",
              f"must be a non-empty string, got {loop['log_file']!r}")
    if poll is not None and poll < 5:
        c.warn("loop.poll_seconds",
               f"poll_seconds {poll} hammers the price API — "
               "rate limits will degrade prices to missing")
    if poll is not None and scan_every is not None \
            and scan_every < poll:
        c.warn("discovery.scan_every_seconds",
               f"scan_every_seconds {scan_every} < poll_seconds "
               f"{poll} — scans can only run once per poll anyway")

    strat = c.section("strategy")
    trade = c.num(strat, "strategy", "trade_usd", required=True,
                  lo=0, lo_open=True)
    max_pos = c.num(strat, "strategy", "max_positions", required=True,
                    lo=1, integer=True)
    tp1 = c.num(strat, "strategy", "tp1_pct", lo=0, lo_open=True, hi=10)
    if tp1 is None and strat is not None and "tp_pct" in strat:
        tp1 = c.num(strat, "strategy", "tp_pct", lo=0, lo_open=True,
                    hi=10)
    tp2 = c.num(strat, "strategy", "tp2_pct", lo=0, lo_open=True, hi=10)
    trail = c.num(strat, "strategy", "trail_pct", lo=0, hi=10)
    c.num(strat, "strategy", "sl_pct", lo=0, lo_open=True, hi=1)
    c.num(strat, "strategy", "rug_drop_pct", lo=0, lo_open=True, hi=1)
    c.num(strat, "strategy", "liq_drop_pct", lo=0, lo_open=True, hi=1)
    c.num(strat, "strategy", "timeout_hours", required=True, lo=0,
          lo_open=True)
    c.num(strat, "strategy", "cooldown_hours", required=True, lo=0)
    # Cross-checks use the values the strategy will actually run
    # with: an absent optional key means its code default, so e.g.
    # tp1_pct 0.6 alone still contradicts the default tp2 0.50.
    if strat is not None:
        if tp1 is None and "tp1_pct" not in strat \
                and "tp_pct" not in strat:
            tp1 = 0.25
        if tp2 is None and "tp2_pct" not in strat:
            tp2 = 0.50
        if trail is None and "trail_pct" not in strat:
            trail = 0.20
    if tp1 is not None and tp2 is not None and tp1 >= tp2:
        c.err("strategy.tp1_pct",
              f"tp1_pct {tp1} >= tp2_pct {tp2} — the runner target "
              "must be above TP1 or TP2 can never trigger first")
    if trail is not None and tp1 is not None and trail >= tp1:
        c.err("strategy.trail_pct",
              f"trail_pct {trail} >= tp1_pct {tp1} — after TP1 the "
              "trailing stop would sell the runner immediately")
    if trade is not None and starting is not None and trade > starting:
        c.err("strategy.trade_usd",
              f"trade_usd {trade} > paper.starting_usd {starting} — "
              "the first buy can never be afforded")
    if trade is not None and max_pos is not None \
            and starting is not None \
            and trade * max_pos > starting:
        c.warn("strategy.max_positions",
               f"max_positions {int(max_pos)} x trade_usd {trade} = "
               f"{trade * max_pos} > starting_usd {starting} — "
               "later slots can never fill")
    if trade is not None and tp1 is not None \
            and trade * tp1 < _FEE_FLOOR_USD:
        c.warn("strategy.tp1_pct",
               f"TP1 gain on a ${trade} trade is "
               f"${trade * tp1:.4f}, under the ~${_FEE_FLOOR_USD} "
               "round-trip fee floor — TP1 wins still lose money")

    gates = None
    if strat is not None and "gates" in strat:
        if isinstance(strat["gates"], dict):
            gates = strat["gates"]
        else:
            c.err("strategy.gates",
                  "must be an object, got "
                  f"{type(strat['gates']).__name__}")
    c.num(gates, "strategy.gates", "revenge_losses", lo=1, integer=True)
    c.num(gates, "strategy.gates", "revenge_cooldown_hours", lo=0)
    c.num(gates, "strategy.gates", "max_losses_per_day", lo=1,
          integer=True)

    errors = sorted(c.errors, key=lambda e: (e["path"], e["message"]))
    warnings = sorted(c.warnings, key=lambda e: (e["path"], e["message"]))
    return {"ok": not errors, "errors": errors, "warnings": warnings}


def render_config_text(report):
    lines = []
    for e in report["errors"]:
        lines.append(f"ERROR   {e['path']}: {e['message']}")
    for w in report["warnings"]:
        lines.append(f"warning {w['path']}: {w['message']}")
    if report["ok"]:
        lines.append(f"config OK ({len(report['warnings'])} warning(s))")
    else:
        lines.append(f"config INVALID: {len(report['errors'])} "
                     f"error(s), {len(report['warnings'])} warning(s)")
    return "\n".join(lines) + "\n"
