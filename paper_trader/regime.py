"""Cek rezim SOL ringan (skill crypto-regime-analyzer, versi ringan).

Skor penuh 6 komponen butuh histori CoinGecko 220 hari — tidak ada di bot.
Yang dipakai: perubahan harga SOL 24 jam dari Dexscreener sebagai proksi
tren pasar (SOL adalah mata uang quote semua trade bot; SOL jatuh keras
menyeret semua memecoin).

- h24 < -8%  -> RISK_OFF: jangan buka posisi baru (kelola yang ada saja)
- -8%..-4%   -> NEUTRAL: boleh entry, tetap disiplin
- > -4%      -> OK: boleh entry

Ini gate, bukan sinyal: rezim tidak pernah menyuruh beli, hanya bisa
melarang entry baru.
"""
from paper_trader.discovery import fetch_pair_stats
from paper_trader.prices import SOL_MINT


def regime_from_change(h24_pct):
    """Keputusan murni dari perubahan 24 jam. (zona, alasan)."""
    if h24_pct is None:
        return "UNKNOWN", "data SOL tidak didapat"
    if h24_pct <= -8.0:
        return "RISK_OFF", f"SOL {h24_pct:+.1f}%/24j"
    if h24_pct <= -4.0:
        return "NEUTRAL", f"SOL {h24_pct:+.1f}%/24j"
    return "OK", f"SOL {h24_pct:+.1f}%/24j"


def regime_check():
    """Cek rezim saat ini. (zona, alasan)."""
    try:
        stats = fetch_pair_stats(SOL_MINT)
        h24 = (stats or {}).get("chg_h24")
        return regime_from_change(h24)
    except Exception as e:  # noqa: BLE001 - data gagal, jangan blokir buta
        return "UNKNOWN", f"cek rezim gagal: {e}"
