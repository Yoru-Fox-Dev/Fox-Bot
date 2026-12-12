from __future__ import annotations

import json
import logging
import math
import os
import re
import time as time_module
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from utils.audit import log_operation

log = logging.getLogger(__name__)

MAX_CLIENT_TTL_SECONDS = 86400  # 1 day hard cap for `client` role
CLIENT_COOLDOWN_SECONDS = 60  # 60-second cooldown for non-admin (`client`) users
UID_CHANNELS_FILE = Path(__file__).resolve().parents[1] / "config" / "uid_channels.json"
_DURATION_RE = re.compile(r"^\s*(\d+)\s*([mhdw])\s*$", re.IGNORECASE)
_UNIT_SECONDS = {
    "m": 60,
    "h": 3600,
    "d": 86400,
    "w": 604800,
}


def load_uid_channels() -> dict[str, int]:
    """Load per-guild UID command channel IDs from disk."""
    if UID_CHANNELS_FILE.exists():
        try:
            data = json.loads(UID_CHANNELS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): int(v) for k, v in data.items()}
        except (json.JSONDecodeError, ValueError, TypeError):
            return {}
    return {}


def save_uid_channels(data: dict[str, int]) -> None:
    """Persist per-guild UID command channel IDs to disk."""
    UID_CHANNELS_FILE.parent.mkdir(parents=True, exist_ok=True)
    UID_CHANNELS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def parse_duration_seconds(raw: str | None) -> tuple[int | None, str]:
    """Parse duration strings like '1h', '1d', '30m', '7d'.

    Returns (seconds_or_none_for_permanent, human_label).
    Raises ValueError on invalid format.
    """
    if raw is None or not raw.strip():
        return None, "Permanent (No Limit)"

    cleaned = raw.strip().lower()
    if cleaned in {"perm", "permanent", "unlimited", "inf", "none", "lifetime"}:
        return None, "Permanent (No Limit)"

    m = _DURATION_RE.match(cleaned)
    if not m:
        raise ValueError("Invalid time format. Use e.g. `30m`, `1h`, `1d`, `7d`.")

    amount = int(m.group(1))
    unit = m.group(2).lower()
    if amount <= 0:
        raise ValueError("Duration must be greater than 0.")

    seconds = amount * _UNIT_SECONDS[unit]
    if seconds < 60:
        raise ValueError("Minimum duration is `1m` (60 seconds).")
    return seconds, f"{amount}{unit}"


def get_caller_tier(member: discord.Member) -> str | None:
    """Return 'admin', 'client', or None if unauthorized."""
    if member.guild_permissions.administrator:
        return "admin"
    if any(r.name.strip().lower() == "client" for r in member.roles):
        return "client"
    return None


