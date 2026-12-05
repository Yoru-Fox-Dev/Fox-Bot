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

    @app_commands.command(name="rebuild", description="Preview a full channel reset, then confirm before deleting and rebuilding")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True, manage_channels=True, manage_roles=True)
    async def rebuild(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member) or not has_admin_setup_perms(interaction.user):
            await interaction.response.send_message("You need Manage Server, Manage Channels, and Manage Roles.", ephemeral=True)
            return
        layout = load_layout()
        blockers = rebuild_blockers(guild, layout)
        if blockers:
            await interaction.response.send_message("Rebuild is blocked until these are fixed:\n" + "\n".join(f"• {item}" for item in blockers), ephemeral=True)
            return
        categories = list(guild.categories)
        channels = [channel for channel in guild.channels if not isinstance(channel, discord.CategoryChannel)]
        target_channels = sum(len(category.get("channels", [])) for category in layout["categories"])
        description = (
            f"This reset will permanently delete **{len(channels)} channels** and **{len(categories)} categories** from **{guild.name}**, "
            "including message history, thread content, pins, and the existing verification post. It will then recreate the configured NIGHT FOX layout.\n\n"
            f"Recreated: **{len(layout['categories'])} categories**, **{target_channels} channels**, configured roles and role colors.\n"
            "Existing role objects are kept; configured role colors are refreshed while role permissions and positions are preserved. "
            "The Verified role gets member-channel visibility; configured staff roles get staff access; "
            "unverified members keep access to welcome and verification only. Administrator permission is never granted automatically.\n\n"
            "This cannot restore deleted messages. First click Continue, then type **REBUILD NIGHT FOX** in the final confirmation."
        )
        view = RebuildPreviewView(interaction.user.id, guild.id, layout, self.bot)
        await interaction.response.send_message(
            embed=discord.Embed(title="〢 NIGHT FOX · DESTRUCTIVE REBUILD PREVIEW", description=description, color=discord.Color.red()),
            view=view,
            ephemeral=True,
        )
        log_operation("setup_rebuild_preview", actor_id=interaction.user.id, guild_id=guild.id, detail=f"categories={len(categories)} channels={len(channels)}")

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
    def _disable_buttons(self) -> None:
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = True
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
        self._disable_buttons(); await interaction.edit_original_response(view=self)
    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self._disable_buttons(); await interaction.response.edit_message(content="Cancelled; no changes made.", embed=None, view=self)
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

class RebuildPreviewView(discord.ui.View):
    def __init__(self, owner_id: int, guild_id: int, layout: dict, bot: commands.Bot):
        super().__init__(timeout=180)
        self.owner_id = owner_id
        self.guild_id = guild_id
        self.layout = layout
        self.bot = bot

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Only the administrator who requested this preview can continue.", ephemeral=True)
            return False
        if not isinstance(interaction.user, discord.Member) or not has_admin_setup_perms(interaction.user):
            await interaction.response.send_message("Your required server permissions changed; nothing was deleted.", ephemeral=True)
            return False
        return True

    def _disable_buttons(self) -> None:
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = True

    @discord.ui.button(label="Continue to final confirmation", style=discord.ButtonStyle.danger)
    async def continue_confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(RebuildConfirmModal(self.owner_id, self.guild_id, self.layout, self.bot))

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self._disable_buttons()
        await interaction.response.edit_message(content="Rebuild cancelled. No channels or categories were deleted.", embed=None, view=self)
        log_operation("setup_rebuild_cancelled", actor_id=interaction.user.id, guild_id=self.guild_id)


