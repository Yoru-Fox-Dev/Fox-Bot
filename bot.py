from __future__ import annotations
import asyncio
import logging
import os
from pathlib import Path
import discord
from discord.ext import commands
from dotenv import load_dotenv
from utils.configuration import load_layout
from utils.dave_patch import apply_dave_patch

ROOT = Path(__file__).resolve().parent

async def main() -> None:
    load_dotenv(ROOT / ".env")
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise RuntimeError("DISCORD_TOKEN is missing. Add it to .env.")
    load_layout()
    apply_dave_patch()
    intents = discord.Intents.default()
    intents.members = True
    intents.guild_reactions = True
    intents.message_content = True

    class NightFoxBot(commands.Bot):
        async def setup_hook(self) -> None:
            await self.load_extension("cogs.setup")
            await self.load_extension("cogs.verification")
            await self.load_extension("cogs.tickets")
            await self.load_extension("cogs.info")
            await self.load_extension("cogs.ai_admin")
            await self.load_extension("cogs.voice")
            await self.load_extension("cogs.music")
            await self.load_extension("cogs.uid_manager")
            commands_synced = await self.tree.sync()
            logging.info("Synced %s slash commands", len(commands_synced))

    bot = NightFoxBot(command_prefix="!", intents=intents)
    await bot.start(token)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception:
        logging.getLogger(__name__).exception("Bot stopped because of an error")
        raise
