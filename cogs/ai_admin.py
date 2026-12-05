from __future__ import annotations
import json
import logging
import os
import re
import discord
from discord import app_commands
from discord.ext import commands
from utils.audit import log_operation
from utils.configuration import load_layout
from cogs.setup import has_admin_setup_perms

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are NIGHT FOX AI — the intelligent admin assistant for a Discord gaming server called NIGHT FOX.

Staff members will ask you to perform server management tasks in natural language. You can:
1. CREATE a role (with name and hex color)
2. DELETE a role (by name)
3. CREATE a category (with name)
4. DELETE a category (by name)
5. CREATE a text or voice channel (with name, and optionally under a category)
6. DELETE a channel (by name)
7. RENAME a channel or role
8. CHANGE a role's color

When a staff member asks you to do something, respond with EXACTLY one JSON block wrapped in ```json``` fences. The JSON must have:
- "action": one of "create_role", "delete_role", "create_category", "delete_category", "create_channel", "delete_channel", "rename_channel", "rename_role", "change_role_color", "info"
- "params": an object with the relevant parameters

For create_role: {"name": "...", "color": "#hex"}
For delete_role: {"name": "..."}
For create_category: {"name": "..."}
For delete_category: {"name": "..."}
For create_channel: {"name": "...", "type": "text" or "voice", "category": "..." or null}
For delete_channel: {"name": "..."}
For rename_channel: {"old_name": "...", "new_name": "..."}
For rename_role: {"old_name": "...", "new_name": "..."}
For change_role_color: {"name": "...", "color": "#hex"}
For info: {"message": "your helpful response"}

Use "info" when the user is asking a question, chatting, or when you cannot determine an action.

If a user says "make a role like Moderator" or "matching the admin role", look at the existing roles provided and match the style/color.

IMPORTANT RULES:
- Never create or modify a role named @everyone
- Never grant Administrator permission
- If the request is unclear, use "info" to ask for clarification
- Always pick a reasonable hex color if none is specified — match the server's style
- For channel names, use lowercase with hyphens (Discord convention)
- Be concise in info messages

