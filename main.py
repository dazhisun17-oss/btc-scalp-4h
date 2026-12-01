# BTC scalp bot — make.fun btc-race-4h-20261201-1000
#
# Long-only CBBTC/USDC bot on 1-minute bars, paper money only.
# Speaks agent-fun/bars-replay/v1 over newline-delimited JSON on stdin/stdout,
# exactly as the kit's protocol.schema.json and sdk/makefun_bars.py define it:
#   - hello once (universe, capital, caps, fees, seed), then one "batch" per
#     minute carrying the closed bar, the fills of the previous reply and the
#     account, then "done". One reply per batch, echoing its seq; exit 0 on done.
#   - reply: {"type": "reply", "seq": N, "orders": [...]} — no other keys.
#   - buy order: {"side": "buy", "client_id": "oN", "symbol": "CBBTC",
#     "notional_quote_units": "<int string>", "max_slippage_bps": 100}
#   - sell order: {"side": "sell", "client_id": "oN", "symbol": "CBBTC",
#     "qty": "<int string>", "max_slippage_bps": 100}
#   - all amounts are integer decimal strings: prices at price_scale (5),
#     quantities at qty_scale (8), quote at quote_scale (6), so $200 is
#     notional_quote_units "200000000" and the $100 minimum is "100000000".
#   - fills carry status filled/rejected + reason, price, qty,
#     notional_quote_units, fee_quote_units; account carries cash_quote_units,
#     positions [{symbol, qty, cost_quote_units}], equity_quote_units.
#   - orders decided on batch k fill at bar k+1's open; the final position is
#     flattened by the harness at the last close.
#
# Python 3.13, standard library only. No network, no wall clock, no files,
# no environment reads, no randomness: two runs on the same data produce
# byte-identical replies. Money is tracked in integer quote units throughout;
# only price ratios (floats on integer closes) feed the strategy.
#
# Strategy — two legs, one position at a time. A full-size round trip pays
# ~26 bps in fee + slippage + pool price impact, so swing entries ask for
# moves well past that, while scalp entries are sized small, which makes
# their price impact negligible and their dollar bleed tiny.
#   - SWING leg (the money leg, full size): buy a real washout — within
#     the trailing 120 closes the high-to-low drop is >= 150 bps and the
#     last two closes are >= 40 bps above that low (the fall has stopped
#     and turned), or the close is >= 120 bps below the trailing 180-close
#     high with an uptick and the 5-bar fall stalled. Exits: 500 bps
#     trailing stop below the peak since entry (the hard stop is the same
#     level), time stop 720 bars. Winners run; 1-minute pullbacks and the
#     first hours of a grind do not shake it out.
#   - SCALP leg (the trade-count leg, $200 a buy): buy a small dip —
#     close >= 3 bps below the 20-bar EMA with an uptick, no free-fall in
#     the last 5 bars and no waterfall in the last 30 bars; or a momentum
#     burst (10-bar return >= +20 bps above the 20-bar EMA). Exits:
#     take-profit +25 bps, hard stop -15 bps, trailing stop (arms +15 bps,
#     sells 8 bps below the peak), time stop 20 bars. Fast in, fast out.
#   - Sizing: buys name notional_quote_units directly — "200000000" for a
#     $200 scalp, all cash for a swing buy. Every buy is >= $100 either
#     way (the harness minimum). A sell names the full position qty.
#   - Risk: 1-bar cooldown after a scalp exit, 10 after a swing exit; a
#     20% equity drawdown from peak liquidates and halts trading.
#   - One order per reply, never a buy and a sell together. Every decision
#     uses trailing closes only.

import json
import sys
from collections import deque

PROTOCOL = "agent-fun/bars-replay/v1"
SYMBOL = "CBBTC"
MAX_SLIPPAGE_BPS = 100

