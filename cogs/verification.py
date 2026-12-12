from __future__ import annotations
import logging
from typing import Iterable
import discord
from discord import app_commands
from discord.ext import commands
from utils.audit import log_operation
from utils.configuration import load_layout
from cogs.setup import has_admin_setup_perms

log = logging.getLogger(__name__)

def role_for(guild: discord.Guild, name: str) -> discord.Role | None:
    exact = discord.utils.get(guild.roles, name=name)
    if exact is not None:
        return exact
    target = name.strip().casefold()
    for role in guild.roles:
        if role.name.strip().casefold() == target:
            return role
    return None

def verification_role_names(cfg: dict) -> list[str]:
    names: list[str] = []
    for candidate in [cfg.get("role_name"), cfg.get("member_role_name"), *cfg.get("extra_role_names", [])]:
        if isinstance(candidate, str) and candidate.strip() and candidate not in names:
            names.append(candidate)
    return names

def verification_channel(guild: discord.Guild, name: str) -> discord.TextChannel | None:
    return discord.utils.get(guild.text_channels, name=name)

async def ensure_verification_post(bot: commands.Bot, guild: discord.Guild, layout: dict, actor_id: int):
    cfg = layout["verification"]
    channel = verification_channel(guild, cfg["channel_name"])
    if channel is None:
        raise ValueError(f"Verification channel {cfg['channel_name']!r} is missing")
    role_names = verification_role_names(cfg)
    role_specs = {item["name"].casefold(): item for item in layout.get("roles", [])}
    roles: list[discord.Role] = []
    for role_name in role_names:
        role = role_for(guild, role_name)
        if role is None:
            role_spec = role_specs.get(role_name.casefold(), {})
            color_text = cfg["role_color"] if role_name == cfg["role_name"] else role_spec.get("color", "#FFFFFF")
            role = await guild.create_role(
                name=role_name, color=discord.Color.from_str(color_text),
                reason=f"NIGHT FOX verification setup confirmed by {actor_id}",
            )
        roles.append(role)
    async for old in channel.history(limit=100):
        if old.author.id == bot.user.id and old.embeds and old.embeds[0].footer.text == cfg["message_marker"]:
            await old.add_reaction(cfg["emoji"])
            return channel, roles, old, False
    embed = discord.Embed(
        title=cfg["message_title"], description=cfg["message_text"],
        color=discord.Color.from_str(layout["branding"]["color"]),
    )
    embed.set_footer(text=cfg["message_marker"])
    message = await channel.send(embed=embed)
    await message.add_reaction(cfg["emoji"])
    return channel, roles, message, True

