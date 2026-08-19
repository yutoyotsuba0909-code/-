import asyncio
import random
import os
import discord
from discord.ext import commands
import yt_dlp
from dotenv import load_dotenv
from collections import deque

# .envファイルからトークンを読み込み
load_dotenv()
TOKEN = os.getenv('DISCORD_TOKEN')

intents = discord.Intents.default()
intents.message_content = True
intents.voice_states = True

bot = commands.Bot(command_prefix="!", intents=intents)
music_queues = {}

# 高速化とYouTubeのブロック回避（クライアント偽装）のための設定
YDL_OPTIONS = {
    'format': 'bestaudio/best',
    'noplaylist': False,
    'flat-playlist': True,
    'extract_flat': True,
    'quiet': True,
    'ignoreerrors': True,
    'extractor_args': {'youtube': {'player_client': ['tv', 'web_safari']}},
}

YDL_STREAM_OPTIONS = {
    'format': 'bestaudio/best',
    'noplaylist': True,
    'quiet': True,
    'no_warnings': True,
    'extractor_args': {'youtube': {'player_client': ['tv', 'web_safari']}},
}

# FFmpegの切断エラー（終了コード8など）を防ぐためのオプション
FFMPEG_OPTIONS = {
    'before_options': '-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -probesize 10M -analyzeduration 0',
    'options': '-vn -loglevel quiet',
}

def get_guild_state(guild_id):
    if guild_id not in music_queues:
        # listの代わりに deque を使用して大量キューに対応
        music_queues[guild_id] = {'queue': deque(), 'current': None}
    return music_queues[guild_id]

async def ensure_voice(ctx):
    """VC接続の生存確認と再接続"""
    if ctx.voice_client is None:
        if ctx.author.voice:
            return await ctx.author.voice.channel.connect()
        return None
    elif not ctx.voice_client.is_connected():
        if ctx.author.voice:
            await ctx.voice_client.move_to(ctx.author.voice.channel)
        return ctx.voice_client
    return ctx.voice_client

async def play_next(guild_id, voice_client, channel):
    """ctxに依存しないよう修正した安全な自動再生関数"""
    state = get_guild_state(guild_id)
    
    if not voice_client or not voice_client.is_connected():
        return

    if state['queue']:
        # popleft() は要素数に関わらず O(1) で非常に高速
        next_item = state['queue'].popleft()
        state['current'] = next_item

        loop = asyncio.get_running_loop()
        try:
            data = await loop.run_in_executor(
                None, lambda: yt_dlp.YoutubeDL(YDL_STREAM_OPTIONS).extract_info(next_item['url'], download=False)
            )
            
            source = discord.FFmpegPCMAudio(data['url'], **FFMPEG_OPTIONS)
            
            def after_handler(e):
                if e:
                    print(f"Player error: {e}")
                asyncio.run_coroutine_threadsafe(play_next(guild_id, voice_client, channel), bot.loop)

            voice_client.play(source, after=after_handler)
            await channel.send(f"🎶 再生中: **{data.get('title', next_item['title'])}**")
        except Exception as e:
            print(f"再生エラー: {e}")
            await channel.send("再生中にエラーが発生しました。次の曲へ進みます。")
            await play_next(guild_id, voice_client, channel)
    else:
        state['current'] = None

@bot.event
async def on_ready():
    print(f'Logged in as {bot.user.name} (ID: {bot.user.id})')
    
    # 起動時に前回の残留VC接続が残っている場合は強制切断する
    for guild in bot.guilds:
        if guild.voice_client:
            try:
                await guild.voice_client.disconnect(force=True)
                print(f"[{guild.name}] 残留していたボイス接続を強制解除しました。")
            except Exception as e:
                print(f"[{guild.name}] ボイス切断エラー: {e}")

    print('Bot is ready!')

@bot.event
async def on_voice_state_update(member, before, after):
    # Bot自身のVoiceClientを取得
    voice_client = member.guild.voice_client
    if voice_client and voice_client.channel:
        # BOT以外が誰もいなくなったら退出
        members = [m for m in voice_client.channel.members if not m.bot]
        if len(members) == 0:
            await asyncio.sleep(5) 
            if len([m for m in voice_client.channel.members if not m.bot]) == 0:
                music_queues.pop(member.guild.id, None) # メモリ解放
                await voice_client.disconnect()

@bot.command(name='mp')
async def mp(ctx, url: str, mode: str = None):
    if not ctx.author.voice: 
        return await ctx.send("VCに参加してください")
    
    voice_client = await ensure_voice(ctx)
    if not voice_client:
        return await ctx.send("ボイスチャンネルに接続できませんでした。")

    state = get_guild_state(ctx.guild.id)

    async with ctx.typing():
        loop = asyncio.get_running_loop()
        info = await loop.run_in_executor(None, lambda: yt_dlp.YoutubeDL(YDL_OPTIONS).extract_info(url, download=False))
        
        new_items = []
        if 'entries' in info:
            new_items = [{'url': f"https://www.youtube.com/watch?v={e['id']}", 'title': e.get('title', '動画')} for e in info['entries'] if e]
            if mode == 'random': 
                random.shuffle(new_items)
        else:
            new_items.append({'url': url, 'title': info.get('title', '動画')})
        
        # deque にまとめて追加
        state['queue'].extend(new_items)
        
        if not voice_client.is_playing():
            await play_next(ctx.guild.id, voice_client, ctx.channel)
        else:
            await ctx.send(f"✅ {len(new_items)}曲をキューに追加しました")

@bot.command(name='mv')
async def mv(ctx):
    state = get_guild_state(ctx.guild.id)
    msg = f"▶️ 再生中: {state['current']['title'] if state['current'] else 'なし'}\n"
    msg += f"📜 待ち: {len(state['queue'])}曲"
    await ctx.send(msg)

@bot.command(name='mstop')
async def mstop(ctx):
    state = get_guild_state(ctx.guild.id)
    state['queue'].clear()
    state['current'] = None
    if ctx.voice_client:
        ctx.voice_client.stop()          # awaitを削除してNoneTypeエラーを解消
        await ctx.voice_client.disconnect() # 切断にはawaitが必要
        await ctx.send("再生を停止し、退出しました。")
    else:
        await ctx.send("Botはボイスチャンネルにいません。")

bot.run(TOKEN)