"""GET JSON dengan retry.

Kenapa pakai curl, bukan urllib: urllib Python gagal membaca respons
chunked yang agak besar lewat egress proxy VM ini (IncompleteRead 0 bytes —
terbukti 24 Nov di /token-profiles/latest/v1, sementara curl 3/3 sukses
HTTP 200). Respons kecil (mis. harga 1 token) lewat urllib masih jalan,
jadi urllib dipakai sebagai fallback terakhir.
"""
import json
import subprocess
import time
import urllib.request


def get_json(url, tries=3):
    last = None
    for i in range(tries):
        try:
            out = subprocess.run(
                ["curl", "-s", "--max-time", "20", url],
                capture_output=True, timeout=30)
            if out.returncode == 0 and out.stdout:
                return json.loads(out.stdout)
            last = RuntimeError(f"curl rc={out.returncode} tanpa isi")
        except Exception as e:  # noqa: BLE001 - coba lagi
            last = e
        time.sleep(2 * (i + 1))
    # Fallback terakhir: urllib (berfungsi untuk respons kecil).
    req = urllib.request.Request(url, headers={"User-Agent": "solana-paper-trader/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)
