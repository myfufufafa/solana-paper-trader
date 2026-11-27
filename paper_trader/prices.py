"""Harga token Solana live via Dexscreener.

CATATAN 24 Nov 2026: Jupiter Quote API (quote-api.jup.ag) KE-BLOCK dari VM ini
— koneksi ditutup tanpa respons (curl HTTP 000, urllib RemoteDisconnected),
sementara jup.ag sendiri (HTTP 200), Dexscreener (200), dan Solana public RPC
(getHealth ok) semuanya jalan. Jadi harga live diambil dari Dexscreener,
bukan Jupiter. Jalur eksekusi real via Jupiter tetap didokumentasi di README
(butuh jalan dari laptop/VPS Mas, atau instruksi AMM langsung via RPC).
"""
import json
import urllib.request

from paper_trader.http import get_json

DEXSCREENER = "https://api.dexscreener.com/latest/dex/tokens/{}"

# Mint yang dipakai bot (terverifikasi 24 Nov 2026 via Dexscreener search).
SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
BONK_MINT = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"


def token_prices_usd(mints):
    """Harga USD (median pair) untuk banyak mint sekaligus — 1 panggilan API.

    Dexscreener menerima alamat dipisah koma. Kembalikan {mint: harga}
    hanya untuk mint yang punya pair valid.
    """
    mints = [m for m in dict.fromkeys(mints) if m]
    if not mints:
        return {}
    d = get_json(DEXSCREENER.format(",".join(mints)))
    by_mint = {}
    for p in (d.get("pairs") or []):
        base = p.get("baseToken", {}).get("address")
        if p.get("priceUsd") and base in mints:
            by_mint.setdefault(base, []).append(float(p["priceUsd"]))
    out = {}
    for mint, prices in by_mint.items():
        prices.sort()
        mid = len(prices) // 2
        out[mint] = prices[mid] if len(prices) % 2 else (
            prices[mid - 1] + prices[mid]) / 2
    return out


def token_price_usd(mint):
    """Harga USD untuk satu mint (median pair, anti-outlier).

    Dexscreener mengembalikan SEMUA pair yang mengandung mint itu, dan
    priceUsd satu pool bisa nyasar (contoh nyata 24 Nov: pool BONK/AVEN
    Meteora lapor 0,01114 padahal BONK ~0,00000217). Jadi: hanya pair yang
    baseToken-nya = mint, lalu ambil MEDIAN harganya.
    """
    return token_prices_usd([mint]).get(mint)
