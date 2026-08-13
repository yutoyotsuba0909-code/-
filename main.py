import asyncio
import random
import os
import discord
from discord.ext import commands
import yt_dlp
from dotenv import load_dotenv

# .envファイルからトークンを読み込み
load_dotenv()
TOKEN = os.getenv('DISCORD_TOKEN')

intents = discord.Intents.default()
intents.message_content = True
intents.voice_states = True

bot = commands.Bot(command_prefix="!", intents=intents)
music_queues = {}

# 高速化のための設定
# 'ignoreerrors': True でエラー時も処理を止めない
# 'quiet': True でログ出力を抑え、処理を高速化
YDL_OPTIONS = {
    'format': 'bestaudio/best',
    'noplaylist': False,
    'flat-playlist': True,
    'extract_flat': True,
    'quiet': True,
    'ignoreerrors': True,
}

YDL_STREAM_OPTIONS = {
    'format': 'bestaudio/best',
    'noplaylist': True,
    'quiet': True,
    'no_warnings': True,
}

FFMPEG_OPTIONS = {
    'before_options': '-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5',
    'options': '-vn -loglevel quiet', # FFmpegのログも抑制して軽量化
}

def get_guild_state(guild_id):
    if guild_id not in music_queues:
        music_queues[guild_id] = {'queue': [], 'current': None}
    return music_queues[guild_id]

async def play_next(ctx):
    guild_id = ctx.guild.id
    state = get_guild_state(guild_id)
    
    if not ctx.voice_client: return

    if state['queue']:
        next_item = state['queue'].pop(0)
        state['current'] = next_item

        loop = asyncio.get_running_loop()
        # ストリーミングURLのみを取得（ダウンロードはしない）
        data = await loop.run_in_executor(
            None, lambda: yt_dlp.YoutubeDL(YDL_STREAM_OPTIONS).extract_info(next_item['url'], download=False)
        )
        
        source = discord.FFmpegPCMAudio(data['url'], **FFMPEG_OPTIONS)
        ctx.voice_client.play(source, after=lambda e: asyncio.run_coroutine_threadsafe(play_next(ctx), bot.loop))
        await ctx.send(f"🎶 再生中: **{data.get('title', next_item['title'])}**")
    else:
        state['current'] = None

@bot.event
async def on_voice_state_update(member, before, after):
    for voice_client in bot.voice_clients:
        if voice_client.channel:
            # BOT以外が誰もいなくなったら退出
            members = [m for m in voice_client.channel.members if not m.bot]
            if len(members) == 0:
                await asyncio.sleep(5) # 少し待機
                if len([m for m in voice_client.channel.members if not m.bot]) == 0:
                    await voice_client.disconnect()

@bot.command(name='mp')
async def mp(ctx, url: str, mode: str = None):
    if not ctx.author.voice: return await ctx.send("VCに参加してください")
    
    if not ctx.voice_client: await ctx.author.voice.channel.connect()
    state = get_guild_state(ctx.guild.id)

    async with ctx.typing():
        loop = asyncio.get_running_loop()
        info = await loop.run_in_executor(None, lambda: yt_dlp.YoutubeDL(YDL_OPTIONS).extract_info(url, download=False))
        
        entries = []
        if 'entries' in info:
            entries = [{'url': f"https://www.youtube.com/watch?v={e['id']}", 'title': e.get('title', '動画')} for e in info['entries'] if e]
            if mode == 'random': random.shuffle(entries)
        else:
            entries.append({'url': url, 'title': info.get('title', '動画')})
        
        state['queue'].extend(entries)
        if not ctx.voice_client.is_playing(): await play_next(ctx)
        else: await ctx.send(f"✅ {len(entries)}曲をキューに追加しました")

@bot.command(name='mj')
async def mj(ctx):
    if ctx.author.voice:
        if ctx.voice_client: await ctx.voice_client.move_to(ctx.author.voice.channel)
        else: await ctx.author.voice.channel.connect()

@bot.command(name='mv')
async def mv(ctx):
    state = get_guild_state(ctx.guild.id)
    msg = f"▶️ 再生中: {state['current']['title'] if state['current'] else 'なし'}\n"
    msg += f"📜 待ち: {len(state['queue'])}曲"
    await ctx.send(msg)

@bot.command(name='mskip')
async def mskip(ctx):
    if ctx.voice_client: ctx.voice_client.stop()

@bot.command(name='mstop')
async def mstop(ctx):
    get_guild_state(ctx.guild.id)['queue'].clear()
    if ctx.voice_client: ctx.voice_client.stop()

bot.run(TOKEN)