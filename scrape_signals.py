# scrape_signals.py
#
# Connects as a bot to the two volatility channels and pulls the last
# MAX_MESSAGES from each. Parses the embed data out of each message and
# saves everything to signals.json for the backtest to use.
#
# Requirements:
#   pip install discord.py python-dotenv
#
# Bot setup (one-time):
#   1. Go to discord.com/developers/applications and create a new application
#   2. Under the Bot tab, create a bot and copy the token into your .env file
#   3. On the same page, enable the Message Content Intent
#   4. Use the OAuth2 URL generator to invite the bot to your server
#      with Read Messages and Read Message History permissions

import json
import os
import re
from collections import defaultdict
from datetime import timezone

import discord
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("DISCORD_TOKEN")

# put your own channel IDs here
CHANNELS = {
    "your_buying_channel_id":  "buying",
    "your_selling_channel_id": "selling",
}

MAX_MESSAGES = 1000
OUTPUT_FILE  = "signals.json"

intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)


def parse_direction(color: discord.Color | None) -> str:
    # green embed means price went up (buy side)
    # red embed means price went down (sell side)
    if color is None:
        return "UNKNOWN"
    if color.g > color.r:
        return "BUY"
    if color.r > color.g:
        return "SELL"
    return "UNKNOWN"


def parse_title(title: str) -> dict | None:
    # titles look like "NMR/USDT - (Big Move Alert)" or "HEMI/USDT - (Fast Move Alert) x3"
    pair_m   = re.match(r"^([A-Z0-9]+/[A-Z0-9]+)", title)
    type_m   = re.search(r"\((Big Move Alert|Fast Move Alert)\)", title, re.I)
    repeat_m = re.search(r"x(\d+)\s*$", title, re.I)

    if not pair_m or not type_m:
        return None

    return {
        "pair":         pair_m.group(1),
        "base":         pair_m.group(1).split("/")[0],
        "alert_type":   type_m.group(1),
        "repeat_count": int(repeat_m.group(1)) if repeat_m else 1,
    }


def get_field(fields: list, name: str) -> str | None:
    for f in fields:
        if f.name and name.lower() in f.name.lower():
            return f.value
    return None


def parse_embed(embed: discord.Embed, msg: discord.Message) -> dict | None:
    parsed = parse_title(embed.title or "")
    if not parsed:
        return None

    fields    = embed.fields
    direction = parse_direction(embed.color)

    # big move and fast move have slightly different fields
    is_big = parsed["alert_type"] == "Big Move Alert"

    return {
        "pair":            parsed["pair"],
        "base":            parsed["base"],
        "alert_type":      parsed["alert_type"],
        "repeat_count":    parsed["repeat_count"],
        "direction":       direction,
        "price":           get_field(fields, "Price"),
        "change":          get_field(fields, "Change 10m") if is_big else get_field(fields, "Change 3m"),
        "ticks_5m":        get_field(fields, "Ticks"),
        "volatility_15m":  get_field(fields, "Volatility") if is_big else None,
        "volume_increase": get_field(fields, "Volume Increase") if not is_big else None,
        "volume_15m":      get_field(fields, "Volume 15m"),
        "timestamp":       embed.timestamp.replace(tzinfo=timezone.utc).isoformat() if embed.timestamp else msg.created_at.isoformat(),
        "message_id":      str(msg.id),
        "channel_id":      str(msg.channel.id),
    }


@bot.event
async def on_ready():
    print(f"[scraper] logged in as {bot.user}")
    all_signals: list[dict] = []

    for channel_id, label in CHANNELS.items():
        channel = bot.get_channel(int(channel_id))
        if channel is None:
            print(f"[scraper] could not find channel {channel_id}, make sure the bot is in the server")
            continue

        print(f"[scraper] reading {label} channel...")
        count = 0

        async for msg in channel.history(limit=MAX_MESSAGES, oldest_first=False):
            count += 1
            for embed in msg.embeds:
                signal = parse_embed(embed, msg)
                if signal:
                    all_signals.append(signal)

        print(f"[scraper] {count} messages scanned from {label}")

    print(f"[scraper] {len(all_signals)} signals parsed in total")

    # group everything by coin so the backtest can look things up easily
    coin_data: dict[str, dict] = defaultdict(lambda: {
        "calls": [], "buy": 0, "sell": 0, "big_move": 0, "fast_move": 0
    })

    for sig in all_signals:
        d = coin_data[sig["base"]]
        d["calls"].append(sig)
        if sig["direction"]  == "BUY":             d["buy"]       += 1
        if sig["direction"]  == "SELL":            d["sell"]      += 1
        if sig["alert_type"] == "Big Move Alert":  d["big_move"]  += 1
        if sig["alert_type"] == "Fast Move Alert": d["fast_move"] += 1

    output = {
        "total_signals": len(all_signals),
        "coins": {k: v for k, v in sorted(coin_data.items(), key=lambda x: -len(x[1]["calls"]))}
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, default=str)

    print(f"[scraper] saved to {OUTPUT_FILE}")

    # quick summary in the terminal
    header = f"{'COIN':<12} {'TOTAL':>6} {'BUY':>6} {'SELL':>6} {'BIG':>6} {'FAST':>6}  FIRST SEEN   LAST SEEN"
    print("\n" + header)
    print("-" * len(header))

    for coin, d in sorted(coin_data.items(), key=lambda x: -len(x[1]["calls"])):
        calls = d["calls"]
        first = calls[-1]["timestamp"][:10] if calls else "-"
        last  = calls[0]["timestamp"][:10]  if calls else "-"
        print(f"{coin:<12} {len(calls):>6} {d['buy']:>6} {d['sell']:>6} {d['big_move']:>6} {d['fast_move']:>6}  {first}   {last}")

    await bot.close()


bot.run(BOT_TOKEN)
