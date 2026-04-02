# Unity Volatility Signal Bot

A small project that scrapes volatility signals from a Discord channel, backtests them against historical price data, and executes trades on Hyperliquid based on what actually worked.

---

## How it works

A Discord bot called "Unity Top Gainers & Losers" posts embed messages when a coin shows unusual price movement. There are two types of alerts:

- **Big Move Alert** — significant price change over 10 minutes
- **Fast Move Alert** — sharp move in 3 minutes with a volume spike

Each alert fires in one of two channels depending on direction — a buying volatility channel (price going up) and a selling volatility channel (price going down).

The idea was to scrape a large batch of these signals, measure what actually happened to price after each one using Bybit's free public API, and figure out if any subset of signals had a real edge.

---

## Backtesting results

1873 signals were measured across both channels. Price was checked at +5m, +15m, +30m, and +60m after each signal.

**Win rates were below 50% across the board when following the signal direction.** This means the signals are not momentum indicators — they catch overextended moves. The correct trade is fading them, not following them.

The only group with a consistent, non-outlier-driven edge was **SELL Fast Move signals traded as longs** (fading the dump and expecting mean reversion).

| Group | Median return at 60m | Top 10% drives |
|---|---|---|
| SELL Fast Move | +1.56% | 57.6% |
| SELL Big Move | +1.15% | 288.4% |
| BUY Fast Move | -1.25% | -190.1% |
| BUY Big Move | -1.60% | -441.6% |

The "Top 10% drives" column shows what percentage of total returns came from the top 10% of trades. At 57.6%, SELL Fast Move returns are distributed across most trades — not propped up by outliers. Everything else either loses on the median or is heavily skewed by a few lucky trades.

**Return distribution for SELL Fast Move at +60m:**

```
Min      P10     P25    Median    P75     P90     Max
-28.90  -3.95   -1.34   +1.56   +7.09   +9.88  +42.79
```

The downside is shallow for most trades. A -5% stop loss covers the realistic loss range while letting the median winner run.

**Final strategy:**
- Only trade SELL Fast Move signals
- Go long (fade the dump)
- Take profit at +5%, stop loss at -5%, time exit after 30 minutes

---

## Files

```
scrape_signals.py   scrapes up to 1000 messages from both Discord channels
                    and saves parsed signal data to signals.json

backtest.py         loads signals.json, fetches 1-min candles from Bybit
                    for each signal, and measures returns at +5/15/30/60m
                    run with --cached to skip fetching and reuse saved data

trading_bot.py      the live execution bot, watches the selling channel for
                    SELL Fast Move signals and opens a long on Hyperliquid
```

---

## Setup

**Install dependencies:**

```
pip install discord.py hyperliquid-python-sdk eth_account requests tabulate python-dotenv
```

**Create a `.env` file** (use `.env.example` as a template):

```
DISCORD_TOKEN=your_bot_token
WALLET_KEY=your_eth_private_key
```

**Bot permissions needed:**
- Read Messages
- Read Message History
- Message Content Intent enabled in the Discord Developer Portal

---

## Running

**Step 1 — scrape signals:**
```
python scrape_signals.py
```
Outputs `signals.json`.

**Step 2 — backtest:**
```
python backtest.py
```
Outputs `backtest_results.json`. On subsequent runs use `--cached` to skip re-fetching candles.

**Step 3 — run the trading bot:**
```
python trading_bot.py
```

---

## Notes

- The Bybit candle fetch in `backtest.py` takes a while for large signal sets (~5 minutes for 1873 signals at the default rate limit delay)
- Not every coin in the signals will be listed on Hyperliquid — the bot skips those automatically
- Keep your `.env` file out of version control
- This was built as a learning project and is not financial advice
