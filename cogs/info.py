from __future__ import annotations
import logging
from pathlib import Path
import discord
from discord import app_commands
from discord.ext import commands
from utils.audit import log_operation
from utils.configuration import load_layout
from cogs.setup import has_admin_setup_perms

log = logging.getLogger(__name__)
CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"


class Rules(commands.GroupCog, name="rules", description="NIGHT FOX server rules"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="post", description="Post the server rules in the rules channel")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def post(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return
        layout = load_layout()
        channel = discord.utils.get(guild.text_channels, name="✦・𝚛𝚞𝚕𝚎𝚜")
        if channel is None:
            await interaction.response.send_message("Rules channel `✦・𝚛𝚞𝚕𝚎𝚜` not found. Run `/setup apply` first.", ephemeral=True)
            return

        rules_file = CONFIG_DIR / "rules.txt"
        if not rules_file.exists():
            await interaction.response.send_message("rules.txt not found in config folder.", ephemeral=True)
            return

        rules_text = rules_file.read_text(encoding="utf-8").strip()
        if not rules_text:
            await interaction.response.send_message("rules.txt is empty. Add your rules first.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        async for old in channel.history(limit=50):
            if old.author.id == self.bot.user.id and old.embeds and old.embeds[0].footer and old.embeds[0].footer.text == "NIGHT_FOX_RULES_V1":
                await old.delete()
                break

        embed = discord.Embed(
            title="〢 NIGHT FOX · SERVER RULES",
            description=rules_text[:4000],
            color=discord.Color.from_str(layout.get("branding", {}).get("color", "#171923")),
        )
        embed.set_footer(text="NIGHT_FOX_RULES_V1")
        await channel.send(embed=embed)
        await interaction.followup.send(f"Rules posted in {channel.mention}.", ephemeral=True)
        log_operation("rules_posted", actor_id=interaction.user.id, guild_id=guild.id, detail=f"channel={channel.id}")


class ServerInfo(commands.GroupCog, name="serverinfo", description="NIGHT FOX server information"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="post", description="Post the server info in the server-info channel")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def post(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return
        layout = load_layout()
        channel = discord.utils.get(guild.text_channels, name="✦・𝚜𝚎𝚛𝚟𝚎𝚛-𝚒𝚗𝚏𝚘")
        if channel is None:
            await interaction.response.send_message("Server info channel `✦・𝚜𝚎𝚛𝚟𝚎𝚛-𝚒𝚗𝚏𝚘` not found. Run `/setup apply` first.", ephemeral=True)
            return

        info_file = CONFIG_DIR / "serverinfo.txt"
        if not info_file.exists():
            await interaction.response.send_message("serverinfo.txt not found in config folder.", ephemeral=True)
            return

        info_text = info_file.read_text(encoding="utf-8").strip()
        if not info_text:
            await interaction.response.send_message("serverinfo.txt is empty. Add your info first.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        async for old in channel.history(limit=50):
            if old.author.id == self.bot.user.id and old.embeds and old.embeds[0].footer and old.embeds[0].footer.text == "NIGHT_FOX_SERVERINFO_V1":
                await old.delete()
                break

        embed = discord.Embed(
            title="〢 NIGHT FOX · SERVER INFO",
            description=info_text[:4000],
            color=discord.Color.from_str(layout.get("branding", {}).get("color", "#171923")),
        )
        embed.set_footer(text="NIGHT_FOX_SERVERINFO_V1")
        await channel.send(embed=embed)
        await interaction.followup.send(f"Server info posted in {channel.mention}.", ephemeral=True)
        log_operation("serverinfo_posted", actor_id=interaction.user.id, guild_id=guild.id, detail=f"channel={channel.id}")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Rules(bot))
    await bot.add_cog(ServerInfo(bot))
