"""Audit keamanan token on-chain sebelum beli (skill meme-coin-audit).

Hard kill (tolak beli):
- freezeAuthority aktif -> honeypot mungkin (holder bisa dibekukan).
- Token-2022 dengan extension berbahaya (transfer hook, permanent
  delegate, transfer fee, non-transferable, default frozen) -> honeypot/
  pencurian/fee. Token-2022 dengan extension metadata saja LOLOS —
  koin pump.fun baru (mis. SUPER) memang memakai Token-2022.
- mintAuthority aktif pada token BUKAN pump.fun -> mint tak terbatas.
  (Pump.fun: mint authority dipegang bonding curve / null, supply tetap.)

Batas jujur: konsentrasi top holder dicek dua jalur gratis (tanpa API key):
(1) RPC getTokenLargestAccounts — holder terbesar (bonding curve / AMM
pool) dikecualikan, top-10 berikutnya >35% supply = kill. Jalur ini
sering di-429 oleh RPC publik (24 Nov: mainnet-beta, publicnode, ankr
semua membatasi method ini) — bila gagal, cek di-skip dan jalur (2)
yang bicara. (2) RugCheck (api.rugcheck.xyz, gratis, tanpa key):
kreator yang "pernah rug token sebelumnya" = kill; top-10 holder
dicatat di alasan lolos untuk observasi. Heuristik ini tidak sempurna
(sniper awal bisa besar), tapi menangkap pola klasik dev/insider yang
pegang puluhan persen di beberapa wallet.

Fail-open yang disengaja: bila RPC/RugCheck gagal (jaringan/proxy),
audit dilewati dengan peringatan dan pembelian tetap jalan — filter
Dexscreener + ukuran $1 + SL yang membatasi kerugiannya. Akun mint
TIDAK ditemukan atau authority bermasalah = kill (fail-closed). Cek
holder/RugCheck yang gagal hanya men-skip cek itu, bukan seluruh audit.
"""
import json
import subprocess

RPC_URL = "https://api.mainnet-beta.solana.com"
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
# Program Token-2022 ASLI (terverifikasi on-chain 24 Nov 2026: executable).
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
# Extension Token-2022 yang = vektor rug (skill meme-coin-audit).
DANGEROUS_EXTENSIONS = {"transferHook", "permanentDelegate",
                        "transferFeeConfig", "nonTransferable",
                        "defaultAccountState"}