class UidManager(commands.Cog):
    """Manage UID whitelist entries via Cloudflare Worker API."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._session: aiohttp.ClientSession | None = None
        self.uid_channels: dict[str, int] = load_uid_channels()
        self._uid_cooldowns: dict[tuple[int, int], float] = {}

    async def cog_unload(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    def _get_api_config(self) -> tuple[str, str]:
        url = (os.getenv("UID_API_URL") or "").strip().rstrip("/")
        key = (os.getenv("UID_API_KEY") or "").strip()
        return url, key

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        return self._session

    def get_remaining_cooldown(self, guild_id: int, user_id: int, now: float | None = None) -> float:
        """Return remaining cooldown seconds for a user, or 0.0 if ready."""
        current = time_module.monotonic() if now is None else now
        last_used = self._uid_cooldowns.get((guild_id, user_id))
        if last_used is None:
            return 0.0
        remaining = CLIENT_COOLDOWN_SECONDS - (current - last_used)
        return remaining if remaining > 0 else 0.0

    def record_cooldown(self, guild_id: int, user_id: int, now: float | None = None) -> None:
        """Record the timestamp of a user's /uid invocation."""
        current = time_module.monotonic() if now is None else now
        self._uid_cooldowns[(guild_id, user_id)] = current

    @app_commands.command(name="setup_uid", description="Set the channel where /uid can be used")
    @app_commands.describe(channel="Text channel to restrict /uid to (defaults to the current channel)")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def setup_uid(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
    ) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "You need **Administrator** permission to use `/setup_uid`.",
                ephemeral=True,
            )
            return

        target = channel if channel is not None else interaction.channel
        if not isinstance(target, discord.TextChannel):
            await interaction.response.send_message(
                "Please specify a text channel or run `/setup_uid` inside a text channel.",
                ephemeral=True,
            )
            return

        self.uid_channels[str(guild.id)] = target.id
        save_uid_channels(self.uid_channels)
        await interaction.response.send_message(
            f"✅ UID channel set to {target.mention}.\n\n"
            f"`/uid` will now only work in {target.mention}. "
            f"Non-admin (`client`) users are limited to 1 command every {CLIENT_COOLDOWN_SECONDS} seconds.",
            ephemeral=True,
        )
        log_operation("uid_channel_set", actor_id=interaction.user.id, guild_id=guild.id, detail=f"channel={target.id}")

    @app_commands.command(name="uid", description="Whitelist a Free Fire UID (Admin: unlimited, Client: max 1d)")
    @app_commands.describe(
        uid="Numeric Free Fire UID to whitelist",
        time="Optional duration (e.g. 1h, 1d, 7d). Admins default to unlimited; client role max is 1d.",
    )
    @app_commands.guild_only()
    async def add_uid(
        self,
        interaction: discord.Interaction,
        uid: str,
        time: str | None = None,
    ) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return

        tier = get_caller_tier(interaction.user)
        if tier is None:
            await interaction.response.send_message(
                "You need **Administrator** permission or the **client** role to use `/uid`.",
                ephemeral=True,
            )
            return

        allowed_channel_id = self.uid_channels.get(str(guild.id))
        if allowed_channel_id is not None and interaction.channel_id != allowed_channel_id:
            allowed_channel = guild.get_channel(allowed_channel_id)
            channel_ref = allowed_channel.mention if allowed_channel is not None else f"<#{allowed_channel_id}>"
            await interaction.response.send_message(
                f"`/uid` can only be used in {channel_ref}.",
                ephemeral=True,
            )
            return

        if tier != "admin":
            remaining = self.get_remaining_cooldown(guild.id, interaction.user.id)
            if remaining > 0:
                wait_seconds = max(1, math.ceil(remaining))
                await interaction.response.send_message(
                    f"⏳ Please wait **{wait_seconds}s** before using `/uid` again.",
                    ephemeral=True,
                )
                return

        uid_clean = uid.strip()
        if not uid_clean.isdigit() or not (5 <= len(uid_clean) <= 20):
            await interaction.response.send_message(
                "Invalid UID. Enter a numeric UID (5–20 digits).",
                ephemeral=True,
            )
            return

        try:
            ttl_seconds, label = parse_duration_seconds(time)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        capped_note = ""
        if tier == "client":
            if ttl_seconds is None or ttl_seconds > MAX_CLIENT_TTL_SECONDS:
                ttl_seconds = MAX_CLIENT_TTL_SECONDS
                label = "1d (Client Limit)"
                capped_note = "Client role is limited to 1d; UID will auto-remove after 24h."

        api_url, api_key = self._get_api_config()
        if not api_url or not api_key:
            await interaction.response.send_message(
                "UID API is not configured (`UID_API_URL` / `UID_API_KEY` missing in `.env`).",
                ephemeral=True,
            )
            return

        if tier != "admin":
            self.record_cooldown(guild.id, interaction.user.id)

        await interaction.response.defer(ephemeral=True, thinking=True)

        payload = {
            "uid": uid_clean,
            "ttl_seconds": ttl_seconds,
            "added_by": f"{interaction.user} ({interaction.user.id})",
            "role": tier,
        }
        headers = {"X-API-Key": api_key, "Content-Type": "application/json"}

        try:
            session = await self._get_session()
            async with session.post(f"{api_url}/uid", json=payload, headers=headers) as resp:
                data = await resp.json(content_type=None)
                if resp.status != 200 or not data.get("ok"):
                    err = data.get("error", f"HTTP {resp.status}")
                    await interaction.followup.send(f"Failed to add UID: `{err}`", ephemeral=True)
                    return
        except Exception as exc:
            log.exception("Error calling POST /uid")
            await interaction.followup.send(f"API request failed: `{exc}`", ephemeral=True)
            return

        rec = data.get("record", {})
        expires_at = rec.get("expires_at")
        if expires_at:
            exp_ts = int(expires_at // 1000)
            exp_text = f"<t:{exp_ts}:R> (<t:{exp_ts}:f>)"
        else:
            exp_text = "Never (Permanent)"

        embed = discord.Embed(
            title="UID Whitelisted",
            color=discord.Color.from_rgb(56, 229, 145),
            timestamp=datetime.now(timezone.utc),
        )
        embed.add_field(name="UID", value=f"`{uid_clean}`", inline=True)
        embed.add_field(name="Duration", value=label, inline=True)
        embed.add_field(name="Added By", value=f"{interaction.user.mention} (`{tier}`)", inline=True)
        embed.add_field(name="Auto-Remove", value=exp_text, inline=False)
        if capped_note:
            embed.set_footer(text=capped_note)

        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="remove_uid", description="Remove a UID from the whitelist")
    @app_commands.describe(uid="Numeric Free Fire UID to remove")
    @app_commands.guild_only()
    async def remove_uid(self, interaction: discord.Interaction, uid: str) -> None:
        if not isinstance(interaction.user, discord.Member):
            return

        tier = get_caller_tier(interaction.user)
        if tier is None:
            await interaction.response.send_message(
                "You need **Administrator** permission or the **client** role to use `/remove_uid`.",
                ephemeral=True,
            )
            return

        uid_clean = uid.strip()
        if not uid_clean.isdigit() or not (5 <= len(uid_clean) <= 20):
            await interaction.response.send_message(
                "Invalid UID. Enter a numeric UID (5–20 digits).",
                ephemeral=True,
            )
            return

        api_url, api_key = self._get_api_config()
        if not api_url or not api_key:
            await interaction.response.send_message(
                "UID API is not configured (`UID_API_URL` / `UID_API_KEY` missing in `.env`).",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        headers = {"X-API-Key": api_key, "X-Caller-Role": tier}
        try:
            session = await self._get_session()
            async with session.delete(f"{api_url}/uid/{uid_clean}", headers=headers) as resp:
                data = await resp.json(content_type=None)
                if resp.status == 404:
                    await interaction.followup.send(f"UID `{uid_clean}` was not found in the whitelist.", ephemeral=True)
                    return
                if resp.status == 403:
                    await interaction.followup.send(
                        "Clients cannot remove a UID added by an Admin.",
                        ephemeral=True,
                    )
                    return
                if resp.status != 200 or not data.get("ok"):
                    err = data.get("error", f"HTTP {resp.status}")
                    await interaction.followup.send(f"Failed to remove UID: `{err}`", ephemeral=True)
                    return
        except Exception as exc:
            log.exception("Error calling DELETE /uid")
            await interaction.followup.send(f"API request failed: `{exc}`", ephemeral=True)
            return

        embed = discord.Embed(
            title="UID Removed",
            description=f"UID `{uid_clean}` has been removed from the whitelist.",
            color=discord.Color.from_rgb(248, 81, 73),
            timestamp=datetime.now(timezone.utc),
        )
        embed.add_field(name="Removed By", value=f"{interaction.user.mention} (`{tier}`)", inline=True)
        await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(UidManager(bot))
