# Gold Breakout Telegram Notifier

Notification-only XAUUSD monitor. No MT5, no OANDA connection, and no order execution.

## Strategy
- BiQuote public XAUUSD feed; no API key
- 30-minute candles; fixed GMT+3 session clock
- Range 00:00–07:00; breakout monitoring 07:00–20:00
- One signal per day; initial SL 1% of reference entry
- Breakeven at +1R; ATR(14) × 1.5 trailing from +1R
- No fixed target; time exit at 20:00 GMT+3

## Alerts
Plan, Entry, Live P&L (every 5 minutes), SL revision, Exit.

## Important limitations
BiQuote's published XAUUSD source may differ from OANDA's quote. This is an indicative third-party feed, not an OANDA quote. Entries/exits are simulated using feed bid/ask, not actual broker fills.

P&L is estimated in USD using LOT_SIZE × CONTRACT_OZ_PER_LOT. Default assumes 100 troy oz per standard lot (0.20 lot = 20 oz). Verify the relevant broker's contract specification. Fees, swaps, spread and slippage are excluded.

The script uses UTC-stamped BiQuote M30 candles converted to fixed GMT+3. It skips stale quotes. Public feeds may be interrupted or changed. GitHub Actions runs one monitoring cycle approximately every five minutes during the strategy session and restores virtual-position state from the Actions cache. Scheduled runs can be delayed or missed; this is not tick-level monitoring. The repository is public, so standard GitHub-hosted runner usage is free under GitHub's current policy.

## GitHub Actions setup (recommended zero-hosting-cost trial)
The repository includes `.github/workflows/xauusd-monitor.yml`. It checks approximately every five minutes from 07:00 to 20:00 GMT+3, using the configured Telegram repository secrets. It also supports manual runs from the Actions tab. The workflow runs `bot.py --once` and persists `state.json` through the Actions cache.

Required repository secrets: `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.

Because this repository is public, standard GitHub-hosted runner usage is currently free. GitHub may delay or drop scheduled runs during high load; a 5-minute schedule is not guaranteed to run exactly on time. If a scheduled run is skipped, price movement and stop-loss touches between checks may not be detected. Do not treat this as a substitute for broker-side stop-loss protection.

## Local continuous setup (optional)
Requires Python 3.10+.
1. Clone: `git clone https://github.com/jayprasath52-commits/Gold-Breakout-Strategy.git`
2. Install dependencies: `pip install -r requirements.txt`
3. Copy `.env.example` to `.env`.
4. Create a bot with Telegram @BotFather; set TELEGRAM_BOT_TOKEN.
5. Set TELEGRAM_CHAT_ID (send the bot a message first, then retrieve your chat ID using Telegram Bot API getUpdates).
6. Run: `python bot.py`

Keep .env private. Never commit the Telegram token or chat ID. State is persisted locally in state.json.

Windows users can create a venv with `python -m venv .venv` and activate with `.venv\\Scripts\\activate`; macOS/Linux use `source .venv/bin/activate`.

The original Strategy pine file is MQL5 designed for M15. This notifier independently adapts the rules to M30; it does not execute the MQL5 file.
