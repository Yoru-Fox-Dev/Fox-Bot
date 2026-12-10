from __future__ import annotations
import asyncio
from collections import deque
from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile
from typing import Literal
import discord
from discord import app_commands
from discord.ext import commands
from utils.audit import log_operation
from utils.configuration import load_layout

log = logging.getLogger(__name__)

LoopMode = Literal["off", "track", "queue"]
LOOP_CYCLE: tuple[LoopMode, ...] = ("off", "track", "queue")
FFMPEG_BEFORE_OPTIONS = "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"
FFMPEG_OPTIONS = "-vn"
IDLE_TIMEOUT_SECONDS = 180
MIN_VOLUME = 0.10
MAX_VOLUME = 1.50
VOLUME_STEP = 0.10
TEMP_AUDIO_DIR = Path(tempfile.gettempdir()) / "nightfox_music"
COOKIES_FILE = TEMP_AUDIO_DIR / "yt_cookies.txt"


def get_cookiefile() -> str | None:
    """Write YOUTUBE_COOKIES env var to a temp Netscape cookie file if provided."""
    cookies_raw = os.getenv("YOUTUBE_COOKIES", "").strip()
    if not cookies_raw:
        return None
    TEMP_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    if not COOKIES_FILE.exists() or COOKIES_FILE.read_text(encoding="utf-8") != cookies_raw:
        COOKIES_FILE.write_text(cookies_raw, encoding="utf-8")
    return str(COOKIES_FILE)


def resolve_ffmpeg() -> str:
    """Return system ffmpeg path if available, otherwise use imageio-ffmpeg's bundled binary."""
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def ensure_opus_loaded() -> None:
    """Attempt to load libopus if discord.py has not loaded it yet."""
    if discord.opus.is_loaded():
        return
    for name in ("libopus.so.0", "libopus.so", "opus"):
        try:
            discord.opus.load_opus(name)
            if discord.opus.is_loaded():
                return
        except OSError:
            continue


def format_duration(seconds: int | float | None) -> str:
    """Format seconds into M:SS or H:MM:SS."""
    if not seconds or seconds <= 0:
        return "Live / Unknown"
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _is_url(value: str) -> bool:
    return value.startswith(("http://", "https://"))


def _build_entry_url(entry: dict) -> str:
    url = entry.get("webpage_url") or entry.get("url") or ""
    if url and not _is_url(url) and entry.get("id"):
        return f"https://www.youtube.com/watch?v={entry['id']}"
    return url


def extract_tracks_sync(query: str, requester_id: int) -> list[Track]:
    """Extract one or more Track items from a URL or search query using yt-dlp."""
    import yt_dlp

    is_url = _is_url(query)
    search_target = query if is_url else f"ytsearch1:{query}"
    ydl_opts: dict = {
        "format": "bestaudio/best",
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "default_search": "ytsearch1",
        "skip_download": True,
    }
    cookiefile = get_cookiefile()
    if cookiefile:
        ydl_opts["cookiefile"] = cookiefile

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(search_target, download=False)
    except Exception:
        if is_url:
            raise
        # Fall back to SoundCloud search if YouTube blocks datacenter IPs
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"scsearch1:{query}", download=False)

    if not info or (not is_url and not info.get("entries")):
        if not is_url:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(f"scsearch1:{query}", download=False)
    if not info:
        return []

    if "entries" in info:
        tracks: list[Track] = []
        for entry in info.get("entries") or []:
            if not entry:
                continue
            webpage_url = _build_entry_url(entry)
            if not webpage_url:
                continue
            tracks.append(
                Track(
                    title=entry.get("title") or "Unknown Title",
                    webpage_url=webpage_url,
                    duration=entry.get("duration"),
                    requester_id=requester_id,
                    thumbnail=entry.get("thumbnail"),
                    stream_url=entry.get("url") if _is_url(entry.get("url", "")) and "entries" not in entry else None,
                )
            )
        return tracks

    webpage_url = _build_entry_url(info)
    if not webpage_url:
        return []
    return [
        Track(
            title=info.get("title") or "Unknown Title",
            webpage_url=webpage_url,
            duration=info.get("duration"),
            requester_id=requester_id,
            thumbnail=info.get("thumbnail"),
            stream_url=info.get("url") if _is_url(info.get("url", "")) else None,
        )
    ]