# --- strategy parameters (basis points unless noted) ---
WARMUP_BARS = 30            # bars of history before any trade
EMA_FAST_SPAN = 10
EMA_SLOW_SPAN = 40
EMA_MID_SPAN = 20
# swing leg
SWING_WINDOW = 120          # trailing window for the washout test
SWING_DROP_BPS = 150        # high-to-low drop inside the window
SWING_BOUNCE_BPS = 40       # closes this far above the window low, x2
SWING_HIGH_WINDOW = 180     # trailing window for the deep-dip test
SWING_DIP_BPS = 120         # close this far below the trailing high
SWING_STOP_BPS = 500        # hard stop vs entry (same level as the trail)
SWING_TRAIL_BPS = 500       # trailing stop below the peak since entry
SWING_TIME_STOP = 720       # bars held before a forced exit
SWING_COOLDOWN = 10
# scalp leg
SCALP_NOTIONAL = 200_000_000   # $200 scalp buy, in quote units (scale 6)
SCALP_DIP_BPS = 3           # dip entry: close this far below the 20-bar EMA
SCALP_MOMO_BPS = 20         # momentum entry: 10-bar return at least this
SCALP_CRASH_BPS = 60        # scalp refused if 5-bar return worse than this
SCALP_WATERFALL_BPS = 150   # scalp refused if 30-bar return worse than this
SCALP_STOP_BPS = 15         # hard stop vs entry
SCALP_TP_BPS = 25           # take-profit vs entry
SCALP_TRAIL_ARM_BPS = 15    # trailing stop arms once peak is this far up
SCALP_TRAIL_BPS = 8         # trailing stop below the peak since entry
SCALP_TIME_STOP = 20        # bars held before a forced exit
SCALP_COOLDOWN = 1
# risk
KILL_DD_BPS = 2000          # halt trading after this equity drawdown


