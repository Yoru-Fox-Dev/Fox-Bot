from __future__ import annotations
import asyncio
import json
import logging
import os
from pathlib import Path
import discord
from discord import app_commands
from discord.ext import commands, tasks
from utils.audit import log_operation

log = logging.getLogger(__name__)
VOICE_CHANNELS_FILE = Path(__file__).resolve().parents[1] / "config" / "voice_channels.json"


def load_voice_channels() -> dict[str, int]:
    """Load per-guild 24/7 voice channel IDs from disk."""
    if VOICE_CHANNELS_FILE.exists():
        try:
            data = json.loads(VOICE_CHANNELS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): int(v) for k, v in data.items()}
        except (json.JSONDecodeError, ValueError, TypeError):
            return {}
    return {}


def save_voice_channels(data: dict[str, int]) -> None:
    """Persist per-guild 24/7 voice channel IDs to disk."""
    VOICE_CHANNELS_FILE.parent.mkdir(parents=True, exist_ok=True)
    VOICE_CHANNELS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


class Voice247(commands.GroupCog, name="voice", description="NIGHT FOX 24/7 voice channel system"):
    """Keeps the bot connected to a configured voice channel 24/7 and auto-rejoins if disconnected or moved."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.voice_channels: dict[str, int] = load_voice_channels()
        self._guild_locks: dict[int, asyncio.Lock] = {}
        self._last_errors: dict[int, str] = {}
        self.voice_watchdog.start()

    async def cog_unload(self) -> None:
        self.voice_watchdog.cancel()

    def _get_lock(self, guild_id: int) -> asyncio.Lock:
        lock = self._guild_locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self._guild_locks[guild_id] = lock
        return lock

    async def _ensure_connected(self, guild: discord.Guild, channel_id: int) -> bool:
        """Connect or move the bot to the configured voice channel for the guild."""
        lock = self._get_lock(guild.id)
        async with lock:
            channel = guild.get_channel(channel_id)
            if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
                self._last_errors[guild.id] = f"Channel {channel_id} not found or is not a voice channel."
                log.warning("Configured voice channel %s not found in guild %s", channel_id, guild.id)
                return False

            vc = guild.voice_client
            if vc is not None and vc.is_connected():
                if vc.channel and vc.channel.id == channel.id:
                    self._last_errors.pop(guild.id, None)
                    return True
                try:
                    await vc.move_to(channel)
                    self._last_errors.pop(guild.id, None)
                    log.info("Moved back to 24/7 voice channel %s in guild %s", channel.id, guild.id)
                    return True
                except (discord.HTTPException, TimeoutError, OSError) as exc:
                    self._last_errors[guild.id] = f"{type(exc).__name__}: {exc}"
                    log.exception("Failed to move to voice channel %s in guild %s", channel.id, guild.id)
                    return False

            if vc is not None:
                try:
                    await vc.disconnect(force=True)
                except discord.HTTPException:
                    pass

            try:
                await channel.connect(reconnect=True, self_deaf=True)
                self._last_errors.pop(guild.id, None)
                log.info("Connected to 24/7 voice channel %s in guild %s", channel.id, guild.id)
                return True
            except (discord.HTTPException, discord.ClientException, RuntimeError, TimeoutError, OSError) as exc:
                self._last_errors[guild.id] = f"{type(exc).__name__}: {exc}"
                log.exception("Failed to connect to voice channel %s in guild %s", channel.id, guild.id)
                return False

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Rejoin all configured 24/7 voice channels when the bot starts."""
        env_channel_id = os.getenv("VOICE_CHANNEL_ID", "").strip()
        if env_channel_id.isdigit():
            channel = self.bot.get_channel(int(env_channel_id))
            if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
                guild_key = str(channel.guild.id)
                if guild_key not in self.voice_channels:
                    self.voice_channels[guild_key] = channel.id
                    save_voice_channels(self.voice_channels)

        for guild_id_str, channel_id in list(self.voice_channels.items()):
            guild = self.bot.get_guild(int(guild_id_str))
            if guild is not None:
                await self._ensure_connected(guild, channel_id)

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        """Immediately rejoin or move back if the bot is disconnected or moved."""
        if self.bot.user is None or member.id != self.bot.user.id:
            return
        channel_id = self.voice_channels.get(str(member.guild.id))
        if channel_id is None:
            return
        if after.channel is None or after.channel.id != channel_id:
            await asyncio.sleep(1)
            if self.voice_channels.get(str(member.guild.id)) == channel_id:
                await self._ensure_connected(member.guild, channel_id)

    @tasks.loop(seconds=30)
    async def voice_watchdog(self) -> None:
        """Periodically verify the bot is still connected to all configured 24/7 voice channels."""
        for guild_id_str, channel_id in list(self.voice_channels.items()):
            guild = self.bot.get_guild(int(guild_id_str))
            if guild is None:
                continue
            vc = guild.voice_client
            if vc is None or not vc.is_connected() or vc.channel is None or vc.channel.id != channel_id:
                await self._ensure_connected(guild, channel_id)

    @voice_watchdog.before_loop
    async def before_voice_watchdog(self) -> None:
        await self.bot.wait_until_ready()

    @app_commands.command(name="join", description="Join a voice channel 24/7 and never leave")
    @app_commands.guild_only()
    @app_commands.describe(channel="Voice channel to stay in (defaults to your current voice channel)")
    @app_commands.default_permissions(manage_guild=True)
    async def join(
        self,
        interaction: discord.Interaction,
        channel: discord.VoiceChannel | discord.StageChannel | None = None,
    ) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message("You need the **Manage Server** permission to use this.", ephemeral=True)
            return

        target = channel
        if target is None and interaction.user.voice is not None:
            target = interaction.user.voice.channel
        if target is None:
            await interaction.response.send_message(
                "Please specify a voice channel or join one first.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        self.voice_channels[str(guild.id)] = target.id
        save_voice_channels(self.voice_channels)

        ok = await self._ensure_connected(guild, target.id)
        if not ok:
            reason = self._last_errors.get(guild.id, "Unknown error")
            await interaction.followup.send(
                f"Saved {target.mention} as the 24/7 voice channel, but failed to connect right now.\n"
                f"**Reason:** `{reason}`",
                ephemeral=True,
            )
            return

        await interaction.followup.send(
            f"🔊 Joined {target.mention} in **24/7 mode**. I will stay connected and automatically rejoin if disconnected or moved.",
            ephemeral=True,
        )
        log_operation("voice_247_join", actor_id=interaction.user.id, guild_id=guild.id, detail=f"channel={target.id}")

    @app_commands.command(name="leave", description="Disable 24/7 mode and leave the voice channel")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def leave(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message("You need the **Manage Server** permission to use this.", ephemeral=True)
            return

        removed = self.voice_channels.pop(str(guild.id), None)
        save_voice_channels(self.voice_channels)

        vc = guild.voice_client
        if vc is not None:
            await vc.disconnect(force=True)

        if removed is None and vc is None:
            await interaction.response.send_message("24/7 voice mode is not active on this server.", ephemeral=True)
            return

        await interaction.response.send_message("🔇 Disabled 24/7 mode and left the voice channel.", ephemeral=True)
        log_operation("voice_247_leave", actor_id=interaction.user.id, guild_id=guild.id, detail=f"channel={removed}")

    @app_commands.command(name="status", description="Check the 24/7 voice channel status")
    @app_commands.guild_only()
    async def status(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            return
        channel_id = self.voice_channels.get(str(guild.id))
        if channel_id is None:
            await interaction.response.send_message("🔇 24/7 voice mode is **off**. Use `/voice join` to enable it.", ephemeral=True)
            return

        channel = guild.get_channel(channel_id)
        vc = guild.voice_client
        connected = vc is not None and vc.is_connected() and vc.channel is not None and vc.channel.id == channel_id
        channel_label = channel.mention if channel is not None else f"`Unknown ({channel_id})`"
        state = "✅ Connected" if connected else "⚠️ Reconnecting"
        await interaction.response.send_message(
            f"🔊 24/7 voice mode is **on**\n• Channel: {channel_label}\n• Status: {state}",
            ephemeral=True,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Voice247(bot))