def prepare_audio_source_sync(webpage_url: str) -> tuple[str, bool, str | None, int | float | None, str | None]:
    """Download audio via yt-dlp to a local temp file (or return stream URL for live streams)."""
    import yt_dlp

    TEMP_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    outtmpl = str(TEMP_AUDIO_DIR / "%(id)s_%(autonumber)s.%(ext)s")
    ydl_opts: dict = {
        "format": "bestaudio/best",
        "outtmpl": outtmpl,
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
    }
    cookiefile = get_cookiefile()
    if cookiefile:
        ydl_opts["cookiefile"] = cookiefile
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(webpage_url, download=False)
        if not info:
            raise RuntimeError("Could not extract audio info.")
        if info.get("is_live"):
            stream_url = info.get("url")
            if not stream_url:
                raise RuntimeError("No playable live stream URL returned.")
            return stream_url, True, info.get("title"), info.get("duration"), info.get("thumbnail")

        info = ydl.extract_info(webpage_url, download=True)
        if not info:
            raise RuntimeError("Could not download audio track.")
        filepath = Path(ydl.prepare_filename(info))
        if not filepath.exists():
            # yt-dlp may have chosen a merged/remuxed extension
            matches = list(TEMP_AUDIO_DIR.glob(f"{info.get('id', 'track')}*"))
            if not matches:
                raise RuntimeError("Downloaded audio file was not found on disk.")
            filepath = matches[0]
        return str(filepath), False, info.get("title"), info.get("duration"), info.get("thumbnail")


@dataclass
class Track:
    title: str
    webpage_url: str
    duration: int | float | None
    requester_id: int
    thumbnail: str | None = None
    stream_url: str | None = None
    local_path: str | None = None


@dataclass
class GuildMusicState:
    queue: deque[Track] = field(default_factory=deque)
    current: Track | None = None
    volume: float = 1.00
    loop_mode: LoopMode = "off"
    text_channel_id: int | None = None
    player_message_id: int | None = None
    idle_task: asyncio.Task | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def adjust_volume(self, delta: float) -> float:
        self.volume = round(max(MIN_VOLUME, min(MAX_VOLUME, self.volume + delta)), 2)
        return self.volume

    def cycle_loop(self) -> LoopMode:
        idx = LOOP_CYCLE.index(self.loop_mode)
        self.loop_mode = LOOP_CYCLE[(idx + 1) % len(LOOP_CYCLE)]
        return self.loop_mode

    def cancel_idle(self) -> None:
        if self.idle_task is not None and not self.idle_task.done():
            self.idle_task.cancel()
        self.idle_task = None


def build_now_playing_embed(
    state: GuildMusicState,
    guild: discord.Guild,
    is_paused: bool = False,
) -> discord.Embed:
    """Build the Now Playing embed showing track info, volume, loop mode, and queue size."""
    layout = load_layout()
    color = discord.Color.from_str(layout.get("branding", {}).get("color", "#171923"))
    track = state.current
    if track is None:
        return discord.Embed(
            title="〢 NIGHT FOX · MUSIC",
            description="Nothing is currently playing.",
            color=color,
        )

    status_label = "⏸️ Paused" if is_paused else "🎶 Now Playing"
    loop_labels = {"off": "Off", "track": "Track (Single)", "queue": "Queue (All)"}
    embed = discord.Embed(
        title=f"〢 NIGHT FOX · {status_label}",
        description=f"**[{track.title}]({track.webpage_url})**",
        color=color,
    )
    embed.add_field(name="Duration", value=format_duration(track.duration), inline=True)
    embed.add_field(name="Volume", value=f"{int(round(state.volume * 100))}%", inline=True)
    embed.add_field(name="Loop", value=loop_labels[state.loop_mode], inline=True)
    embed.add_field(name="Requested by", value=f"<@{track.requester_id}>", inline=True)
    embed.add_field(name="Up Next", value=f"{len(state.queue)} track(s)", inline=True)
    if track.thumbnail:
        embed.set_thumbnail(url=track.thumbnail)
    embed.set_footer(text=f"NIGHT FOX Music · {guild.name}")
    return embed