def rpc_post(method, params, tries=2):
    """POST JSON-RPC via curl (stdlib saja, jalan di system python juga)."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                       "params": params})
    last = None
    for _ in range(tries):
        try:
            out = subprocess.run(
                ["curl", "-s", "--max-time", "20", RPC_URL,
                 "-H", "Content-Type: application/json", "-d", body],
                capture_output=True, timeout=30)
            if out.returncode == 0 and out.stdout:
                d = json.loads(out.stdout)
                if d.get("error"):
                    raise RuntimeError(str(d["error"]))
                return d["result"]
        except Exception as e:  # noqa: BLE001 - coba lagi
            last = e
    raise RuntimeError(f"RPC {method} gagal: {last}")


def fetch_mint_info(mint):
    """Info mint ter-parse. None bila akun tidak ada."""
    res = rpc_post("getAccountInfo",
                   [mint, {"encoding": "jsonParsed"}])
    val = res.get("value")
    if not val:
        return None
    data = val.get("data", {})
    parsed = data.get("parsed", {}) if isinstance(data, dict) else {}
    info = parsed.get("info", {}) if isinstance(parsed, dict) else {}
    return {
        "owner": val.get("owner"),
        "mint_authority": info.get("mintAuthority"),
        "freeze_authority": info.get("freezeAuthority"),
        "supply": int(info.get("supply") or 0),
        "decimals": info.get("decimals"),
        "extensions": [e.get("extension")
                       for e in (info.get("extensions") or [])],
    }


def fetch_top_holders(mint):
    """Top 20 holder (alamat, uiAmount). RPC gratis, tanpa API key."""
    res = rpc_post("getTokenLargestAccounts", [mint])
    out = []
    for a in res.get("value") or []:
        amt = a.get("amount") or {}
        out.append((a.get("address"), float(amt.get("uiAmount") or 0)))
    return out


def top_holders_pct(holders, supply_ui):
    """% supply dipegang top-10 DI LUAR holder terbesar (curve/pool).

    Holder terbesar pada koin pump.fun hampir selalu bonding curve (atau
    pool AMM sesudah lulus) — itu normal, bukan sinyal rug. Yang diukur:
    9 holder terbesar berikutnya. None bila data tidak ada (cek di-skip).
    """
    if not holders or not supply_ui or supply_ui <= 0:
        return None
    amounts = sorted((amt for _, amt in holders), reverse=True)
    return sum(amounts[1:10]) / supply_ui * 100


RUGCHECK_URL = "https://api.rugcheck.xyz/v1/tokens/{mint}/report"
CREATOR_RUGGED_RISK = "Creator history of rugged tokens"


def fetch_rugcheck(mint):
    """Laporan RugCheck gratis (tanpa key). None bila gagal/tidak ada."""
    try:
        out = subprocess.run(
            ["curl", "-s", "--max-time", "15",
             RUGCHECK_URL.format(mint=mint)],
            capture_output=True, timeout=20)
        if out.returncode != 0 or not out.stdout:
            return None
        return parse_rugcheck_report(json.loads(out.stdout))
    except Exception:  # noqa: BLE001 - RugCheck gagal, cek di-skip
        return None


def parse_rugcheck_report(d):
    """Ekstrak sinyal dari laporan RugCheck (murni, tanpa jaringan)."""
    if not isinstance(d, dict) or d.get("error"):
        return None
    th = d.get("topHolders") or []
    risks = [r.get("name") for r in d.get("risks") or []]
    return {"top10_pct": sum(h.get("pct", 0) for h in th[:10]),
            "largest_pct": th[0].get("pct", 0) if th else 0,
            "creator_rugged": CREATOR_RUGGED_RISK in risks,
            "risks": risks}


def audit_decision(info, dex, holders_pct=None, creator_rugged=False):
    """Keputusan murni dari info mint. (ok, alasan).

    Koreksi 24 Nov (bukti on-chain): koin pump.fun BARU memakai Token-2022
    dengan extension metadata saja (SUPER: metadataPointer + tokenMetadata,
    authority null semua) — jadi Token-2022 TIDAK otomatis ditolak; yang
    ditolak adalah extension berbahayanya. Supply pump.fun baru juga tidak
    persis 1B (SUPER: 995,75B) — cek supply persis dihapus; yang penting
    mint authority null (supply tidak bisa bertambah).
    """
    if info is None:
        return False, "mint tidak ditemukan on-chain"
    if info["owner"] not in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
        return False, f"program token tak dikenal {str(info['owner'])[:8]}"
    if info["owner"] == TOKEN_2022_PROGRAM:
        bad = DANGEROUS_EXTENSIONS & set(info.get("extensions") or [])
        if bad:
            return False, f"extension berbahaya: {','.join(sorted(bad))}"
    if info["freeze_authority"]:
        return False, "freeze authority aktif (honeypot?)"
    if creator_rugged:
        return False, "kreator pernah rug token sebelumnya (RugCheck)"
    if holders_pct is not None and holders_pct > 35:
        return False, f"top holder terkonsentrasi {holders_pct:.0f}%"
    if dex == "pumpfun":
        if info["decimals"] != 6:
            return False, f"desimal {info['decimals']} (bukan 6)"
        return True, "lolos"
    if info["mint_authority"]:
        return False, "mint authority aktif (mint tak terbatas)"
    return True, "lolos"


def audit_token(mint, dex):
    """Audit lengkap. (ok, alasan). RPC gagal -> lolos dengan peringatan
    (lihat docstring modul soal alasan fail-open ini)."""
    try:
        info = fetch_mint_info(mint)
    except Exception as e:  # noqa: BLE001 - RPC gagal, lewati audit
        return True, f"audit dilewati (RPC gagal: {e})"
    holders_pct = None
    if info is not None:
        try:
            supply_ui = info["supply"] / (10 ** (info["decimals"] or 0))
            holders_pct = top_holders_pct(fetch_top_holders(mint),
                                          supply_ui)
        except Exception:  # noqa: BLE001 - cek holder gagal, skip saja
            holders_pct = None
    rc = fetch_rugcheck(mint)
    creator_rugged = bool(rc and rc["creator_rugged"])
    ok, why = audit_decision(info, dex, holders_pct, creator_rugged)
    if ok:
        bits = []
        if holders_pct is not None:
            bits.append(f"top holder {holders_pct:.0f}%")
        if rc is not None:
            bits.append(f"rugcheck top10 {rc['top10_pct']:.0f}%")
        if bits:
            why = "lolos (" + ", ".join(bits) + ")"
    return ok, why