class Verification(commands.GroupCog, name="verify", description="NIGHT FOX member verification"):
    def __init__(self, bot: commands.Bot): self.bot = bot

    @app_commands.command(name="post", description="Post the reaction-based verification message")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True, manage_channels=True, manage_roles=True)
    async def post(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild; layout = load_layout(); cfg = layout["verification"]
        if guild is None or not isinstance(interaction.user, discord.Member) or not has_admin_setup_perms(interaction.user):
            await interaction.response.send_message("You need Manage Server, Manage Channels, and Manage Roles.", ephemeral=True); return
        try:
            channel, roles, message, created = await ensure_verification_post(self.bot, guild, layout, interaction.user.id)
        except (discord.HTTPException, ValueError):
            await interaction.response.send_message("Discord could not create the role or verification post. Check the bot's role position and channel permissions.", ephemeral=True)
            log.exception("Failed to post verification message in guild %s", guild.id)
            return
        label = "created" if created else "already existed"
        role_names = ", ".join(f"**{role.name}**" for role in roles)
        await interaction.response.send_message(f"✅ Verification post {label} in {channel.mention}. Users react with {cfg['emoji']} to receive {role_names}. {message.jump_url}", ephemeral=True)
        log_operation("verification_post_created" if created else "verification_post_existing", actor_id=interaction.user.id, guild_id=guild.id, detail=f"channel={channel.id}")

    @app_commands.command(name="access-preview", description="Preview channel visibility changes for verification")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True, manage_channels=True, manage_roles=True)
    async def access_preview(self, interaction: discord.Interaction) -> None:
        await self._send_access_preview(interaction)

    @app_commands.command(name="access-apply", description="Preview then confirm verified-only channel visibility")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True, manage_channels=True, manage_roles=True)
    async def access_apply(self, interaction: discord.Interaction) -> None:
        # Applying always begins with a fresh explicit preview and confirm button.
        await self._send_access_preview(interaction)

    async def _send_access_preview(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member) or not has_admin_setup_perms(interaction.user):
            await interaction.response.send_message("You need Manage Server, Manage Channels, and Manage Roles.", ephemeral=True); return
        layout = load_layout(); role = role_for(interaction.guild, layout["verification"]["role_name"])
        if role is None:
            await interaction.response.send_message("Verified role is missing. Run `/verify post` or `/setup apply` first.", ephemeral=True); return
        cfg = layout["verification"]
        if verification_channel(interaction.guild, cfg["channel_name"]) is None or verification_channel(interaction.guild, layout.get("welcome", {}).get("channel_name", "")) is None:
            await interaction.response.send_message("Welcome or verification channel is missing. Run `/setup apply` first.", ephemeral=True); return
        affected = access_targets(interaction.guild)
        exceptions = count_member_view_exceptions(affected)
        description = (f"This will update **View Channel** overwrites on {len(affected)} categories/channels.\n"
                       f"• @everyone: deny access except welcome and verification channels\n• {role.mention}: allow member channels\n• Configured private staff channels stay hidden from Verified\n\n"
                       f"Staff roles with access: {', '.join(layout.get('permissions', {}).get('staff_roles', []))}.\n"
                       "Only the View Channel bit is changed; other permission bits are preserved. Existing channels and messages remain.\n"
                       f"Member-specific view grants detected: **{exceptions}**. Those grants will be preserved and can still expose a channel to that member.")
        view = AccessConfirmView(interaction.user.id, interaction.guild.id, layout)
        await interaction.response.send_message(embed=discord.Embed(title="〢 NIGHT FOX · VERIFICATION ACCESS PREVIEW", description=description, color=discord.Color.dark_embed()), view=view, ephemeral=True)
        log_operation("verification_access_preview", actor_id=interaction.user.id, guild_id=interaction.guild.id, detail=f"targets={len(affected)} member_exceptions={exceptions}")

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        if payload.guild_id is None or self.bot.user is None or payload.user_id == self.bot.user.id:
            return
        try:
            layout = load_layout(); cfg = layout["verification"]
            if str(payload.emoji) != cfg["emoji"]:
                return
            guild = self.bot.get_guild(payload.guild_id)
            if guild is None: return
            channel = guild.get_channel(payload.channel_id)
            if channel is None: return
            message = await channel.fetch_message(payload.message_id)
            if message.author.id != self.bot.user.id or not message.embeds or message.embeds[0].footer.text != cfg["message_marker"]:
                return
            member = guild.get_member(payload.user_id) or await guild.fetch_member(payload.user_id)
            if member.bot: return
            role_names = verification_role_names(cfg)
            roles: list[discord.Role] = []
            missing_names: list[str] = []
            for name in role_names:
                found = role_for(guild, name)
                if found is None:
                    missing_names.append(name)
                else:
                    roles.append(found)
            if missing_names:
                log.warning("Missing configured verification role(s) in guild %s: %s", guild.id, ", ".join(missing_names))
            if not roles:
                return
            missing_roles = [role for role in roles if role not in member.roles]
            if missing_roles:
                await member.add_roles(*missing_roles, reason="Reacted to the NIGHT FOX verification post")
                log_operation("verification_roles_granted", actor_id=member.id, guild_id=guild.id, detail=",".join(str(role.id) for role in missing_roles))
        except (discord.HTTPException, ValueError):
            log.exception("Could not process verification reaction in guild %s", payload.guild_id)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        """Send the configured welcome embed with an optional GIF and template banner."""
        try:
            layout = load_layout(); cfg = layout.get("welcome", {})
            if not cfg.get("enabled", False):
                return
            channel = verification_channel(member.guild, cfg.get("channel_name", ""))
            if channel is None:
                log.warning("Welcome channel %r is missing in guild %s", cfg.get("channel_name"), member.guild.id)
                return
            message = cfg.get("message", "Welcome {user} to {server}!").format(
                user=member.mention, server=member.guild.name, member_count=member.guild.member_count or 0
            )
            embed = discord.Embed(
                title=cfg.get("title", "Welcome to NIGHT FOX"), description=message,
                color=discord.Color.from_str(layout.get("branding", {}).get("color", "#171923")),
            )
            gif_url = cfg.get("gif_url", "").strip()
            banner_url = cfg.get("template_banner_url", "").strip()
            if gif_url.startswith(("https://", "http://")):
                embed.set_image(url=gif_url)
            if cfg.get("template_banner_enabled") and banner_url.startswith(("https://", "http://")):
                embed.set_thumbnail(url=banner_url)
            await channel.send(content=member.mention, embed=embed, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
            log_operation("welcome_message_sent", actor_id=member.id, guild_id=member.guild.id, detail=f"channel={channel.id}")
        except (discord.HTTPException, KeyError, ValueError):
            log.exception("Could not send welcome message for member %s in guild %s", member.id, member.guild.id)

class AccessConfirmView(discord.ui.View):
    def __init__(self, owner_id: int, guild_id: int, layout: dict):
        super().__init__(timeout=120); self.owner_id = owner_id; self.guild_id = guild_id; self.layout = layout
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Only the requester can confirm this change.", ephemeral=True); return False
        if not isinstance(interaction.user, discord.Member) or not has_admin_setup_perms(interaction.user):
            await interaction.response.send_message("Required permissions changed; no access settings were changed.", ephemeral=True); return False
        return True
    def _disable_buttons(self) -> None:
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = True
    @discord.ui.button(label="Confirm access setup", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None or guild.id != self.guild_id:
            await interaction.response.send_message("Wrong server.", ephemeral=True); return
        role = role_for(guild, self.layout["verification"]["role_name"])
        if role is None:
            await interaction.response.send_message("Verified role is missing. No permission changes were made.", ephemeral=True); return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            changed = await apply_access(guild, role, self.layout)
            result = f"✅ Updated View Channel access on {changed} categories/channels. Unverified members can view welcome and verification; the Verified role can view the server."
        except (discord.HTTPException, ValueError):
            result = "Discord stopped the update. Some channel overwrites may already have changed; run `/verify access-preview` and confirm again to finish."
            log.exception("Verification access update incomplete in guild %s", guild.id)
        await interaction.followup.send(result, ephemeral=True)
        log_operation("verification_access_applied", actor_id=interaction.user.id, guild_id=guild.id, detail=result[:400])
        self._disable_buttons(); await interaction.edit_original_response(view=self)
    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self._disable_buttons(); await interaction.response.edit_message(content="Cancelled; permissions were not changed.", embed=None, view=self)
        log_operation("verification_access_cancelled", actor_id=interaction.user.id, guild_id=self.guild_id)

def access_targets(guild: discord.Guild) -> list[discord.abc.GuildChannel]:
    return [c for c in guild.channels if isinstance(c, (discord.CategoryChannel, discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.ForumChannel))]

def count_member_view_exceptions(targets: Iterable[discord.abc.GuildChannel]) -> int:
    count = 0
    for channel in targets:
        for target, overwrite in channel.overwrites.items():
            if isinstance(target, discord.Member) and not target.bot and overwrite.view_channel is True:
                count += 1
    return count

async def apply_access(guild: discord.Guild, role: discord.Role, layout: dict) -> int:
    cfg = layout["verification"]
    verification = verification_channel(guild, cfg["channel_name"])
    welcome = verification_channel(guild, layout.get("welcome", {}).get("channel_name", ""))
    if verification is None or welcome is None:
        raise ValueError("Welcome or verification channel is missing")
    public_channel_ids = {verification.id, welcome.id}
    targets = access_targets(guild)
    private_categories = {x["name"].casefold() for x in layout["categories"] if x.get("private")}
    private_names = {c["name"].casefold() for x in layout["categories"] for c in x.get("channels", []) if c.get("private")}
    private_ids = {
        channel.id for channel in targets
        if channel.name.casefold() in private_names
        or channel.name.casefold() in private_categories
        or (getattr(channel, "category", None) is not None and channel.category.name.casefold() in private_categories)
    }
    staff_roles = [
        found for name in layout.get("permissions", {}).get("staff_roles", [])
        if (found := role_for(guild, name)) is not None
    ]
    for channel in targets:
        everyone = channel.overwrites_for(guild.default_role)
        verified = channel.overwrites_for(role)
        if channel.id in public_channel_ids:
            everyone.view_channel = True
        else:
            everyone.view_channel = False
        verified.view_channel = channel.id not in private_ids
        await channel.set_permissions(guild.default_role, overwrite=everyone, reason="NIGHT FOX verification access setup")
        await channel.set_permissions(role, overwrite=verified, reason="NIGHT FOX verified member visibility")
        for staff_role in staff_roles:
            staff = channel.overwrites_for(staff_role)
            staff.view_channel = True
            await channel.set_permissions(staff_role, overwrite=staff, reason="NIGHT FOX staff channel visibility")
        if guild.me is not None:
            bot_access = channel.overwrites_for(guild.me)
            bot_access.view_channel = True
            await channel.set_permissions(guild.me, overwrite=bot_access, reason="Keep NIGHT FOX bot able to manage server channels")
    return len(targets)

async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Verification(bot))
