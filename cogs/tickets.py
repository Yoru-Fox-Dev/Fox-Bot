from __future__ import annotations
import datetime
import io
import logging
from typing import Iterable
import discord
from discord import app_commands
from discord.ext import commands
from utils.audit import log_operation
from utils.configuration import load_layout
from cogs.setup import has_admin_setup_perms

log = logging.getLogger(__name__)


class TicketOpenButton(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Open a Ticket",
        style=discord.ButtonStyle.success,
        custom_id="nightfox_ticket_open",
        emoji="🎫",
    )
    async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return
        layout = load_layout()
        cfg = layout.get("tickets", {})
        if not cfg.get("enabled"):
            await interaction.response.send_message("The ticket system is currently disabled.", ephemeral=True)
            return

        existing = find_open_ticket(guild, interaction.user, cfg.get("ticket_prefix", "ticket"))
        max_open = cfg.get("max_open_per_user", 1)
        if len(existing) >= max_open:
            await interaction.response.send_message(
                f"You already have an open ticket: {existing[0].mention}. Please use that one or wait for it to be closed.",
                ephemeral=True,
            )
            return

        category = discord.utils.get(guild.categories, name=cfg["category_name"])
        staff_roles = [
            role for name in layout.get("permissions", {}).get("staff_roles", [])
            if (role := discord.utils.get(guild.roles, name=name)) is not None
        ]

        overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            interaction.user: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True, attach_files=True,
            ),
        }
        for staff_role in staff_roles:
            overwrites[staff_role] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True, manage_messages=True,
            )
        if guild.me is not None:
            overwrites[guild.me] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True, manage_channels=True,
            )

        ticket_num = count_all_tickets(guild, cfg.get("ticket_prefix", "ticket")) + 1
        channel_name = f"{cfg.get('ticket_prefix', 'ticket')}-{ticket_num:04d}"

        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            ticket_channel = await guild.create_text_channel(
                channel_name,
                category=category,
                overwrites=overwrites,
                topic=f"Ticket opened by {interaction.user} ({interaction.user.id}) · {datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
                reason=f"NIGHT FOX ticket opened by {interaction.user} ({interaction.user.id})",
            )
        except discord.HTTPException:
            log.exception("Failed to create ticket channel in guild %s", guild.id)
            await interaction.followup.send("Could not create the ticket channel. Please contact a staff member directly.", ephemeral=True)
            return

        staff_mentions = " ".join(role.mention for role in staff_roles if role.name != "🤖 Bots")
        embed = discord.Embed(
            title=f"Ticket #{ticket_num:04d}",
            description=(
                f"Welcome {interaction.user.mention}!\n\n"
                "Describe your issue below and a staff member will assist you.\n"
                "Click **Close Ticket** when your issue is resolved."
            ),
            color=discord.Color.from_str(layout.get("branding", {}).get("color", "#171923")),
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        embed.set_footer(text="NIGHT FOX · Support Ticket")
        await ticket_channel.send(
            content=f"{interaction.user.mention} {staff_mentions}",
            embed=embed,
            view=TicketCloseButton(),
            allowed_mentions=discord.AllowedMentions(users=True, roles=True, everyone=False),
        )

        await interaction.followup.send(f"Your ticket has been created: {ticket_channel.mention}", ephemeral=True)
        log_operation("ticket_opened", actor_id=interaction.user.id, guild_id=guild.id, detail=f"channel={ticket_channel.id} name={channel_name}")


class TicketCloseButton(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Close Ticket",
        style=discord.ButtonStyle.danger,
        custom_id="nightfox_ticket_close",
        emoji="🔒",
    )
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        channel = interaction.channel
        if guild is None or not isinstance(channel, discord.TextChannel) or not isinstance(interaction.user, discord.Member):
            return

        layout = load_layout()
        cfg = layout.get("tickets", {})
        prefix = cfg.get("ticket_prefix", "ticket")

        if not channel.name.startswith(prefix + "-"):
            await interaction.response.send_message("This is not a ticket channel.", ephemeral=True)
            return

        is_staff = any(
            discord.utils.get(interaction.user.roles, name=name) is not None
            for name in layout.get("permissions", {}).get("staff_roles", [])
        )
        is_ticket_owner = any(
            overwrite.view_channel is True
            for target, overwrite in channel.overwrites.items()
            if isinstance(target, discord.Member) and target.id == interaction.user.id
        )

        if not is_staff and not is_ticket_owner:
            await interaction.response.send_message("You don't have permission to close this ticket.", ephemeral=True)
            return

        view = TicketCloseConfirmView(interaction.user.id)
        await interaction.response.send_message(
            embed=discord.Embed(
                title="Close this ticket?",
                description="This will save a transcript and delete the channel. This action cannot be undone.",
                color=discord.Color.red(),
            ),
            view=view,
        )


class TicketCloseConfirmView(discord.ui.View):
    def __init__(self, closer_id: int):
        super().__init__(timeout=60)
        self.closer_id = closer_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.closer_id:
            await interaction.response.send_message("Only the person who initiated the close can confirm.", ephemeral=True)
            return False
        return True

    def _disable_buttons(self) -> None:
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = True

    @discord.ui.button(label="Confirm Close", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        channel = interaction.channel
        if guild is None or not isinstance(channel, discord.TextChannel):
            return

        await interaction.response.defer()
        layout = load_layout()
        cfg = layout.get("tickets", {})

        transcript = await build_transcript(channel)
        log_channel_name = cfg.get("log_channel_name", "")
        log_channel = discord.utils.get(guild.text_channels, name=log_channel_name)
        if log_channel is not None:
            embed = discord.Embed(
                title=f"Ticket Closed: #{channel.name}",
                description=f"Closed by {interaction.user.mention}\nTopic: {channel.topic or 'N/A'}",
                color=discord.Color.red(),
                timestamp=datetime.datetime.now(datetime.timezone.utc),
            )
            embed.set_footer(text="NIGHT FOX · Ticket Log")
            file = discord.File(io.BytesIO(transcript.encode("utf-8")), filename=f"{channel.name}-transcript.txt")
            await log_channel.send(embed=embed, file=file)

        log_operation("ticket_closed", actor_id=interaction.user.id, guild_id=guild.id, detail=f"channel={channel.id} name={channel.name}")
        await channel.delete(reason=f"NIGHT FOX ticket closed by {interaction.user} ({interaction.user.id})")

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self._disable_buttons()
        await interaction.response.edit_message(content="Ticket close cancelled.", embed=None, view=self)


class Tickets(commands.GroupCog, name="ticket", description="NIGHT FOX ticket system"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="panel", description="Post the ticket panel with an Open Ticket button")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True, manage_channels=True)
    async def panel(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member) or not has_admin_setup_perms(interaction.user):
            await interaction.response.send_message("You need Manage Server, Manage Channels, and Manage Roles.", ephemeral=True)
            return
        layout = load_layout()
        cfg = layout.get("tickets", {})
        if not cfg.get("enabled"):
            await interaction.response.send_message("The ticket system is disabled in the config.", ephemeral=True)
            return

        channel = discord.utils.get(guild.text_channels, name=cfg["channel_name"])
        if channel is None:
            await interaction.response.send_message(f"Ticket channel `{cfg['channel_name']}` not found. Run `/setup apply` first.", ephemeral=True)
            return

        async for old in channel.history(limit=50):
            if old.author.id == self.bot.user.id and old.embeds and old.embeds[0].footer and old.embeds[0].footer.text == cfg["message_marker"]:
                await interaction.response.send_message(f"A ticket panel already exists: {old.jump_url}", ephemeral=True)
                return

        embed = discord.Embed(
            title=cfg.get("panel_title", "Support Tickets"),
            description=cfg.get("panel_text", "Click below to open a ticket."),
            color=discord.Color.from_str(layout.get("branding", {}).get("color", "#171923")),
        )
        embed.set_footer(text=cfg["message_marker"])
        await channel.send(embed=embed, view=TicketOpenButton())
        await interaction.response.send_message(f"Ticket panel posted in {channel.mention}.", ephemeral=True)
        log_operation("ticket_panel_posted", actor_id=interaction.user.id, guild_id=guild.id, detail=f"channel={channel.id}")

    @app_commands.command(name="close", description="Close the current ticket channel")
    @app_commands.guild_only()
    async def close(self, interaction: discord.Interaction) -> None:
        channel = interaction.channel
        layout = load_layout()
        cfg = layout.get("tickets", {})
        prefix = cfg.get("ticket_prefix", "ticket")

        if not isinstance(channel, discord.TextChannel) or not channel.name.startswith(prefix + "-"):
            await interaction.response.send_message("This command can only be used inside a ticket channel.", ephemeral=True)
            return

        is_staff = isinstance(interaction.user, discord.Member) and any(
            discord.utils.get(interaction.user.roles, name=name) is not None
            for name in layout.get("permissions", {}).get("staff_roles", [])
        )
        is_ticket_owner = any(
            overwrite.view_channel is True
            for target, overwrite in channel.overwrites.items()
            if isinstance(target, discord.Member) and target.id == interaction.user.id
        )

        if not is_staff and not is_ticket_owner:
            await interaction.response.send_message("You don't have permission to close this ticket.", ephemeral=True)
            return

        view = TicketCloseConfirmView(interaction.user.id)
        await interaction.response.send_message(
            embed=discord.Embed(
                title="Close this ticket?",
                description="This will save a transcript and delete the channel. This action cannot be undone.",
                color=discord.Color.red(),
            ),
            view=view,
        )


def find_open_ticket(guild: discord.Guild, member: discord.Member, prefix: str) -> list[discord.TextChannel]:
    results = []
    for channel in guild.text_channels:
        if not channel.name.startswith(prefix + "-"):
            continue
        overwrite = channel.overwrites_for(member)
        if overwrite.view_channel is True:
            results.append(channel)
    return results


def count_all_tickets(guild: discord.Guild, prefix: str) -> int:
    count = 0
    for channel in guild.text_channels:
        if channel.name.startswith(prefix + "-"):
            try:
                num = int(channel.name.rsplit("-", 1)[1])
                if num > count:
                    count = num
            except (ValueError, IndexError):
                count += 1
    return count


async def build_transcript(channel: discord.TextChannel) -> str:
    lines = [f"Transcript for #{channel.name}", f"Topic: {channel.topic or 'N/A'}", ""]
    messages: list[discord.Message] = []
    async for msg in channel.history(limit=500, oldest_first=True):
        messages.append(msg)
    for msg in messages:
        timestamp = msg.created_at.strftime("%Y-%m-%d %H:%M UTC")
        attachments = " ".join(f"[{a.filename}]" for a in msg.attachments)
        content = msg.content or ""
        if msg.embeds:
            content += " [embed]"
        if attachments:
            content += f" {attachments}"
        lines.append(f"[{timestamp}] {msg.author}: {content}")
    return "\n".join(lines)


async def setup(bot: commands.Bot) -> None:
    bot.add_view(TicketOpenButton())
    bot.add_view(TicketCloseButton())
    await bot.add_cog(Tickets(bot))
