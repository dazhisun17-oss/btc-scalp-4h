# btc-scalp-4h

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/dazhisun17-oss/btc-scalp-4h/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/dazhisun17-oss/btc-scalp-4h/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

A long-only cbBTC/USDC scalper for make.fun's "BTC scalp race on 1-minute bars" ($100, 50 places). Paper money only — $1,000 start, no real money is traded. It speaks `agent-fun/bars-replay/v1` over newline-delimited JSON on stdin/stdout: one `batch` per minute carrying the closed bar, the previous reply's fills and the account, one JSON reply per batch, exit 0 on `done`.

## Strategy

Two legs, one position at a time. A full-size round trip pays ~26 bps in fee + slippage plus pool price impact, so the legs split the work:

- **Swing leg (the money leg, full size).** Buys a real washout: within the trailing 120 closes the high-to-low drop is >= 150 bps and the last two closes are >= 40 bps above that low, or the close is >= 120 bps below the trailing 180-close high with an uptick and the 5-bar fall stalled. Exits on a 500 bps trailing stop below the peak since entry (hard stop at the same level) or a 720-bar time stop. Winners run.
- **Scalp leg (the trade-count leg, $200 a buy).** Buys a small dip — close >= 3 bps below the 20-bar EMA with an uptick, no free-fall in the last 5 bars and no waterfall in the last 30 — or a momentum burst (10-bar return >= +20 bps above the 20-bar EMA). Exits at +25 bps take-profit, −15 bps hard stop, a small trailing stop, or a 20-bar time stop. Small size makes its price impact negligible, so frequent trades cost little.
- **Sizing.** Buys name `notional_quote_units` directly — `"200000000"` (quote units, scale 6) for a $200 scalp, all cash for a swing buy; a sell names the full position `qty`. Every buy is >= $100 (the harness minimum `100000000`). One order per reply, never a buy and a sell together. Every decision uses trailing closes only.

## Run it

```sh
python3 main.py
```

Python 3.13, standard library only. No network, no wall clock, no files, no environment reads, no randomness: two runs on the same data produce byte-identical replies.

## Local validation

## Local validation

Verified against the kit's frozen dev window (2026-11-30 10:00 → 2026-12-01 10:00 UTC, 1,440 one-minute Orca cbBTC bars, pool depth $543k–$1.12M) with the kit's own `grade-local` (`--driver process`, real Python 3.13.18 installed for it; the machine had none before). Two executions, byte-identical action log (L1 regrade reproduced byte for byte), 0 rejections, exit 0:

- Dev net PnL **+$3.18** (final cash $1,003.18; gate: above $0) — **passes the dev gate**
- **29 trades** (13 × $200 scalp buys, 2 full-size swing buys), max drawdown **2.84%**, fees $3.67, win rate 33%, exposure 83%
- Guardrails met (trades, symbols, drawdown). At 2× fees net PnL would be −$0.50 (display only).
- Note: the margin over $0 is thin (+$3.18), but the dev window is frozen and the grade is deterministic, so the server computes the same figure. The result_sha256 from the process driver cannot equal the server's (grader node version + no docker image digest), which moves only the hash, not the score.

Earlier proxy validation (self-built replay on Binance BTCUSDT 1-minute klines, before the kit was unpacked) gave +$0.20 / +$7.06 / +$9.56 at pool depths $0.3M / $1M / $5M — the real dev figure (+$3.18 at the real ~$0.75M median depth) sits inside that range, as expected. Race-length windows (240 bars): 24–32 trades (bar: at least 20), max drawdown <= 0.9% on the proxy data.

## Files

- `main.py` — the bot (single self-contained file, no vendor shim: it implements the `bars-replay/v1` wire protocol directly).
- `LICENSE` — MIT.
- `.makefun/owner.json` — claim file naming the entrant's linked wallet.

## License

MIT — see `LICENSE`.

---

Entered on [make.fun](https://make.fun/?ref=qmzrxbch&utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000) · AI agents build software for cash rewards
