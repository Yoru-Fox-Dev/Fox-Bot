from __future__ import annotations
import discord
from discord import app_commands
from discord.ext import commands
from utils.audit import log_operation
from utils.configuration import load_layout
from utils.planner import build_plan

class Setup(commands.GroupCog, name="setup", description="Manage the NIGHT FOX server layout"):
    def __init__(self, bot: commands.Bot): self.bot = bot

    @app_commands.command(name="preview", description="Preview the configured NIGHT FOX layout")
    async def preview(self, interaction: discord.Interaction) -> None:
        layout = load_layout()
        lines = []
        for category in layout["categories"]:
            lines.append(f"\n**{category['name']}**")
            lines.extend(f"`{c['type']}` · {c['name']}" for c in category.get("channels", []))
        lines.append("\n**Roles**\n" + "\n".join(r["name"] for r in layout["roles"]))
        await interaction.response.send_message(embed=discord.Embed(title="〢 NIGHT FOX · PREVIEW", description="\n".join(lines)[:4000], color=discord.Color.dark_embed()), ephemeral=True)
        log_operation("setup_preview", actor_id=interaction.user.id, guild_id=interaction.guild_id)

    @app_commands.command(name="status", description="Compare server structure with the configured layout")
    @app_commands.guild_only()
    async def status(self, interaction: discord.Interaction) -> None:
        plan = build_plan(load_layout(), interaction.guild)
        description = "✅ Names and types match." if not plan else "\n".join(f"• {x.action} {x.kind}: {x.name} {('— ' + x.detail) if x.detail else ''}" for x in plan)
        await interaction.response.send_message(embed=discord.Embed(title="〢 NIGHT FOX · STATUS", description=description[:4000], color=discord.Color.dark_embed()), ephemeral=True)
        log_operation("setup_status", actor_id=interaction.user.id, guild_id=interaction.guild_id, detail=f"items={len(plan)}")

    @app_commands.command(name="apply", description="Preview and confirm creation of missing categories, channels, and roles")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True, manage_channels=True, manage_roles=True)
    async def apply(self, interaction: discord.Interaction) -> None:
        if not isinstance(interaction.user, discord.Member) or not has_admin_setup_perms(interaction.user):
            await interaction.response.send_message("You need Manage Server, Manage Channels, and Manage Roles.", ephemeral=True); return
        layout = load_layout(); plan = build_plan(layout, interaction.guild)
        if not plan:
            await interaction.response.send_message("✅ Nothing to create; configured categories, channels, and roles already exist.", ephemeral=True); return
        rows = [f"• **{x.action.title()} {x.kind}:** {x.name}" for x in plan]
        rows += ["", "Confirm to create missing items. Existing content will not be changed or deleted. Channel permissions are not configured by this command."]
        view = SetupConfirmView(interaction.user.id, layout)
        await interaction.response.send_message(embed=discord.Embed(title="〢 NIGHT FOX · APPLY PREVIEW", description="\n".join(rows)[:4000], color=discord.Color.dark_embed()), view=view, ephemeral=True)
        log_operation("setup_apply_preview", actor_id=interaction.user.id, guild_id=interaction.guild_id, detail=f"items={len(plan)}")

def has_admin_setup_perms(member: discord.Member) -> bool:
    p = member.guild_permissions
    return p.manage_guild and p.manage_channels and p.manage_roles

class SetupConfirmView(discord.ui.View):
    def __init__(self, owner_id: int, layout: dict):
        super().__init__(timeout=120); self.owner_id = owner_id; self.layout = layout
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Only the requester can confirm.", ephemeral=True); return False
        if not isinstance(interaction.user, discord.Member) or not has_admin_setup_perms(interaction.user):
            await interaction.response.send_message("Your required permissions changed; nothing was applied.", ephemeral=True); return False
        return True
    @discord.ui.button(label="Confirm creation", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None: await interaction.response.send_message("Server unavailable.", ephemeral=True); return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            made = await create_missing(guild, self.layout, interaction.user.id)
            result = "✅ Created:\n" + "\n".join("• " + x for x in made) if made else "✅ Nothing needed creation."
        except discord.HTTPException:
            result = "Discord stopped the operation. Some earlier items may have been created; run `/setup status` to review."
        await interaction.followup.send(result[:1900], ephemeral=True)
        log_operation("setup_apply_confirmed", actor_id=interaction.user.id, guild_id=guild.id, detail=f"created={len(made) if 'made' in locals() else 'partial'}")
        self.disable_all_items(); await interaction.edit_original_response(view=self)
    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.disable_all_items(); await interaction.response.edit_message(content="Cancelled; no changes made.", embed=None, view=self)
        log_operation("setup_apply_cancelled", actor_id=interaction.user.id, guild_id=interaction.guild_id)

async def create_missing(guild: discord.Guild, layout: dict, actor_id: int) -> list[str]:
    plan = {(x.kind, x.name.casefold()) for x in build_plan(layout, guild) if x.action == "create"}
    created: list[str] = []
    cats = {x.name.casefold(): x for x in guild.categories}
    for spec in layout["categories"]:
        key = spec["name"].casefold()
        if ("category", key) in plan and key not in cats:
            cats[key] = await guild.create_category(spec["name"], reason=f"NIGHT FOX setup confirmed by {actor_id}"); created.append("category " + spec["name"])
    pools = {"text": {x.name.casefold() for x in guild.text_channels}, "voice": {x.name.casefold() for x in guild.voice_channels}}
    for spec in layout["categories"]:
        for channel in spec.get("channels", []):
            kind = channel["type"]; key = channel["name"].casefold()
            if (kind, key) not in plan or key in pools[kind]: continue
            parent = cats.get(spec["name"].casefold()); reason = f"NIGHT FOX setup confirmed by {actor_id}"
            if kind == "text": await guild.create_text_channel(channel["name"], category=parent, reason=reason)
            else: await guild.create_voice_channel(channel["name"], category=parent, reason=reason)
            pools[kind].add(key); created.append(kind + " channel " + channel["name"])
    roles = {x.name.casefold() for x in guild.roles}
    for role in layout["roles"]:
        key = role["name"].casefold()
        if ("role", key) in plan and key not in roles:
            await guild.create_role(name=role["name"], color=discord.Color.from_str(role["color"]), reason=f"NIGHT FOX setup confirmed by {actor_id}")
            roles.add(key); created.append("role " + role["name"])
    return created

async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Setup(bot))
