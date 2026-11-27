"""Strategi v3: TP kecil konsisten + pantau runner + keluar cepat bila rug.

Perintah Mas 24 Nov 18:16 WIB: "Kalo udah untung walupun kecil tp aja.
Sekiranya harga masih memungkinkan naik pantau terus. Kalo udah ada
tanda-tanda rug, tp aja. Profit gpp dikit yang penting konsisten sama
bisa nutup fee."

- TP1 +25% -> jual 50% (kunci profit kecil yang sudah menutup fee).
- Runner (sisa 50%): jual semua bila naik ke +50%, atau turun kembali
  ke +20% (trailing stop — melindungi profit yang sudah dikunci).
- SL -15% -> jual semua (dulu -30%, sekarang lebih disiplin).
- Sinyal rug -> jual semua SEGERA: harga anjlok >10% dalam satu poll
  (60 detik), atau likuiditas pair turun >40% dari saat beli (LP ditarik).
- Timeout 24 jam -> jual semua.

Catatan fee (24 Nov, dari trade real pertama): bolak-balik $1 menelan
~$0,08-0,23 (sewa akun token + fee PumpPortal 0,5% + priority fee +
slippage). TP di bawah +25% TIDAK menutup fee — karena itu TP1 di +25%,
bukan +5/+10%. Bila Mas mau TP lebih kecil, ukuran trade harus naik
($3-5) supaya fee-nya relatif mengecil.
"""

import time


class NewCoinStrategy:
    def __init__(self, cfg):
        self.trade_usd = cfg["trade_usd"]
        self.max_positions = cfg["max_positions"]
        self.tp1 = cfg.get("tp1_pct", cfg.get("tp_pct", 0.25))
        self.tp2 = cfg.get("tp2_pct", 0.50)
        self.trail = cfg.get("trail_pct", 0.20)
        self.sl = cfg.get("sl_pct", 0.15)
        self.timeout_s = cfg["timeout_hours"] * 3600
        self.cooldown_s = cfg["cooldown_hours"] * 3600
        self.rug_drop = cfg.get("rug_drop_pct", 0.10)
        self.liq_drop = cfg.get("liq_drop_pct", 0.40)
        self.bought_at = {}   # mint -> timestamp beli terakhir
        self.last_prices = {}  # mint -> harga poll sebelumnya (deteksi crash)
        # Gate disiplin (skill pre-trade-discipline-gate):
        # 2 rugi beruntun -> cooldown 24 jam tanpa entry baru;
        # 3 trade rugi dalam sehari -> stop entry hari itu.
        gates = cfg.get("gates", {})
        self.revenge_losses = gates.get("revenge_losses", 2)
        self.revenge_cooldown_s = gates.get("revenge_cooldown_hours", 24) * 3600
        self.max_losses_day = gates.get("max_losses_per_day", 3)
        self.consec_losses = 0
        self.losses_today = 0
        self.loss_day = ""
        self.cooldown_until = 0.0

    def entry_allowed(self, now):
        """Boleh buka posisi baru? (zona, alasan)."""
        if now < self.cooldown_until:
            return False, ("revenge cooldown sampai "
                           f"{time.strftime('%H:%M', time.localtime(self.cooldown_until))}")
        today = time.strftime("%Y-%m-%d", time.localtime(now))
        if self.loss_day != today:
            self.losses_today = 0
            self.loss_day = today
        if self.losses_today >= self.max_losses_day:
            return False, f"rugi {self.losses_today}x hari ini"
        return True, "ok"

    def note_close(self, pnl_usd, now):
        """Catat hasil satu trade yang ditutup (untuk gate revenge/harian)."""
        today = time.strftime("%Y-%m-%d", time.localtime(now))
        if self.loss_day != today:
            self.losses_today = 0
            self.loss_day = today
        if pnl_usd < 0:
            self.consec_losses += 1
            self.losses_today += 1
            if self.consec_losses >= self.revenge_losses:
                self.cooldown_until = now + self.revenge_cooldown_s
        elif pnl_usd > 0:
            self.consec_losses = 0

    def decide_exits(self, wallet, prices, now, liq=None):
        """Kembalikan [(mint, alasan, fraksi)] — fraksi 0.5 = jual separuh,
        1.0 = jual semua."""
        sells = []
        liq = liq or {}
        for mint, pos in list(wallet.positions.items()):
            price = prices.get(mint)
            if not price:
                continue
            change = price / pos["entry"] - 1
            age = now - pos["opened_at"]
            # Kecepatan jatuh dalam satu poll (60 dtk) — sinyal dump/rug.
            prev = self.last_prices.get(mint)
            velocity = price / prev - 1 if prev else 0.0
            self.last_prices[mint] = price
            # Likuiditas pair anjlok = LP ditarik = sinyal rug.
            liq_now = liq.get(mint)
            liq_buy = pos.get("liq_at_buy")
            liq_crash = (liq_now is not None and liq_buy
                         and liq_now < liq_buy * (1 - self.liq_drop))
            tp1_done = pos.get("tp1_done", False)
            if liq_crash:
                sells.append((mint,
                              f"RUG liq -{(1 - liq_now / liq_buy) * 100:.0f}%",
                              1.0))
            elif velocity <= -self.rug_drop + 1e-9:
                sells.append((mint,
                              f"RUG crash {velocity * 100:.0f}%/poll", 1.0))
            elif not tp1_done:
                if change >= self.tp1 - 1e-9:
                    sells.append((mint, f"TP1 +{change * 100:.0f}%", 0.5))
                elif change <= -self.sl + 1e-9:
                    sells.append((mint, f"SL {change * 100:.0f}%", 1.0))
                elif age >= self.timeout_s:
                    sells.append((mint, f"timeout {age / 3600:.1f} jam", 1.0))
            else:
                if change >= self.tp2 - 1e-9:
                    sells.append((mint, f"TP2 +{change * 100:.0f}%", 1.0))
                elif change <= self.trail + 1e-9:
                    sells.append((mint, f"trailing +{change * 100:.0f}%", 1.0))
                elif change <= -self.sl + 1e-9:
                    sells.append((mint, f"SL {change * 100:.0f}%", 1.0))
                elif age >= self.timeout_s:
                    sells.append((mint, f"timeout {age / 3600:.1f} jam", 1.0))
        return sells

    def slots_free(self, wallet):
        return self.max_positions - len(wallet.positions)

    def pick(self, wallet, candidates, now):
        """Pilih 1 kandidat untuk dibeli: belum dipegang, belum cooldown,
        kas cukup, dan masih ada slot. Kembalikan mint atau None."""
        if self.slots_free(wallet) <= 0:
            return None
        if wallet.cash < self.trade_usd:
            return None
        for c in candidates:
            mint = c["mint"]
            if mint in wallet.positions:
                continue
            last = self.bought_at.get(mint)
            if last is not None and now - last < self.cooldown_s:
                continue
            return mint
        return None

    def note_buy(self, mint, now):
        self.bought_at[mint] = now
