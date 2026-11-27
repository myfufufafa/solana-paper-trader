"""Jurnal trade CSV (skill backtest-expert: paper-forward test).

Setiap beli/jual dicatat apa adanya — bahan review setelah 30 trade
(minimum sampel backtest-expert). Jangan klaim strategi "tervalidasi"
sebelum 30 trade terkumpul.
"""
import csv
import os

HEADER = ["ts", "mode", "side", "mint", "symbol", "qty", "price_usd",
          "sol", "pnl_usd", "why"]


def log_trade(path, row):
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(HEADER)
        w.writerow([row.get(k, "") for k in HEADER])