class MusicControlsView(discord.ui.View):
    """Interactive chat buttons for Play/Pause, Skip, Stop, Volume -/+, and Loop."""

    def __init__(self, cog: Music, guild_id: int, is_paused: bool = False, loop_mode: LoopMode = "off"):
        super().__init__(timeout=None)
        self.cog = cog
        self.guild_id = guild_id
        self._sync_labels(is_paused, loop_mode)

    def _sync_labels(self, is_paused: bool, loop_mode: LoopMode) -> None:
        self.play_pause.label = "Resume" if is_paused else "Pause"
        self.play_pause.emoji = "▶️" if is_paused else "⏸️"
        self.play_pause.style = discord.ButtonStyle.success if is_paused else discord.ButtonStyle.primary

        if loop_mode == "off":
            self.loop_btn.label = "Loop: Off"
            self.loop_btn.emoji = "🔁"
            self.loop_btn.style = discord.ButtonStyle.secondary
        elif loop_mode == "track":
            self.loop_btn.label = "Loop: Track"
            self.loop_btn.emoji = "🔂"
            self.loop_btn.style = discord.ButtonStyle.success
        else:
            self.loop_btn.label = "Loop: Queue"
            self.loop_btn.emoji = "🔁"
            self.loop_btn.style = discord.ButtonStyle.success

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return False
        if interaction.user.guild_permissions.manage_guild:
            return True
        vc = guild.voice_client
        user_vc = interaction.user.voice.channel if interaction.user.voice else None
        if vc is None or user_vc is None or vc.channel is None or user_vc.id != vc.channel.id:
            await interaction.response.send_message(
                "Join the bot's voice channel to use the music controls.",
                ephemeral=True,
            )
            return False
        return True

    async def _refresh_message(self, interaction: discord.Interaction, state: GuildMusicState, vc: discord.VoiceClient | None) -> None:
        is_paused = bool(vc and vc.is_paused())
        self._sync_labels(is_paused, state.loop_mode)
        embed = build_now_playing_embed(state, interaction.guild, is_paused=is_paused)
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Pause", style=discord.ButtonStyle.primary, emoji="⏸️", row=0)
    async def play_pause(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None:
            return
        vc = guild.voice_client
        state = self.cog.get_state(guild.id)
        if vc is None or (not vc.is_playing() and not vc.is_paused()):
            await interaction.response.send_message("Nothing is playing right now.", ephemeral=True)
            return
        if vc.is_paused():
            vc.resume()
        else:
            vc.pause()
        await self._refresh_message(interaction, state, vc)

    @discord.ui.button(label="Skip", style=discord.ButtonStyle.secondary, emoji="⏭️", row=0)
    async def skip_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None:
            return
        vc = guild.voice_client
        if vc is None or (not vc.is_playing() and not vc.is_paused()):
            await interaction.response.send_message("Nothing to skip.", ephemeral=True)
            return
        vc.stop()
        await interaction.response.send_message(f"⏭️ Skipped by {interaction.user.mention}.", ephemeral=True)
        log_operation("music_skip", actor_id=interaction.user.id, guild_id=guild.id)

    @discord.ui.button(label="Stop", style=discord.ButtonStyle.danger, emoji="⏹️", row=0)
    async def stop_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None:
            return
        await self.cog.stop_playback(guild, interaction.user.id)
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = True
        await interaction.response.edit_message(
            embed=discord.Embed(title="〢 NIGHT FOX · MUSIC", description=f"⏹️ Stopped by {interaction.user.mention}.", color=discord.Color.dark_embed()),
            view=self,
        )

    @discord.ui.button(label="Vol -", style=discord.ButtonStyle.secondary, emoji="🔉", row=1)
    async def vol_down(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None:
            return
        state = self.cog.get_state(guild.id)
        new_vol = state.adjust_volume(-VOLUME_STEP)
        vc = guild.voice_client
        if vc and isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = new_vol
        await self._refresh_message(interaction, state, vc)

    @discord.ui.button(label="Vol +", style=discord.ButtonStyle.secondary, emoji="🔊", row=1)
    async def vol_up(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None:
            return
        state = self.cog.get_state(guild.id)
        new_vol = state.adjust_volume(VOLUME_STEP)
        vc = guild.voice_client
        if vc and isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = new_vol
        await self._refresh_message(interaction, state, vc)

    @discord.ui.button(label="Loop: Off", style=discord.ButtonStyle.secondary, emoji="🔁", row=1)
    async def loop_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None:
            return
        state = self.cog.get_state(guild.id)
        state.cycle_loop()
        await self._refresh_message(interaction, state, guild.voice_client)


class Music(commands.Cog):
    """NIGHT FOX Music Player with /play, /playlist, and interactive chat controls."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.states: dict[int, GuildMusicState] = {}

    def get_state(self, guild_id: int) -> GuildMusicState:
        state = self.states.get(guild_id)
        if state is None:
            state = GuildMusicState()
            self.states[guild_id] = state
        return state

    def is_247_active(self, guild_id: int) -> bool:
        voice_cog = self.bot.get_cog("Voice247")
        if voice_cog is None:
            return False
        voice_channels = getattr(voice_cog, "voice_channels", {})
        return str(guild_id) in voice_channels

    async def _ensure_voice(self, interaction: discord.Interaction) -> discord.VoiceClient | None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return None
        user_voice = interaction.user.voice
        if user_voice is None or user_voice.channel is None:
            await interaction.followup.send("Join a voice channel first!", ephemeral=True)
            return None

        vc = guild.voice_client
        if vc is not None and vc.is_connected():
            if vc.channel and vc.channel.id != user_voice.channel.id:
                if self.is_247_active(guild.id):
                    await interaction.followup.send(
                        f"I am locked in {vc.channel.mention} for 24/7 mode. Join {vc.channel.mention} to play music!",
                        ephemeral=True,
                    )
                    return None
                await vc.move_to(user_voice.channel)
            return vc

        try:
            return await user_voice.channel.connect(reconnect=True, self_deaf=True)
        except (discord.HTTPException, discord.ClientException, RuntimeError, TimeoutError, OSError) as exc:
            await interaction.followup.send(f"Could not join {user_voice.channel.mention}: `{type(exc).__name__}: {exc}`", ephemeral=True)
            return None

    async def _post_or_update_player(self, guild: discord.Guild, state: GuildMusicState) -> None:
        if state.text_channel_id is None:
            return
        channel = guild.get_channel(state.text_channel_id)
        if not isinstance(channel, discord.abc.Messageable):
            return
        vc = guild.voice_client
        is_paused = bool(vc and vc.is_paused())
        embed = build_now_playing_embed(state, guild, is_paused=is_paused)
        view = MusicControlsView(self, guild.id, is_paused=is_paused, loop_mode=state.loop_mode)
        try:
            msg = await channel.send(embed=embed, view=view)
            state.player_message_id = msg.id
        except discord.HTTPException:
            log.exception("Failed to send music player message in guild %s", guild.id)

    async def _schedule_idle_disconnect(self, guild: discord.Guild, state: GuildMusicState) -> None:
        state.cancel_idle()
        if self.is_247_active(guild.id):
            return

        async def _idle_wait() -> None:
            try:
                await asyncio.sleep(IDLE_TIMEOUT_SECONDS)
                vc = guild.voice_client
                if vc and vc.is_connected() and not vc.is_playing() and not vc.is_paused() and not self.is_247_active(guild.id):
                    await vc.disconnect(force=True)
            except asyncio.CancelledError:
                pass

        state.idle_task = asyncio.create_task(_idle_wait())

    async def _play_next(self, guild: discord.Guild) -> None:
        state = self.get_state(guild.id)
        async with state.lock:
            state.cancel_idle()
            vc = guild.voice_client
            if vc is None or not vc.is_connected():
                state.current = None
                return
            if vc.is_playing() or vc.is_paused():
                return

            finished = state.current
            if finished is not None:
                if state.loop_mode == "track":
                    state.queue.appendleft(finished)
                elif state.loop_mode == "queue":
                    state.queue.append(finished)
                elif finished.local_path:
                    try:
                        Path(finished.local_path).unlink(missing_ok=True)
                    except OSError:
                        pass
                    finished.local_path = None

            if not state.queue:
                state.current = None
                await self._schedule_idle_disconnect(guild, state)
                return

            next_track = state.queue.popleft()
            state.current = next_track

            try:
                if next_track.local_path and Path(next_track.local_path).exists():
                    source_input = next_track.local_path
                    is_live = False
                else:
                    source_input, is_live, title, duration, thumbnail = await asyncio.to_thread(
                        prepare_audio_source_sync, next_track.webpage_url
                    )
                    if not is_live:
                        next_track.local_path = source_input
                    else:
                        next_track.stream_url = source_input
                    if title:
                        next_track.title = title
                    if duration:
                        next_track.duration = duration
                    if thumbnail:
                        next_track.thumbnail = thumbnail

                ensure_opus_loaded()
                ffmpeg_exe = resolve_ffmpeg()
                file_size = Path(source_input).stat().st_size if not is_live else -1
                log.info("Playing %s (is_live=%s, size=%s bytes, dave=%s)", next_track.title, is_live, file_size, getattr(vc, "dave_protocol_version", "N/A"))
                audio = discord.FFmpegPCMAudio(
                    source_input,
                    executable=ffmpeg_exe,
                    before_options=FFMPEG_BEFORE_OPTIONS if is_live else None,
                    options=FFMPEG_OPTIONS,
                    stderr=sys.stderr,
                )
                source = discord.PCMVolumeTransformer(audio, volume=state.volume)

                def _after(err: Exception | None) -> None:
                    if err:
                        log.error("Audio playback error in guild %s: %s", guild.id, err)
                    fut = asyncio.run_coroutine_threadsafe(self._play_next(guild), self.bot.loop)
                    try:
                        fut.result()
                    except Exception:
                        pass

                vc.play(source, after=_after)
            except Exception as exc:
                log.exception("Failed to play track %s in guild %s", next_track.webpage_url, guild.id)
                channel = guild.get_channel(state.text_channel_id) if state.text_channel_id else None
                if isinstance(channel, discord.abc.Messageable):
                    await channel.send(f"Could not play **{next_track.title}**: `{type(exc).__name__}: {exc}`")
                state.current = None
                await self._schedule_idle_disconnect(guild, state)
                return

            await self._post_or_update_player(guild, state)

    async def stop_playback(self, guild: discord.Guild, actor_id: int) -> None:
        state = self.get_state(guild.id)
        state.cancel_idle()
        for track in ([state.current] if state.current else []) + list(state.queue):
            if track.local_path:
                try:
                    Path(track.local_path).unlink(missing_ok=True)
                except OSError:
                    pass
                track.local_path = None
        state.queue.clear()
        state.current = None
        state.loop_mode = "off"
        vc = guild.voice_client
        if vc and (vc.is_playing() or vc.is_paused()):
            vc.stop()
        if vc and not self.is_247_active(guild.id):
            await self._schedule_idle_disconnect(guild, state)
        log_operation("music_stop", actor_id=actor_id, guild_id=guild.id)

    @app_commands.command(name="play", description="Play a YouTube link, playlist, or search query")
    @app_commands.guild_only()
    @app_commands.describe(query="YouTube URL, playlist link, or song name to search")
    async def play(self, interaction: discord.Interaction, query: str) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return
        await interaction.response.defer(thinking=True)

        vc = await self._ensure_voice(interaction)
        if vc is None:
            return

        try:
            tracks = await asyncio.to_thread(extract_tracks_sync, query, interaction.user.id)
        except Exception as exc:
            log.exception("yt-dlp extraction failed for %r", query)
            await interaction.followup.send(f"Could not load `{query}`: `{type(exc).__name__}: {exc}`")
            return

        if not tracks:
            await interaction.followup.send("No playable tracks found for that link or search.")
            return

        state = self.get_state(guild.id)
        state.text_channel_id = interaction.channel_id
        was_playing = vc.is_playing() or vc.is_paused() or state.current is not None
        state.queue.extend(tracks)

        if len(tracks) > 1:
            await interaction.followup.send(f"🎶 Added **{len(tracks)}** tracks to the playlist!")
        elif was_playing:
            await interaction.followup.send(f"➕ Added to playlist: **[{tracks[0].title}]({tracks[0].webpage_url})**")
        else:
            await interaction.followup.send(f"🔍 Loaded **[{tracks[0].title}]({tracks[0].webpage_url})**")

        log_operation("music_play", actor_id=interaction.user.id, guild_id=guild.id, detail=f"count={len(tracks)}")
        if not vc.is_playing() and not vc.is_paused():
            await self._play_next(guild)

    @app_commands.command(name="playlist", description="View the current song and upcoming playlist")
    @app_commands.guild_only()
    async def playlist(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            return
        state = self.get_state(guild.id)
        layout = load_layout()
        color = discord.Color.from_str(layout.get("branding", {}).get("color", "#171923"))

        if state.current is None and not state.queue:
            await interaction.response.send_message("The playlist is empty. Use `/play <yt_link>` to add music!", ephemeral=True)
            return

        lines: list[str] = []
        if state.current is not None:
            lines.append(f"**Now Playing:** [{state.current.title}]({state.current.webpage_url}) (`{format_duration(state.current.duration)}`)")
        if state.queue:
            lines.append("\n**Up Next:**")
            for idx, track in enumerate(list(state.queue)[:15], start=1):
                lines.append(f"`{idx}.` [{track.title}]({track.webpage_url}) (`{format_duration(track.duration)}`)")
            if len(state.queue) > 15:
                lines.append(f"*...and {len(state.queue) - 15} more track(s).*")

        embed = discord.Embed(
            title="〢 NIGHT FOX · PLAYLIST",
            description="\n".join(lines)[:4000],
            color=color,
        )
        embed.set_footer(text=f"Volume: {int(round(state.volume * 100))}% · Loop: {state.loop_mode.title()}")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="skip", description="Skip the currently playing song")
    @app_commands.guild_only()
    async def skip(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return
        vc = guild.voice_client
        if vc is None or (not vc.is_playing() and not vc.is_paused()):
            await interaction.response.send_message("Nothing is playing right now.", ephemeral=True)
            return
        vc.stop()
        await interaction.response.send_message(f"⏭️ Skipped by {interaction.user.mention}.")
        log_operation("music_skip", actor_id=interaction.user.id, guild_id=guild.id)

    @app_commands.command(name="stop", description="Stop music playback and clear the playlist")
    @app_commands.guild_only()
    async def stop(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return
        await self.stop_playback(guild, interaction.user.id)
        await interaction.response.send_message(f"⏹️ Playback stopped and playlist cleared by {interaction.user.mention}.")


async def setup(bot: commands.Bot) -> None:
    try:
        import davey
        davey_ver = getattr(davey, "__version__", "installed")
    except ImportError:
        davey_ver = "NOT INSTALLED"
    log.info("Music setup: discord.py=%s, davey=%s, opus_loaded=%s", discord.__version__, davey_ver, discord.opus.is_loaded())
    logging.getLogger("discord.voice_state").setLevel(logging.DEBUG)
    await bot.add_cog(Music(bot))