class RebuildConfirmModal(discord.ui.Modal, title="Confirm NIGHT FOX rebuild"):
    confirmation = discord.ui.TextInput(
        label="Type REBUILD NIGHT FOX to confirm",
        placeholder="REBUILD NIGHT FOX",
        min_length=1,
        max_length=40,
        required=True,
    )

    def __init__(self, owner_id: int, guild_id: int, layout: dict, bot: commands.Bot):
        super().__init__(timeout=180)
        self.owner_id = owner_id
        self.guild_id = guild_id
        self.layout = layout
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.owner_id or interaction.guild_id != self.guild_id:
            await interaction.response.send_message("This confirmation belongs to another administrator or server. Nothing was deleted.", ephemeral=True)
            return
        if not isinstance(interaction.user, discord.Member) or not has_admin_setup_perms(interaction.user):
            await interaction.response.send_message("Required permissions are missing. Nothing was deleted.", ephemeral=True)
            return
        if self.confirmation.value.strip() != "REBUILD NIGHT FOX":
            await interaction.response.send_message("Confirmation text did not match. Nothing was deleted.", ephemeral=True)
            log_operation("setup_rebuild_confirmation_mismatch", actor_id=interaction.user.id, guild_id=self.guild_id)
            return
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message("Server unavailable. Nothing was deleted.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            result = await rebuild_guild(guild, self.layout, self.bot, interaction.user.id)
        except (discord.HTTPException, RuntimeError, ValueError):
            result = "Discord stopped the rebuild partway through. Some channels may already be deleted or recreated; inspect the server before retrying `/setup rebuild`."
            log.exception("NIGHT FOX rebuild failed partway through guild %s", guild.id)
        await interaction.followup.send(result[:1900], ephemeral=True)
        log_operation("setup_rebuild_confirmed", actor_id=interaction.user.id, guild_id=guild.id, detail=result[:400])


async def rebuild_guild(guild: discord.Guild, layout: dict, bot: commands.Bot, actor_id: int) -> str:
    blockers = rebuild_blockers(guild, layout)
    if blockers:
        raise RuntimeError("Rebuild preflight failed: " + "; ".join(blockers))
    # Remove regular channels first, then empty categories. This includes all channels,
    # even items not listed in the NIGHT FOX JSON layout.
    snapshot = list(guild.channels)
    ordinary = [channel for channel in snapshot if not isinstance(channel, discord.CategoryChannel)]
    categories = [channel for channel in snapshot if isinstance(channel, discord.CategoryChannel)]
    reason = f"NIGHT FOX full rebuild confirmed by user {actor_id}"
    for channel in ordinary:
        await channel.delete(reason=reason)
    for category in categories:
        await category.delete(reason=reason)

    created_roles = 0
    current_roles = {role.name.casefold(): role for role in guild.roles}
    updated_roles = 0
    for role_spec in layout.get("roles", []):
        color = discord.Color.from_str(role_spec["color"])
        existing_role = current_roles.get(role_spec["name"].casefold())
        if existing_role is not None:
            if existing_role.color != color:
                await existing_role.edit(color=color, reason=reason)
                updated_roles += 1
            continue
        created_role = await guild.create_role(
            name=role_spec["name"],
            color=color,
            reason=reason,
        )
        current_roles[role_spec["name"].casefold()] = created_role
        created_roles += 1
    roles_by_name = current_roles
    verified_role = roles_by_name[layout["verification"]["role_name"].casefold()]
    staff_roles = [roles_by_name[name.casefold()] for name in layout.get("permissions", {}).get("staff_roles", [])]

    # Create channels with their visibility rules already attached, so new channels
    # are never briefly visible to unverified members during the rebuild.
    category_map: dict[str, discord.CategoryChannel] = {}
    for category_spec in layout["categories"]:
        parent_overwrites = rebuild_overwrites(guild, layout, verified_role, staff_roles, category_spec)
        category = await guild.create_category(category_spec["name"], overwrites=parent_overwrites, reason=reason)
        category_map[category_spec["name"].casefold()] = category
    for category_spec in layout["categories"]:
        parent = category_map[category_spec["name"].casefold()]
        for channel_spec in category_spec.get("channels", []):
            overwrites = rebuild_overwrites(guild, layout, verified_role, staff_roles, category_spec, channel_spec)
            if channel_spec["type"] == "text":
                await guild.create_text_channel(channel_spec["name"], category=parent, overwrites=overwrites, reason=reason)
            else:
                await guild.create_voice_channel(channel_spec["name"], category=parent, overwrites=overwrites, reason=reason)

    from cogs.verification import ensure_verification_post
    await ensure_verification_post(bot, guild, layout, actor_id)
    return (
        f"✅ NIGHT FOX rebuild complete. Recreated {len(layout['categories'])} categories and "
        f"{sum(len(category.get('channels', [])) for category in layout['categories'])} channels; "
        f"created {created_roles} missing role(s), updated {updated_roles} role color(s), set verified/staff visibility, "
        "and posted the verification reaction message. Existing role objects were preserved."
    )


def rebuild_overwrites(
    guild: discord.Guild,
    layout: dict,
    verified_role: discord.Role,
    staff_roles: list[discord.Role],
    category_spec: dict,
    channel_spec: dict | None = None,
) -> dict[discord.abc.Snowflake, discord.PermissionOverwrite]:
    is_private = bool(category_spec.get("private")) or bool(channel_spec and channel_spec.get("private"))
    is_public_channel = bool(channel_spec) and channel_spec["name"] in {
        layout["verification"]["channel_name"],
        layout.get("welcome", {}).get("channel_name"),
    }
    overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
        guild.default_role: discord.PermissionOverwrite(view_channel=is_public_channel),
        verified_role: discord.PermissionOverwrite(view_channel=not is_private),
    }
    for staff_role in staff_roles:
        overwrites[staff_role] = discord.PermissionOverwrite(view_channel=True)
    if guild.me is not None:
        overwrites[guild.me] = discord.PermissionOverwrite(view_channel=True)
    return overwrites


def rebuild_blockers(guild: discord.Guild, layout: dict) -> list[str]:
    problems: list[str] = []
    me = guild.me
    if me is None:
        return ["The bot member is not available in this server."]
    if not me.guild_permissions.manage_channels:
        problems.append("The bot needs Manage Channels to delete and recreate channels.")
    if not me.guild_permissions.manage_roles:
        problems.append("The bot needs Manage Roles to create roles and set visibility.")
    referenced_roles = (
        set(layout.get("permissions", {}).get("staff_roles", []))
        | {layout["verification"]["role_name"]}
        | {role["name"] for role in layout.get("roles", [])}
    )
    for role_name in referenced_roles:
        current = discord.utils.get(guild.roles, name=role_name)
        if current is not None and current >= me.top_role:
            problems.append(f"Move the bot's top role above {role_name} before rebuilding.")
    configured_names = {role["name"] for role in layout.get("roles", [])}
    missing_staff = referenced_roles - configured_names - {role.name for role in guild.roles}
    if missing_staff:
        problems.append("Add these referenced roles to the config or create them first: " + ", ".join(sorted(missing_staff)))
    text_channels = {channel["name"] for category in layout["categories"] for channel in category.get("channels", []) if channel.get("type") == "text"}
    if layout["verification"]["channel_name"] not in text_channels:
        problems.append("The verification channel must be listed as a text channel in the layout.")
    welcome = layout.get("welcome", {})
    if welcome.get("enabled") and welcome.get("channel_name") not in text_channels:
        problems.append("The enabled welcome channel must be listed as a text channel in the layout.")
    return problems

async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Setup(bot))
