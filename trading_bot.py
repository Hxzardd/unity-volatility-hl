# trading_bot.py
#
# Watches a Discord channel for volatility signals and fades SELL Fast Move
# alerts by opening a long position on Hyperliquid. The backtest showed this
# is the only group with a consistent, non-outlier-driven edge.
#
# Strategy recap:
#   - Signal type : SELL Fast Move only
#   - Trade dir   : LONG (we fade the dump, expecting mean reversion)
#   - Take profit : +5% from entry
#   - Stop loss   : -5% from entry
#   - Time exit   : close after 30 minutes regardless of PnL
#
# Requirements:
#   pip install discord.py hyperliquid-python-sdk eth_account python-dotenv

import asyncio
import os
import re
from datetime import datetime, timezone

import discord
import eth_account
from discord.ext import commands
from dotenv import load_dotenv
from hyperliquid.exchange import Exchange
from hyperliquid.info import Info
from hyperliquid.utils import constants

load_dotenv()

DISCORD_TOKEN   = os.getenv("DISCORD_TOKEN")
WALLET_KEY      = os.getenv("WALLET_KEY")
SIGNAL_CHANNEL  = 1436355499368120540   # the selling volatility channel
TRADE_SIZE_USDC = 10.0    # how many USDC to risk per trade
LEVERAGE        = 3       # leverage applied to each position
TAKE_PROFIT_PCT = 5.0     # close if price rises this much from entry
STOP_LOSS_PCT   = 5.0     # close if price drops this much from entry
HOLD_MINUTES    = 30      # time-based exit if neither TP nor SL is hit
PRICE_CHECK_SEC = 15      # how often to poll price while in a position


# set up hyperliquid clients
wallet  = eth_account.Account.from_key(WALLET_KEY)
info    = Info(constants.MAINNET_API_URL, skip_ws=True)
hl      = Exchange(wallet, constants.MAINNET_API_URL)

# tracks currently open positions so we don't double-enter the same coin
# key is the coin name, value is a dict with entry info
open_positions = {}

intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)


def parse_signal(embed):
    # pull apart the title to figure out what kind of signal this is
    # titles look like "HEMI/USDT - (Fast Move Alert) x3"
    title = embed.title or ""

    pair_match  = re.match(r"^([A-Z0-9]+/[A-Z0-9]+)", title)
    type_match  = re.search(r"\((Big Move Alert|Fast Move Alert)\)", title, re.I)
    repeat_match = re.search(r"x(\d+)\s*$", title, re.I)

    if not pair_match or not type_match:
        return None

    color = embed.color
    if color is None:
        return None

    direction = "BUY" if color.g > color.r else "SELL"

    return {
        "pair":         pair_match.group(1),
        "coin":         pair_match.group(1).split("/")[0],
        "alert_type":   type_match.group(1),
        "repeat_count": int(repeat_match.group(1)) if repeat_match else 1,
        "direction":    direction,
    }


def get_mid_price(coin):
    # grab the current mid price for a coin from hyperliquid
    try:
        mids = info.all_mids()
        price = mids.get(coin)
        return float(price) if price else None
    except Exception as e:
        print(f"[price] failed to get price for {coin}: {e}")
        return None


def coin_size_from_usdc(coin, usdc_amount, leverage):
    # figure out how many coins to buy given a usdc budget and leverage
    price = get_mid_price(coin)
    if not price or price == 0:
        return None, None
    notional = usdc_amount * leverage
    size = round(notional / price, 6)
    return size, price


async def monitor_position(coin, entry_price, size):
    # this runs in the background while we are in a trade
    # checks price every few seconds and exits on TP, SL, or time
    open_time = datetime.now(timezone.utc)
    tp_price   = entry_price * (1 + TAKE_PROFIT_PCT / 100)
    sl_price   = entry_price * (1 - STOP_LOSS_PCT   / 100)

    print(f"[{coin}] position open at {entry_price:.6f}")
    print(f"[{coin}] TP at {tp_price:.6f} | SL at {sl_price:.6f} | exits in {HOLD_MINUTES}m")

    while True:
        await asyncio.sleep(PRICE_CHECK_SEC)

        current_price = get_mid_price(coin)
        if current_price is None:
            continue

        elapsed = (datetime.now(timezone.utc) - open_time).seconds / 60
        change_pct = (current_price - entry_price) / entry_price * 100

        print(f"[{coin}] price {current_price:.6f} | change {change_pct:+.2f}% | {elapsed:.1f}m elapsed")

        reason = None
        if current_price >= tp_price:
            reason = "take profit hit"
        elif current_price <= sl_price:
            reason = "stop loss hit"
        elif elapsed >= HOLD_MINUTES:
            reason = "time exit"

        if reason:
            print(f"[{coin}] closing position ({reason})")
            try:
                result = hl.market_close(coin)
                print(f"[{coin}] closed: {result}")
            except Exception as e:
                print(f"[{coin}] error closing position: {e}")
            finally:
                open_positions.pop(coin, None)
            break


async def open_trade(signal):
    coin = signal["coin"]

    # skip if we already have a position in this coin
    if coin in open_positions:
        print(f"[{coin}] already in a position, skipping")
        return

    # check if hyperliquid even lists this coin before trying to trade it
    try:
        mids = info.all_mids()
        if coin not in mids:
            print(f"[{coin}] not listed on hyperliquid, skipping")
            return
    except Exception as e:
        print(f"[{coin}] could not check listing: {e}")
        return

    size, entry_price = coin_size_from_usdc(coin, TRADE_SIZE_USDC, LEVERAGE)
    if not size or not entry_price:
        print(f"[{coin}] could not calculate position size, skipping")
        return

    # set leverage before placing the order
    try:
        hl.update_leverage(LEVERAGE, coin, is_cross=True)
    except Exception as e:
        print(f"[{coin}] could not set leverage: {e}")
        return

    # place a market long order
    print(f"[{coin}] opening long {size} coins at ~{entry_price:.6f} ({TRADE_SIZE_USDC} USDC x{LEVERAGE})")
    try:
        result = hl.market_open(coin, is_buy=True, sz=size, px=None, slippage=0.05)
        print(f"[{coin}] order result: {result}")
    except Exception as e:
        print(f"[{coin}] order failed: {e}")
        return

    # store it and kick off the position monitor in the background
    task = asyncio.create_task(monitor_position(coin, entry_price, size))
    open_positions[coin] = {
        "entry_price": entry_price,
        "size":        size,
        "opened_at":   datetime.now(timezone.utc).isoformat(),
        "task":        task,
    }


@bot.event
async def on_ready():
    print(f"[bot] logged in as {bot.user}")
    print(f"[bot] watching channel {SIGNAL_CHANNEL} for SELL Fast Move signals")


@bot.event
async def on_message(message):
    # ignore anything that isn't from the signal channel
    if message.channel.id != SIGNAL_CHANNEL:
        return

    for embed in message.embeds:
        signal = parse_signal(embed)
        if signal is None:
            continue

        # based on the backtest, we only act on SELL Fast Move signals
        if signal["direction"] != "SELL" or signal["alert_type"] != "Fast Move Alert":
            continue

        print(f"[signal] {signal['coin']} SELL Fast Move x{signal['repeat_count']} -- opening long fade")
        await open_trade(signal)

    # pass to command handler in case you add any ! commands later
    await bot.process_commands(message)


bot.run(DISCORD_TOKEN)
