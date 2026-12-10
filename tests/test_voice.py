import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from cogs import voice as voice_cog


class VoicePersistenceTests(unittest.TestCase):
    def test_save_and_load_voice_channels(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            temp_file = Path(tmpdir) / "voice_channels.json"
            with patch.object(voice_cog, "VOICE_CHANNELS_FILE", temp_file):
                self.assertEqual(voice_cog.load_voice_channels(), {})
                voice_cog.save_voice_channels({"12345": 67890})
                self.assertEqual(voice_cog.load_voice_channels(), {"12345": 67890})

    def test_load_corrupt_json_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            temp_file = Path(tmpdir) / "voice_channels.json"
            temp_file.write_text("{not valid json", encoding="utf-8")
            with patch.object(voice_cog, "VOICE_CHANNELS_FILE", temp_file):
                self.assertEqual(voice_cog.load_voice_channels(), {})


class Voice247CogTests(unittest.IsolatedAsyncioTestCase):
    async def test_ensure_connected_connects_when_disconnected(self):
        bot = MagicMock()
        bot.user = SimpleNamespace(id=999)
        bot.wait_until_ready = AsyncMock()
        with patch.object(voice_cog, "load_voice_channels", return_value={}):
            cog = voice_cog.Voice247(bot)
        try:
            channel = MagicMock(spec=discord.VoiceChannel)
            channel.id = 222
            channel.connect = AsyncMock()

            guild = MagicMock(spec=discord.Guild)
            guild.id = 111
            guild.voice_client = None
            guild.get_channel.return_value = channel

            result = await cog._ensure_connected(guild, 222)
            self.assertTrue(result)
            channel.connect.assert_awaited_once_with(reconnect=True, self_deaf=True)
        finally:
            await cog.cog_unload()

    async def test_ensure_connected_moves_back_if_in_wrong_channel(self):
        bot = MagicMock()
        bot.user = SimpleNamespace(id=999)
        bot.wait_until_ready = AsyncMock()
        with patch.object(voice_cog, "load_voice_channels", return_value={}):
            cog = voice_cog.Voice247(bot)
        try:
            target_channel = MagicMock(spec=discord.VoiceChannel)
            target_channel.id = 222

            vc = MagicMock()
            vc.is_connected.return_value = True
            vc.channel = SimpleNamespace(id=333)
            vc.move_to = AsyncMock()

            guild = MagicMock(spec=discord.Guild)
            guild.id = 111
            guild.voice_client = vc
            guild.get_channel.return_value = target_channel

            result = await cog._ensure_connected(guild, 222)
            self.assertTrue(result)
            vc.move_to.assert_awaited_once_with(target_channel)
        finally:
            await cog.cog_unload()

    async def test_on_voice_state_update_rejoins_when_bot_disconnected(self):
        bot = MagicMock()
        bot.user = SimpleNamespace(id=999)
        bot.wait_until_ready = AsyncMock()
        with patch.object(voice_cog, "load_voice_channels", return_value={"111": 222}):
            cog = voice_cog.Voice247(bot)
        try:
            cog._ensure_connected = AsyncMock(return_value=True)
            member = MagicMock(spec=discord.Member)
            member.id = 999
            member.guild = MagicMock(spec=discord.Guild)
            member.guild.id = 111

            before = SimpleNamespace(channel=SimpleNamespace(id=222))
            after = SimpleNamespace(channel=None)

            with patch("cogs.voice.asyncio.sleep", new=AsyncMock()):
                await cog.on_voice_state_update(member, before, after)

            cog._ensure_connected.assert_awaited_once_with(member.guild, 222)
        finally:
            await cog.cog_unload()


if __name__ == "__main__":
    unittest.main()