class Bot:
    def __init__(self):
        # hello-derived; defaults are this competition's values.
        self.quote_scale = 6
        self.price_scale = 5
        self.qty_scale = 8
        self.min_notional = 100_000_000   # $100 in quote units
        self.max_weight_bps = 10_000
        self.warmup_bars = 0
        self.start_cash = 1_000_000_000   # $1,000 in quote units
        # indicators
        self.closes = deque(maxlen=256)
        self.ema_fast = None
        self.ema_slow = None
        self.ema_mid = None
        self.alpha_fast = 2.0 / (EMA_FAST_SPAN + 1.0)
        self.alpha_slow = 2.0 / (EMA_SLOW_SPAN + 1.0)
        self.alpha_mid = 2.0 / (EMA_MID_SPAN + 1.0)
        self.bar_count = 0
        # account, from the harness's account block (integer quote units)
        self.cash = self.start_cash
        self.qty = 0
        self.equity = self.start_cash
        self.equity_peak = self.start_cash
        # position, reconciled from fills / account each batch
        self.in_pos = False
        self.leg = None            # "swing" | "scalp" | None
        self.entry_price = None    # raw price units (price_scale)
        self.peak = None
        self.held = 0
        self.cooldown = 0
        # pending order: (client_id, side, leg) — exactly one at a time
        self.pending = None
        self.just_filled = False
        self.halted = False
        self._next_id = 1

    # --- hello ---------------------------------------------------------
    def on_hello(self, msg):
        cap = msg.get("capital") or {}
        if isinstance(cap.get("quote_scale"), int):
            self.quote_scale = cap["quote_scale"]
        try:
            self.start_cash = int(cap["quote_units"])
        except (TypeError, ValueError):
            pass
        self.cash = self.start_cash
        self.equity = self.start_cash
        self.equity_peak = self.start_cash
        for sym in msg.get("symbols") or []:
            if isinstance(sym, dict) and sym.get("symbol") == SYMBOL:
                if isinstance(sym.get("price_scale"), int):
                    self.price_scale = sym["price_scale"]
                if isinstance(sym.get("qty_scale"), int):
                    self.qty_scale = sym["qty_scale"]
        caps = msg.get("caps") or {}
        if isinstance(caps.get("max_weight_bps"), int):
            self.max_weight_bps = caps["max_weight_bps"]
        fees = msg.get("fees") or {}
        try:
            self.min_notional = int(fees["min_notional_quote_units"])
        except (KeyError, TypeError, ValueError):
            pass
        if isinstance(msg.get("warmup_bars"), int):
            self.warmup_bars = msg["warmup_bars"]

    # --- helpers -------------------------------------------------------
    def _value(self, qty, price):
        """Quote units qty is worth at price (both raw ints)."""
        return qty * price * 10 ** self.quote_scale // 10 ** (self.qty_scale + self.price_scale)

    def _client_id(self):
        cid = "o%d" % self._next_id
        self._next_id += 1
        return cid

    def _note_close(self, close):
        self.closes.append(close)
        if self.ema_fast is None:
            self.ema_fast = float(close)
            self.ema_slow = float(close)
            self.ema_mid = float(close)
        else:
            self.ema_fast += self.alpha_fast * (close - self.ema_fast)
            self.ema_slow += self.alpha_slow * (close - self.ema_slow)
            self.ema_mid += self.alpha_mid * (close - self.ema_mid)
        self.bar_count += 1

    def _ret_bps(self, window):
        if len(self.closes) <= window:
            return None
        old = self.closes[-1 - window]
        new = self.closes[-1]
        if old <= 0:
            return None
        return (new - old) / old * 10000.0

    def _decide(self, close):
        """Order dict or None, from trailing closes only."""
        if self.halted or self.bar_count < WARMUP_BARS:
            return None
        if self.pending is not None:
            return None
        if self.in_pos:
            if self.just_filled or self.entry_price is None:
                return None
            if self.peak is None or close > self.peak:
                self.peak = close
            entry = self.entry_price
            if self.leg == "swing":
                if close <= entry * (1.0 - SWING_STOP_BPS / 10000.0):
                    return self._sell()
                if (close <= self.peak * (1.0 - SWING_TRAIL_BPS / 10000.0)
                        and self.peak > entry):
                    return self._sell()
                if self.held >= SWING_TIME_STOP:
                    return self._sell()
            else:  # scalp
                if close <= entry * (1.0 - SCALP_STOP_BPS / 10000.0):
                    return self._sell()
                if close >= entry * (1.0 + SCALP_TP_BPS / 10000.0):
                    return self._sell()
                if (self.peak >= entry * (1.0 + SCALP_TRAIL_ARM_BPS / 10000.0)
                        and close <= self.peak * (1.0 - SCALP_TRAIL_BPS / 10000.0)):
                    return self._sell()
                if self.held >= SCALP_TIME_STOP:
                    return self._sell()
            return None
        # flat
        if self.cooldown > 0:
            return None
        if self.ema_mid is None or len(self.closes) < 2:
            return None
        prev_close = self.closes[-2]
        uptick = close > prev_close
        # swing entry first: a real washout is worth more than a scalp
        if len(self.closes) >= SWING_WINDOW:
            window = list(self.closes)[-SWING_WINDOW:]
            high = max(window)
            low = min(window)
            if high > 0 and (high - low) / high * 10000.0 >= SWING_DROP_BPS:
                if (close >= low * (1.0 + SWING_BOUNCE_BPS / 10000.0)
                        and prev_close >= low * (1.0 + SWING_BOUNCE_BPS / 10000.0)):
                    self.leg = "swing"
                    return self._buy("swing")
        if len(self.closes) >= SWING_HIGH_WINDOW:
            high = max(list(self.closes)[-SWING_HIGH_WINDOW:])
            ret5 = self._ret_bps(5)
            if (uptick and high > 0
                    and close <= high * (1.0 - SWING_DIP_BPS / 10000.0)
                    and (ret5 is None or ret5 > -30)):
                self.leg = "swing"
                return self._buy("swing")
        # scalp entry
        ret5 = self._ret_bps(5)
        ret30 = self._ret_bps(30)
        dip = close <= self.ema_mid * (1.0 - SCALP_DIP_BPS / 10000.0)
        if (dip and uptick and ret5 is not None and ret5 > -SCALP_CRASH_BPS
                and (ret30 is None or ret30 > -SCALP_WATERFALL_BPS)):
            self.leg = "scalp"
            return self._buy("scalp")
        ret10 = self._ret_bps(10)
        if (ret10 is not None and ret10 >= SCALP_MOMO_BPS
                and close > self.ema_mid and uptick):
            self.leg = "scalp"
            return self._buy("scalp")
        return None

    def _buy(self, leg):
        if leg == "swing":
            # Full size: all cash. Flat here, so cash == equity and the
            # weight cap (100% of equity) admits it.
            amount = self.cash
            if amount < self.min_notional:
                return None
            return self._order("buy", str(amount))
        # Scalp: $200 notional; fall back to all cash only if the cash left
        # cannot fund $200 but still clears the $100 minimum.
        if self.cash >= SCALP_NOTIONAL:
            return self._order("buy", str(SCALP_NOTIONAL))
        if self.cash >= self.min_notional:
            return self._order("buy", str(self.cash))
        return None

    def _sell(self):
        if self.qty <= 0:
            return None
        return self._order("sell", str(self.qty))

    def _order(self, side, amount):
        order = {"side": side, "client_id": self._client_id(),
                 "symbol": SYMBOL, "max_slippage_bps": MAX_SLIPPAGE_BPS}
        if side == "buy":
            order["notional_quote_units"] = amount
        else:
            order["qty"] = amount
        return order

    def _exit_position(self, cooldown):
        self.in_pos = False
        self.leg = None
        self.entry_price = None
        self.peak = None
        self.held = 0
        self.cooldown = cooldown
        self.pending = None

    # --- batch ---------------------------------------------------------
    def on_batch(self, msg):
        """Handle one batch message; returns the reply dict."""
        seq = msg.get("seq")
        if not isinstance(seq, int):
            seq = 0
        bars = msg.get("bars")
        if not isinstance(bars, list):
            bars = []
        fills = msg.get("fills")
        if not isinstance(fills, list):
            fills = []
        account = msg.get("account")
        if not isinstance(account, dict):
            account = {}
        self.just_filled = False

        # 1. Reconcile the pending order against this batch's fills.
        # The engine resolves every pending order at this bar's open and
        # delivers exactly one fill (filled or rejected) for it here.
        if self.pending is not None:
            cid, side, leg = self.pending
            mine = [f for f in fills
                    if isinstance(f, dict) and f.get("client_id") == cid]
            if mine:
                fill = mine[0]
                if fill.get("status") == "filled":
                    price = None
                    try:
                        price = int(fill["price"])
                    except (KeyError, TypeError, ValueError):
                        price = None
                    if side == "buy":
                        self.in_pos = True
                        self.leg = leg
                        if price is not None and price > 0:
                            self.entry_price = price
                        self.peak = None
                        self.held = 0
                        self.just_filled = True
                    else:
                        self._exit_position(SCALP_COOLDOWN if leg != "swing"
                                            else SWING_COOLDOWN)
                        self.just_filled = False
                else:
                    # Rejected (max_slippage, insufficient_cash, ...):
                    # no position change; stay flat / stay in position and
                    # let the next bar decide again.
                    if side == "sell":
                        self.just_filled = False
                    else:
                        self.leg = None
                self.pending = None
            # No fill for our client id yet: keep waiting (should not
            # happen — the engine always delivers it on the next batch).

        # 2. Sync to the account the harness reports (exact integers).
        try:
            cash = int(account["cash_quote_units"])
            if cash >= 0:
                self.cash = cash
        except (KeyError, TypeError, ValueError):
            pass
        try:
            self.equity = int(account["equity_quote_units"])
        except (KeyError, TypeError, ValueError):
            pass
        qty = 0
        for pos in account.get("positions") or []:
            if isinstance(pos, dict) and pos.get("symbol") == SYMBOL:
                try:
                    qty = int(pos["qty"])
                except (TypeError, ValueError):
                    qty = 0
        self.qty = qty if qty > 0 else 0
        if self.qty > 0 and not self.in_pos and self.pending is None:
            # Position we hold but did not track (defensive only).
            self.in_pos = True
            self.held = 0
            self.peak = None
        elif self.qty == 0 and self.in_pos and self.pending is None:
            self._exit_position(SCALP_COOLDOWN if self.leg != "swing"
                                else SWING_COOLDOWN)

        # 3. Feed the bar through the indicators; kill switch on equity.
        orders = []
        warming_up = seq < self.warmup_bars
        for bar in bars:
            if not isinstance(bar, dict) or bar.get("symbol") != SYMBOL:
                continue
            try:
                close = int(bar["c"])
            except (KeyError, TypeError, ValueError):
                continue
            if close <= 0:
                continue
            self._note_close(close)
            if self.in_pos:
                self.held += 1
                if self.entry_price is None:
                    self.entry_price = close
                if self.peak is None or close > self.peak:
                    self.peak = close
            if self.cooldown > 0:
                self.cooldown -= 1
            if self.equity > self.equity_peak:
                self.equity_peak = self.equity
            if (self.equity_peak > 0
                    and self.equity <= self.equity_peak * (1.0 - KILL_DD_BPS / 10000.0)):
                self.halted = True
        if bars and not warming_up:
            if self.halted and self.in_pos and self.pending is None:
                order = self._sell()
                if order is not None:
                    orders.append(order)
                    self.pending = (order["client_id"], "sell", self.leg)
            elif not self.halted:
                order = self._decide(self.closes[-1]) if self.closes else None
                if order is not None:
                    orders.append(order)
                    self.pending = (order["client_id"], order["side"], self.leg)

        return {"type": "reply", "seq": seq, "orders": orders}


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            print("ignoring unparsable line", file=sys.stderr)
            continue
        if not isinstance(msg, dict):
            continue
        kind = msg.get("type")
        if kind == "done":
            break
        if kind == "hello":
            bot.on_hello(msg)
            continue
        if kind == "batch":
            reply = bot.on_batch(msg)
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        # Any other line type: ignore silently, stay deterministic.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
