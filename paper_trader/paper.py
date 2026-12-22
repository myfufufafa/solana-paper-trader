"""Dompet paper: kas USD + posisi token. Fill di harga live + slippage.

Paper bukan gratis tanpa biaya: tiap fill dikenai slippage 0,3% dan biaya
jaringan Solana ~$0,0004 per transaksi, supaya hasil paper tidak terlihat
lebih bagus dari kenyataan.
"""

SLIPPAGE = 0.003       # 0,3% selip tiap fill
NET_FEE_USD = 0.0004  # biaya jaringan Solana per transaksi


class PaperWallet:
    def __init__(self, starting_usd):
        self.cash = starting_usd
        self.positions = {}  # mint -> {"qty", "entry", "cost_usd", "opened_at"}
        self.trades = []     # (side, mint, qty, fill_price, pnl_usd)

    def buy(self, mint, usd, price, now):
        fill = price * (1 + SLIPPAGE)
        qty = usd / fill
        cost = usd + NET_FEE_USD
        if cost > self.cash:
            raise ValueError(f"Kas tidak cukup: butuh ${cost:.2f}, ada ${self.cash:.2f}")
        self.cash -= cost
        self.positions[mint] = {"qty": qty, "entry": fill,
                                "cost_usd": usd, "opened_at": now,
                                "realized_pnl_usd": 0.0}
        self.trades.append(("BUY", mint, qty, fill, 0.0))
        return fill, qty

    def sell(self, mint, price, now, fraction=1.0):
        """Jual sebagian (fraction 0.5) atau semua (1.0) posisi."""
        pos = self.positions[mint]
        fill = price * (1 - SLIPPAGE)
        qty = pos["qty"] * fraction
        proceeds = qty * fill - NET_FEE_USD
        cost_part = pos["cost_usd"] * fraction
        pnl = round(proceeds - cost_part, 4)
        # Net PnL of the whole position so far (TP1 + runner): the
        # discipline gates judge closed positions, not sell events.
        pos["realized_pnl_usd"] = round(
            pos.get("realized_pnl_usd", 0.0) + pnl, 4)
        self.cash += proceeds
        if fraction >= 1.0:
            self.positions.pop(mint)
        else:
            pos["qty"] -= qty
            pos["cost_usd"] -= cost_part
            pos["tp1_done"] = True
        self.trades.append(("SELL", mint, qty, fill, pnl))
        return pnl, fill

    def value(self, prices):
        """Total equity USD: kas + nilai posisi di harga live."""
        total = self.cash
        for mint, pos in self.positions.items():
            if mint in prices and prices[mint]:
                total += pos["qty"] * prices[mint]
        return round(total, 2)