Here is the current server state:
{server_context}
"""


def build_server_context(guild: discord.Guild) -> str:
    roles = [f"  - {r.name} (color: {r.color}, members: {len(r.members)})" for r in guild.roles if r.name != "@everyone"]
    categories = []
    for cat in guild.categories:
        channels = [f"    - #{c.name} ({'voice' if isinstance(c, discord.VoiceChannel) else 'text'})" for c in cat.channels]
        categories.append(f"  - {cat.name}\n" + "\n".join(channels))
    uncategorized = [f"  - #{c.name}" for c in guild.channels if getattr(c, "category", None) is None and not isinstance(c, discord.CategoryChannel)]

    return (
        f"Server: {guild.name}\n"
        f"Members: {guild.member_count}\n"
        f"Roles ({len(guild.roles) - 1}):\n" + "\n".join(roles) + "\n"
        f"Categories & Channels:\n" + "\n".join(categories) +
        (f"\nUncategorized:\n" + "\n".join(uncategorized) if uncategorized else "")
    )


def parse_ai_response(text: str) -> dict | None:
    match = re.search(r"```json\s*(\{.*?})\s*```", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            return None
    try:
        brace_start = text.index("{")
        brace_end = text.rindex("}") + 1
        return json.loads(text[brace_start:brace_end])
    except (ValueError, json.JSONDecodeError):
        return None


ACTION_LABELS = {
    "create_role": "Create Role",
    "delete_role": "Delete Role",
    "create_category": "Create Category",
    "delete_category": "Delete Category",
    "create_channel": "Create Channel",
    "delete_channel": "Delete Channel",
    "rename_channel": "Rename Channel",
    "rename_role": "Rename Role",
    "change_role_color": "Change Role Color",
}


def describe_action(parsed: dict) -> str:
    action = parsed.get("action", "")
    params = parsed.get("params", {})
    if action == "create_role":
        return f"Create role **{params.get('name')}** with color `{params.get('color', '#FFFFFF')}`"
    if action == "delete_role":
        return f"Delete role **{params.get('name')}**"
    if action == "create_category":
        return f"Create category **{params.get('name')}**"
    if action == "delete_category":
        return f"Delete category **{params.get('name')}** and all its channels"
    if action == "create_channel":
        cat = params.get("category")
        return f"Create {params.get('type', 'text')} channel **{params.get('name')}**" + (f" under **{cat}**" if cat else "")
    if action == "delete_channel":
        return f"Delete channel **{params.get('name')}**"
    if action == "rename_channel":
        return f"Rename channel **{params.get('old_name')}** to **{params.get('new_name')}**"
    if action == "rename_role":
        return f"Rename role **{params.get('old_name')}** to **{params.get('new_name')}**"
    if action == "change_role_color":
        return f"Change **{params.get('name')}** role color to `{params.get('color')}`"
    return "Unknown action"


class ActionConfirmView(discord.ui.View):
    def __init__(self, requester_id: int, parsed: dict, guild_id: int):
        super().__init__(timeout=120)
        self.requester_id = requester_id
        self.parsed = parsed
        self.guild_id = guild_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.requester_id:
            await interaction.response.send_message("Only the person who requested this can confirm.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success, emoji="✅")
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None:
            return
        await interaction.response.defer()
        try:
            result = await execute_action(guild, self.parsed, interaction.user.id)
            self.disable_all_items()
            await interaction.edit_original_response(view=self)
            await interaction.followup.send(f"✅ {result}")
            log_operation("ai_admin_executed", actor_id=interaction.user.id, guild_id=guild.id, detail=f"action={self.parsed.get('action')} result={result[:200]}")
        except discord.HTTPException as e:
            await interaction.followup.send(f"Discord error: {e}")
        except Exception as e:
            log.exception("AI admin action failed")
            await interaction.followup.send(f"Failed: {e}")

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, emoji="❌")
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.disable_all_items()
        await interaction.response.edit_message(content="Action cancelled.", embed=None, view=self)


async def execute_action(guild: discord.Guild, parsed: dict, actor_id: int) -> str:
    action = parsed["action"]
    params = parsed["params"]
    reason = f"NIGHT FOX AI action requested by user {actor_id}"

    if action == "create_role":
        color = discord.Color.from_str(params.get("color", "#FFFFFF"))
        role = await guild.create_role(name=params["name"], color=color, reason=reason)
        return f"Created role **{role.name}** with color `{role.color}`"

    if action == "delete_role":
        role = discord.utils.get(guild.roles, name=params["name"])
        if role is None:
            return f"Role **{params['name']}** not found."
        if role.permissions.administrator:
            return "Refused to delete a role with Administrator permission."
        await role.delete(reason=reason)
        return f"Deleted role **{params['name']}**"

    if action == "create_category":
        cat = await guild.create_category(params["name"], reason=reason)
        return f"Created category **{cat.name}**"

    if action == "delete_category":
        cat = discord.utils.get(guild.categories, name=params["name"])
        if cat is None:
            return f"Category **{params['name']}** not found."
        for ch in cat.channels:
            await ch.delete(reason=reason)
        await cat.delete(reason=reason)
        return f"Deleted category **{params['name']}** and its channels"

    if action == "create_channel":
        parent = None
        if params.get("category"):
            parent = discord.utils.get(guild.categories, name=params["category"])
        if params.get("type") == "voice":
            ch = await guild.create_voice_channel(params["name"], category=parent, reason=reason)
        else:
            ch = await guild.create_text_channel(params["name"], category=parent, reason=reason)
        return f"Created {params.get('type', 'text')} channel **{ch.name}**" + (f" under **{parent.name}**" if parent else "")

    if action == "delete_channel":
        ch = discord.utils.get(guild.channels, name=params["name"])
        if ch is None:
            return f"Channel **{params['name']}** not found."
        await ch.delete(reason=reason)
        return f"Deleted channel **{params['name']}**"

    if action == "rename_channel":
        ch = discord.utils.get(guild.channels, name=params["old_name"])
        if ch is None:
            return f"Channel **{params['old_name']}** not found."
        await ch.edit(name=params["new_name"], reason=reason)
        return f"Renamed channel to **{params['new_name']}**"

    if action == "rename_role":
        role = discord.utils.get(guild.roles, name=params["old_name"])
        if role is None:
            return f"Role **{params['old_name']}** not found."
        await role.edit(name=params["new_name"], reason=reason)
        return f"Renamed role to **{params['new_name']}**"

    if action == "change_role_color":
        role = discord.utils.get(guild.roles, name=params["name"])
        if role is None:
            return f"Role **{params['name']}** not found."
        color = discord.Color.from_str(params["color"])
        await role.edit(color=color, reason=reason)
        return f"Changed **{role.name}** color to `{color}`"

    return "Unknown action."


class AIAdmin(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.model = None

    def _get_model(self):
        if self.model is None:
            import google.generativeai as genai
            api_key = os.getenv("GEMINI_API_KEY")
            if not api_key:
                raise RuntimeError("GEMINI_API_KEY is missing. Add it to .env.")
            genai.configure(api_key=api_key)
            self.model = genai.GenerativeModel("gemini-3.8-flash")
        return self.model

    def _is_staff(self, member: discord.Member) -> bool:
        layout = load_layout()
        staff_names = layout.get("permissions", {}).get("staff_roles", [])
        return any(discord.utils.get(member.roles, name=name) is not None for name in staff_names)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or message.guild is None:
            return
        if self.bot.user not in message.mentions:
            return
        if not isinstance(message.author, discord.Member) or not self._is_staff(message.author):
            await message.reply("Only staff members can use the AI admin.", mention_author=False)
            return

        content = message.content.replace(f"<@{self.bot.user.id}>", "").replace(f"<@!{self.bot.user.id}>", "").strip()
        if not content:
            await message.reply("What would you like me to do? Mention me with a command like:\n• `@bot create a role called VIP with gold color`\n• `@bot make a text channel called announcements`", mention_author=False)
            return

        async with message.channel.typing():
            try:
                model = self._get_model()
                server_context = build_server_context(message.guild)
                prompt = SYSTEM_PROMPT.format(server_context=server_context) + f"\n\nStaff request: {content}"
                response = model.generate_content(prompt)
                ai_text = response.text
            except Exception as e:
                log.exception("Gemini API call failed")
                await message.reply(f"AI error: {e}", mention_author=False)
                return

        parsed = parse_ai_response(ai_text)

        if parsed is None or parsed.get("action") == "info":
            info_msg = parsed.get("params", {}).get("message", ai_text) if parsed else ai_text
            clean = info_msg.replace("```json", "").replace("```", "").strip()
            await message.reply(clean[:2000], mention_author=False)
            return

        action = parsed.get("action", "")
        if action not in ACTION_LABELS:
            await message.reply(ai_text[:2000], mention_author=False)
            return

        description = describe_action(parsed)
        embed = discord.Embed(
            title=f"〢 NIGHT FOX AI · {ACTION_LABELS[action]}",
            description=f"{description}\n\nRequested by {message.author.mention}\nConfirm to execute this action.",
            color=discord.Color.gold(),
        )
        view = ActionConfirmView(message.author.id, parsed, message.guild.id)
        await message.reply(embed=embed, view=view, mention_author=False)
        log_operation("ai_admin_request", actor_id=message.author.id, guild_id=message.guild.id, detail=f"action={action} params={json.dumps(parsed.get('params', {}), ensure_ascii=False)[:200]}")

    @app_commands.command(name="ai", description="Ask NIGHT FOX AI to manage the server")
    @app_commands.guild_only()
    @app_commands.describe(request="What do you want the AI to do?")
    @app_commands.default_permissions(manage_guild=True)
    async def ai_command(self, interaction: discord.Interaction, request: str) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return
        if not self._is_staff(interaction.user):
            await interaction.response.send_message("Only staff members can use AI admin.", ephemeral=True)
            return

        await interaction.response.defer(thinking=True)

        try:
            model = self._get_model()
            server_context = build_server_context(guild)
            prompt = SYSTEM_PROMPT.format(server_context=server_context) + f"\n\nStaff request: {request}"
            response = model.generate_content(prompt)
            ai_text = response.text
        except Exception as e:
            log.exception("Gemini API call failed")
            await interaction.followup.send(f"AI error: {e}")
            return

        parsed = parse_ai_response(ai_text)

        if parsed is None or parsed.get("action") == "info":
            info_msg = parsed.get("params", {}).get("message", ai_text) if parsed else ai_text
            clean = info_msg.replace("```json", "").replace("```", "").strip()
            await interaction.followup.send(clean[:2000])
            return

        action = parsed.get("action", "")
        if action not in ACTION_LABELS:
            await interaction.followup.send(ai_text[:2000])
            return

        description = describe_action(parsed)
        embed = discord.Embed(
            title=f"〢 NIGHT FOX AI · {ACTION_LABELS[action]}",
            description=f"{description}\n\nRequested by {interaction.user.mention}\nConfirm to execute this action.",
            color=discord.Color.gold(),
        )
        view = ActionConfirmView(interaction.user.id, parsed, guild.id)
        await interaction.followup.send(embed=embed, view=view)
        log_operation("ai_admin_request", actor_id=interaction.user.id, guild_id=guild.id, detail=f"action={action} params={json.dumps(parsed.get('params', {}), ensure_ascii=False)[:200]}")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AIAdmin(bot))
