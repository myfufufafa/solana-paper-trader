"""State persisten bot (JSON, tulis atomik).

REAL: state-real.json — posisi terbuka, PnL terealisasi hari ini,
riwayat beli (cooldown), dan gate disiplin.
PAPER: state-paper.json — HANYA gate disiplin + riwayat beli.
Posisi/kas paper BOLEH reset tiap restart ($10), tapi gate disiplin
TIDAK BOLEH reset — restart 25 Nov 10:09 WIB menghapus revenge
cooldown dan membuat bot paper beli 2 rug (6LuwyvmT, CRAIGSLIST).
"""
import json
import os
import tempfile


def load_state(path):
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return {"positions": {}, "realized_pnl_usd_today": 0.0,
            "day": "", "bought_at": {}, "cum_profit_sol": 0.0}


def save_state(path, state):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".",
                               prefix=".state-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state, f, indent=2)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
