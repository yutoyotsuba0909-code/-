import asyncio
import os
import random
from collections import deque
from pathlib import Path

import discord
import yt_dlp
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
COOKIE_PATH = os.getenv("YTDLP_COOKIEFILE")  # Optional: Netscape-format cookies.txt

if not TOKEN:
    raise SystemExit("DISCORD_TOKEN が設定されていません。.env に DISCORD_TOKEN=... を設定してください。")

intents = discord.Intents.default()
intents.message_content = True  # Discord Developer Portal でも有効化してください
intents.voice_states = True
bot = commands.Bot(command_prefix="!", intents=intents)

# State is kept separately for each server.
states = {}

YDL_BASE = {
    "format": "bestaudio/best",
    "quiet": True,
    "no_warnings": True,
    "ignoreerrors": True,
    "noplaylist": False,
}
if COOKIE_PATH:
    if not Path(COOKIE_PATH).is_file():
        raise SystemExit(f"Cookieファイルが見つかりません: {COOKIE_PATH}")
    YDL_BASE["cookiefile"] = COOKIE_PATH

YDL_QUEUE = {**YDL_BASE, "extract_flat": True}
YDL_STREAM = {**YDL_BASE, "noplaylist": True}
FFMPEG_OPTIONS = {
    "before_options": "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
    "options": "-vn",
}


def state_for(guild_id):
    if guild_id not in states:
        states[guild_id] = {"queue": deque(), "current": None, "lock": asyncio.Lock()}
    return states[guild_id]


def extract_info(url, options):
    with yt_dlp.YoutubeDL(options) as ydl:
        return ydl.extract_info(url, download=False)


async def start_next(guild_id, voice_client, text_channel):
    """Start a queued item, skipping items that yt-dlp/FFmpeg cannot play."""
    state = state_for(guild_id)
    async with state["lock"]:
        while state["queue"] and voice_client and voice_client.is_connected():
            item = state["queue"].popleft()
            state["current"] = item
            try:
                info = await asyncio.to_thread(extract_info, item["url"], YDL_STREAM)
                if not info or not info.get("url"):
                    raise RuntimeError("音声ストリームを取得できませんでした")
                source = discord.FFmpegPCMAudio(info["url"], **FFMPEG_OPTIONS)
                state["current"] = {**item, "title": info.get("title") or item["title"]}

                loop = asyncio.get_running_loop()

                def after_playback(error):
                    if error:
                        print(f"再生エラー (guild={guild_id}): {error}")
                    loop.call_soon_threadsafe(
                        lambda: asyncio.create_task(start_next(guild_id, voice_client, text_channel))
                    )

                voice_client.play(source, after=after_playback)
                await text_channel.send(f"🎶 再生中: **{state['current']['title']}**")
                return
            except Exception as exc:
                print(f"再生エラー: {exc}")
                await text_channel.send(f"「{item['title']}」を再生できませんでした。次の曲を試します。")
        state["current"] = None


async def ensure_voice(ctx):
    if ctx.author.voice is None:
        return None
    voice_client = ctx.voice_client
    if voice_client is None:
        return await ctx.author.voice.channel.connect()
    if voice_client.channel != ctx.author.voice.channel:
        await voice_client.move_to(ctx.author.voice.channel)
    return voice_client


@bot.event
async def on_ready():
    print(f"ログインしました: {bot.user} (ID: {bot.user.id})")


@bot.event
async def on_voice_state_update(member, before, after):
    if member.guild is None:
        return
    voice_client = member.guild.voice_client
    if not voice_client or not voice_client.channel:
        return
    if any(not m.bot for m in voice_client.channel.members):
        return
    await asyncio.sleep(5)
    # Recheck after the delay; someone may have rejoined.
    if voice_client.is_connected() and not any(not m.bot for m in voice_client.channel.members):
        states.pop(member.guild.id, None)
        await voice_client.disconnect()


@bot.command(name="mp")
async def play(ctx, url: str, mode: str = None):
    """Play a URL or add a playlist. Use !mp URL random to shuffle a playlist."""
    if not ctx.guild:
        return await ctx.send("このコマンドはサーバー内で使ってください。")
    voice_client = await ensure_voice(ctx)
    if voice_client is None:
        return await ctx.send("先にボイスチャンネルへ参加してください。")

    try:
        async with ctx.typing():
            info = await asyncio.to_thread(extract_info, url, YDL_QUEUE)
    except Exception as exc:
        print(f"情報取得エラー: {exc}")
        return await ctx.send("URLから曲情報を取得できませんでした。URLやYouTube側の制限を確認してください。")

    if not info:
        return await ctx.send("曲情報を取得できませんでした。")
    entries = info.get("entries")
    if entries is not None:
        items = []
        for entry in entries:
            if not entry:
                continue
            item_url = entry.get("webpage_url") or entry.get("url")
            if not item_url and entry.get("id"):
                item_url = f"https://www.youtube.com/watch?v={entry['id']}"
            if item_url:
                items.append({"url": item_url, "title": entry.get("title") or "動画"})
        if mode == "random":
            random.shuffle(items)
    else:
        items = [{"url": info.get("webpage_url") or url, "title": info.get("title") or "動画"}]

    if not items:
        return await ctx.send("再生できる動画が見つかりませんでした。")
    state = state_for(ctx.guild.id)
    async with state["lock"]:
        state["queue"].extend(items)
        should_start = not voice_client.is_playing() and not voice_client.is_paused()
    if should_start:
        await start_next(ctx.guild.id, voice_client, ctx.channel)
    else:
        await ctx.send(f"✅ {len(items)}曲をキューに追加しました。")


@bot.command(name="mv")
async def queue_status(ctx):
    if not ctx.guild:
        return await ctx.send("このコマンドはサーバー内で使ってください。")
    state = state_for(ctx.guild.id)
    current = state["current"]
    await ctx.send(
        f"▶️ 再生中: {current['title'] if current else 'なし'}\n"
        f"📜 待ち: {len(state['queue'])}曲"
    )


@bot.command(name="mstop")
async def stop(ctx):
    if not ctx.guild:
        return await ctx.send("このコマンドはサーバー内で使ってください。")
    state = state_for(ctx.guild.id)
    async with state["lock"]:
        state["queue"].clear()
        state["current"] = None
        voice_client = ctx.voice_client
    if voice_client:
        if voice_client.is_playing() or voice_client.is_paused():
            voice_client.stop()
        await voice_client.disconnect()
        await ctx.send("再生を停止してボイスチャンネルから退出しました。")
    else:
        await ctx.send("Botはボイスチャンネルにいません。")


bot.run(TOKEN)
