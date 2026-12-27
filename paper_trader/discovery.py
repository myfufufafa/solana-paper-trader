"""Discovery koin baru Solana via Dexscreener (REST, tanpa websocket).

Sumber: GET /token-profiles/latest/v1 (30 token terbaru berprofil) +
GET /latest/dex/tokens/<mint> (umur pair, mcap, volume, likuiditas).

Filter "potensial" (paper — bukan jaminan cuan, hanya menyaring sampah):
- umur pair <= max_age_hours (baru)
- market cap di [min_mcap, max_mcap] (hidup, belum ke-pump jauh)
- volume 24 jam >= min_vol24 (ada yang trading)
- punya jejak sosial: link twitter/telegram/website ATAU deskripsi
- pair pump.fun diterima walau likuiditas None (bonding curve tidak
  melaporkan likuiditas USD seperti pool AMM); pair AMM butuh liq >= $5.000
"""
import time

from paper_trader.audit import audit_token
from paper_trader.http import get_json
from paper_trader.ranking import rank_candidates

PROFILES_URL = "https://api.dexscreener.com/token-profiles/latest/v1"
TOKENS_URL = "https://api.dexscreener.com/latest/dex/tokens/{}"

SOCIAL_TYPES = {"twitter", "telegram", "website"}


def fetch_latest_profiles():
    """30 token terbaru berprofil. Hanya Solana, beserta sinyal sosialnya."""
    d = get_json(PROFILES_URL)
    out = []
    for t in d:
        if t.get("chainId") != "solana":
            continue
        links = [l.get("type") for l in (t.get("links") or []) if l.get("type")]
        out.append({
            "mint": t["tokenAddress"],
            "social": any(x in SOCIAL_TYPES for x in links),
            "has_desc": bool(t.get("description")),
        })
    return out


def fetch_pair_stats(mint):
    """Statistik pair utama sebuah mint. None bila tak ada pair."""
    d = get_json(TOKENS_URL.format(mint))
    pairs = d.get("pairs") or []
    if not pairs:
        return None
    # Pair utama = likuiditas terbesar (None dihitung 0).
    pairs.sort(key=lambda p: (p.get("liquidity") or {}).get("usd") or 0,
               reverse=True)
    p = pairs[0]
    created = p.get("pairCreatedAt")
    import time
    age_h = (time.time() * 1000 - created) / 3600000 if created else None
    return {
        "symbol": p["baseToken"]["symbol"],
        "dex": p.get("dexId"),
        "age_h": age_h,
        "mcap": p.get("marketCap"),
        "vol24": (p.get("volume") or {}).get("h24"),
        "liq": (p.get("liquidity") or {}).get("usd"),
        "chg_h24": (p.get("priceChange") or {}).get("h24"),
        "chg_h1": (p.get("priceChange") or {}).get("h1"),
        "chg_m5": (p.get("priceChange") or {}).get("m5"),
    }


def passes_filter(profile, stats, cfg):
    """True bila kandidat lolos semua syarat. Alasan gagal di kembalikan."""
    if stats is None:
        return False, "tanpa pair"
    if stats["age_h"] is None or stats["age_h"] > cfg["max_age_hours"]:
        return False, f"umur {stats['age_h']}"
    mcap = stats["mcap"] or 0
    if mcap < cfg["min_mcap_usd"] or mcap > cfg["max_mcap_usd"]:
        return False, f"mcap ${mcap:,.0f}"
    if (stats["vol24"] or 0) < cfg["min_vol24_usd"]:
        return False, f"vol24 ${stats['vol24'] or 0:,.0f}"
    allowed = cfg.get("allowed_dexes", ("pumpfun", "pumpswap"))
    if stats["dex"] not in allowed:
        # Jalur eksekusi asal bot ini hanya bisa pump (bonding curve) +
        # pump-amm (PumpSwap); pair Raydium/Meteora/dll gagal saat beli
        # (SHHFT 19:00: pair utama Raydium, buy gagal HTTP 400 2x).
        # Ubah allowed_dexes di config bila jalur eksekusimu mendukung.
        return False, f"dex {stats['dex']} (bukan {','.join(allowed)})"
    if stats["dex"] != "pumpfun":
        if (stats["liq"] or 0) < 5000:
            return False, f"liq ${stats['liq'] or 0:,.0f}"
    chg_h1 = stats.get("chg_h1")
    if chg_h1 is not None and chg_h1 > cfg.get("max_h1_pct", 100):
        # Jangan kejar token yang sudah terbang (beli di pucuk = exit
        # liquidity untuk holder awal). Temuan trading-analyst 25 Nov:
        # Manlet h1 +566% lalu rug -13%/poll; paper bot beli 2 token
        # yang sudah terbang lalu rug dalam <5 menit.
        return False, f"h1 +{chg_h1:.0f}% (sudah terbang)"
    chg_m5 = stats.get("chg_m5")
    if chg_m5 is not None and abs(chg_m5) > cfg.get("max_m5_pct", 10):
        # Jangan kejar token yang bergerak terlalu cepat dalam 5 menit —
        # harganya bergerak 13-57% antara quote dan kirim, buy gagal
        # ExceededSlippage (6004) berulang. Temuan 25 Nov 13:40:
        # 404GIRL m5 -14,6% dan FUCKCANCER m5 -22,3% gagal slippage
        # di semua percobaan; YUMA m5 +2% lolos filter ini (gagal karena
        # alasan lain). m5 None = fail-open (token terlalu baru).
        return False, f"m5 {chg_m5:+.0f}% (terlalu volatil)"
    if not (profile["social"] or profile["has_desc"]):
        return False, "tanpa sosial/deskripsi"
    return True, "lolos"


def scan_new_coins(cfg, limit=10):
    """Satu putaran discovery: kembalikan kandidat lolos + ringkasan cek.

    Pipeline: filter Dexscreener -> ranking (skor rubrik, threshold,
    dedup mint, kuota per-dex; lihat ranking.py) -> audit on-chain
    dalam urutan ranking sampai ``limit`` kandidat lolos audit.
    Anggaran audit (RPC + RugCheck per kandidat) dipakai untuk
    kandidat terbaik dulu, bukan yang datang duluan.
    """
    passed, checked = [], []
    for prof in fetch_latest_profiles():
        stats = fetch_pair_stats(prof["mint"])
        ok, why = passes_filter(prof, stats, cfg)
        if ok:
            passed.append({"mint": prof["mint"], **stats})
        else:
            checked.append((prof["mint"], (stats or {}).get("symbol"),
                            why))
    ranked, summary = rank_candidates(passed, cfg)
    ranked_mints = {c["mint"] for c in ranked}
    seen = set()
    for cand in passed:
        if cand["mint"] in seen:
            checked.append((cand["mint"], cand.get("symbol"),
                            "duplikat mint (digabung)"))
        elif cand["mint"] not in ranked_mints:
            checked.append((cand["mint"], cand.get("symbol"),
                            "di bawah threshold/kuota ranking"))
        seen.add(cand["mint"])
    cands = []
    for cand in ranked:
        if len(cands) >= limit:
            checked.append((cand["mint"], cand.get("symbol"),
                            f"di luar limit audit (skor {cand['score']:.2f})"))
            continue
        ok, why = audit_token(cand["mint"], cand["dex"])
        if ok:
            cands.append(cand)
            checked.append((cand["mint"], cand.get("symbol"),
                            f"lolos (skor {cand['score']:.2f})"))
        else:
            checked.append((cand["mint"], cand.get("symbol"),
                            f"audit: {why}"))
    return cands, checked
